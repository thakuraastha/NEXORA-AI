"""Self-healing API: Alertmanager detections, run inspection, and operator approval of redeploys."""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.database import get_db
from backend.core.security import admin, healing_webhook, operator_required
from backend.services.kubernetes_service import valid_name
from backend.models.tables import HealingRun
from backend.services import approvals, healing_service

router = APIRouter(tags=["Self-healing"])


class AlertPayload(BaseModel):
    alerts: list[dict] = Field(default_factory=list, max_length=200)


class ManualRun(BaseModel):
    namespace: str = Field(min_length=1, max_length=63)
    deployment: str = Field(min_length=1, max_length=63)


class Decision(BaseModel):
    content_hash: str = Field(default="", max_length=64)
    reason: str = Field(default="", max_length=500)


@router.post("/api/healing/alerts", dependencies=[Depends(healing_webhook)])
def alerts(body: AlertPayload, db: Session = Depends(get_db)):
    """Earlier webhook path: every alert now takes the same deduplicating, correlating ingestion."""
    from backend.services import alert_service

    report = alert_service.ingest(db, body.alerts)
    for run_id in report["healing_runs"]:
        healing_service.schedule(run_id)
    return {**report, "created_runs": report["healing_runs"]}


@router.post("/api/healing/runs", dependencies=[Depends(admin)], status_code=201)
def start(body: ManualRun, db: Session = Depends(get_db)):
    valid_name(body.namespace)
    valid_name(body.deployment)
    if body.namespace not in healing_service.healable_namespaces():
        raise HTTPException(403, "Self-healing is limited to its configured namespaces")
    runs = healing_service.detect(db, [{"labels": {"namespace": body.namespace, "deployment": body.deployment,
                                                   "alertname": "manual"}}], trigger="manual")
    if not runs:
        raise HTTPException(409, "A self-healing run for this Deployment is already open")
    healing_service.schedule(runs[0].id)
    return healing_service.view(runs[0])


def shown(db, item, detail=False):
    """A run with its approval record (approver, role, time, plan hash) when it was approved."""
    return {**healing_service.view(item, detail=detail),
            "approval": approvals.view(approvals.latest(db, approvals.HEALING, item.id))}


@router.get("/api/healing/runs", dependencies=[Depends(admin)])
def runs(db: Session = Depends(get_db)):
    return [shown(db, r) for r in db.scalars(select(HealingRun).order_by(HealingRun.id.desc()).limit(100))]


@router.get("/api/healing/runs/{run_id}", dependencies=[Depends(admin)])
def run(run_id: int, db: Session = Depends(get_db)):
    item = db.get(HealingRun, run_id)
    if item is None:
        raise HTTPException(404, "Healing run not found")
    return shown(db, item, detail=True)


@router.post("/api/healing/runs/{run_id}/approve", dependencies=[Depends(operator_required)])
def approve(run_id: int, body: Decision, request: Request, db: Session = Depends(get_db)):
    item = db.get(HealingRun, run_id)
    if item is None:
        raise HTTPException(404, "Healing run not found")
    try:
        approved = healing_service.approve(db, item, body.content_hash, request.state.actor, role=request.state.role)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return shown(db, approved)


@router.post("/api/healing/runs/{run_id}/reject", dependencies=[Depends(operator_required)])
def reject(run_id: int, body: Decision, request: Request, db: Session = Depends(get_db)):
    item = db.get(HealingRun, run_id)
    if item is None:
        raise HTTPException(404, "Healing run not found")
    try:
        return healing_service.view(healing_service.reject(db, item, request.state.actor, body.reason))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


class BaselineChoice(BaseModel):
    baseline: str = Field(min_length=1, max_length=1)


@router.get("/api/research/baseline", dependencies=[Depends(admin)])
def research_baseline(db: Session = Depends(get_db)):
    """The research configuration every new self-healing run uses (B, C, D or E)."""
    from backend.services import research

    return research.view(db)


@router.put("/api/research/baseline", dependencies=[Depends(admin)])
def set_research_baseline(body: BaselineChoice, request: Request, db: Session = Depends(get_db)):
    """Operator-only: switch the research configuration at runtime; stored, so it survives a restart."""
    from backend.services import research

    try:
        return research.set_baseline(db, body.baseline, request.state.actor)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
