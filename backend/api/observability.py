"""Observability API: functional self-test, Alertmanager webhook, heartbeats and the operations view."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.database import get_db
from backend.core.security import admin, healing_webhook
from backend.models.tables import Heartbeat, OperationalEvent
from backend.services import alert_service, watchdog
from backend.services.reliability import aware, reliability
from backend.services.selftest import selftest

router = APIRouter(tags=["Observability"])


class AlertPayload(BaseModel):
    alerts: list[dict] = Field(default_factory=list, max_length=200)


class HeartbeatBody(BaseModel):
    status: str = Field(default="ok", pattern="^(ok|failed)$")
    detail: dict = Field(default_factory=dict)
    deadline_seconds: int | None = Field(default=None, ge=30, le=7 * 86400)


@router.get("/api/selftest")
def functional_selftest():
    """Business-logic check of NEXORA itself. 503 when any case fails, so probes see real failure.
    Returns only check names, pass/fail and timings - nothing sensitive - so probes need no token."""
    result = selftest()
    for check in result["checks"]:
        check.pop("detail", None)
    return JSONResponse(result, status_code=200 if result["passed"] else 503)


@router.post("/api/alerts", dependencies=[Depends(healing_webhook)])
def alerts(body: AlertPayload, db: Session = Depends(get_db)):
    from backend.services import healing_service

    report = alert_service.ingest(db, body.alerts)
    for run_id in report["healing_runs"]:
        healing_service.schedule(run_id)
    return report


@router.post("/api/operations/heartbeats/{name}", dependencies=[Depends(admin)])
def heartbeat(name: str, body: HeartbeatBody, db: Session = Depends(get_db)):
    if not name.replace("-", "").isalnum() or len(name) > 64:
        raise HTTPException(422, "Invalid heartbeat name")
    watchdog.heartbeat(db, name, body.status, body.detail, body.deadline_seconds)
    return {"name": name, "status": body.status}


@router.get("/api/operations/overview", dependencies=[Depends(admin)])
def overview(db: Session = Depends(get_db)):
    open_events = list(db.scalars(select(OperationalEvent).where(OperationalEvent.status != "resolved")
                                  .order_by(OperationalEvent.last_seen.desc()).limit(200)))
    incidents = {}
    for event in open_events:
        group = incidents.setdefault(event.correlation_key, {"correlation_key": event.correlation_key, "incident_id": None,
                                                             "healing_run_id": None, "severity": "info", "signals": []})
        group["incident_id"] = group["incident_id"] or event.incident_id
        group["healing_run_id"] = group["healing_run_id"] or event.healing_run_id
        if event.severity == "critical" or group["severity"] == "info":
            group["severity"] = event.severity
        group["signals"].append({"id": event.id, "source": event.source, "kind": event.kind, "status": event.status,
                                 "summary": event.summary[:300], "occurrences": event.occurrences, "attempts": event.attempts,
                                 "recovery_log": (event.recovery_log or [])[-3:],
                                 "first_seen": aware(event.first_seen).isoformat()})
    recent = list(db.scalars(select(OperationalEvent).where(OperationalEvent.status == "resolved")
                             .order_by(OperationalEvent.resolved_at.desc()).limit(20)))
    beats = [{"name": b.name, "status": b.status, "age_seconds": round((datetime.now(timezone.utc) - aware(b.last_seen)).total_seconds()),
              "deadline_seconds": b.deadline_seconds, "detail": b.detail} for b in db.scalars(select(Heartbeat))]
    return {"incidents": list(incidents.values()), "heartbeats": beats, "reliability": reliability(db),
            "recently_resolved": [{"id": e.id, "kind": e.kind, "correlation_key": e.correlation_key,
                                   "resolved_at": aware(e.resolved_at).isoformat() if e.resolved_at else None,
                                   "recovery_log": (e.recovery_log or [])[-2:]} for e in recent]}
