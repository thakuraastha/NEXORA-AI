"""Observability API: functional self-test, Alertmanager webhook, heartbeats and the operations view."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.database import get_db
from backend.core.security import admin, healing_webhook, redact
from backend.models.tables import HealingRun, Heartbeat, Incident, OperationalEvent
from backend.services import alert_service, watchdog
from backend.services.reliability import aware, reliability
from backend.services.selftest import selftest
from backend.services.watchdog_kinds import SIGNAL_KINDS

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


@router.delete("/api/operations/heartbeats/{name}", dependencies=[Depends(admin)])
def retire_heartbeat(name: str, db: Session = Depends(get_db)):
    """Stop supervising an activity that ended for good (for example a test's heartbeat)."""
    if not watchdog.retire_heartbeat(db, name):
        raise HTTPException(404, "No such heartbeat")
    return {"name": name, "retired": True}


def excerpt(text, lines=20, limit=3000):
    return redact("\n".join(str(text or "").splitlines()[-lines:]))[-limit:]


def collected_evidence(db, group):
    """What was already collected for the group's incident - nothing is fetched and nothing new is stored:
    the self-healing run's Kubernetes events and application log excerpt, else the incident record's."""
    run = db.get(HealingRun, group["healing_run_id"]) if group["healing_run_id"] else None
    stored = (run.evidence_json or {}) if run else {}
    if stored.get("events") or stored.get("logs"):
        return {"from": f"healing_run/{run.id}", "events": (stored.get("events") or [])[-10:],
                "logs": [{"pod": item.get("pod"), "previous": bool(item.get("previous")), "excerpt": excerpt(item.get("text"))}
                         for item in (stored.get("logs") or [])[-3:]],
                "diagnosis": str((stored.get("diagnosis") or {}).get("summary") or "")[:500]}
    incident = db.get(Incident, group["incident_id"]) if group["incident_id"] else None
    if incident is not None:
        return {"from": f"incident/{incident.id}", "events": (incident.events_json or [])[-10:],
                "logs": [{"pod": None, "previous": False, "excerpt": excerpt(incident.signal)}] if incident.signal else [],
                "diagnosis": (incident.summary or "")[:500]}
    return None


@router.get("/api/operations/overview", dependencies=[Depends(admin)])
def overview(db: Session = Depends(get_db)):
    open_events = list(db.scalars(select(OperationalEvent).where(OperationalEvent.status != "resolved")
                                  .order_by(OperationalEvent.last_seen.desc()).limit(200)))
    groups = {}
    for event in open_events:
        group = groups.setdefault(event.correlation_key, {"correlation_key": event.correlation_key, "incident_id": None,
                                                          "healing_run_id": None, "severity": "info", "signals": []})
        group["incident_id"] = group["incident_id"] or event.incident_id
        group["healing_run_id"] = group["healing_run_id"] or event.healing_run_id
        if event.severity == "critical" or group["severity"] == "info":
            group["severity"] = event.severity
        group["signals"].append({"id": event.id, "source": event.source, "kind": event.kind, "status": event.status,
                                 "summary": event.summary[:300], "occurrences": event.occurrences, "attempts": event.attempts,
                                 "recovery_log": (event.recovery_log or [])[-3:],
                                 "first_seen": aware(event.first_seen).isoformat(),
                                 "correlation_only": event.kind in SIGNAL_KINDS})
    # A group made only of correlation signals (Kubernetes Warning events, Argo CD status) with nothing open
    # to join is context, not an incident: it is listed apart and does not count as an open incident group.
    incidents, unattached = [], []
    for group in groups.values():
        anchored = group["incident_id"] or group["healing_run_id"] or not all(s["correlation_only"] for s in group["signals"])
        if anchored:
            group["evidence"] = collected_evidence(db, group)
        (incidents if anchored else unattached).append(group)
    recent = list(db.scalars(select(OperationalEvent).where(OperationalEvent.status == "resolved")
                             .order_by(OperationalEvent.resolved_at.desc()).limit(20)))
    beats = [{"name": b.name, "status": b.status, "age_seconds": round((datetime.now(timezone.utc) - aware(b.last_seen)).total_seconds()),
              "deadline_seconds": b.deadline_seconds, "detail": b.detail} for b in db.scalars(select(Heartbeat))]
    return {"incidents": incidents, "unattached_signals": unattached, "heartbeats": beats, "reliability": reliability(db),
            "recently_resolved": [{"id": e.id, "kind": e.kind, "correlation_key": e.correlation_key,
                                   "resolved_at": aware(e.resolved_at).isoformat() if e.resolved_at else None,
                                   "recovery_log": (e.recovery_log or [])[-2:]} for e in recent]}
