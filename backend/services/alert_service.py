"""Alertmanager ingestion: deduplicate, correlate, open one incident per workload, record recovery.

* Deduplication: one OperationalEvent per Alertmanager fingerprint; repeats only refresh it.
* Correlation: alerts about the same workload (namespace + Deployment, or the Deployment derived from a
  pod name) share a correlation_key and therefore one incident - diagnosed once, recovered once.
* Recovery notifications: a resolved alert closes its event with Alertmanager's end time, so MTTR is
  measured from the alert's own start, not from when NEXORA heard about it.
* No model call per alert: the incident's first diagnosis is deterministic (evidence only). AI
  diagnosis happens once per incident, in the self-healing run for managed workloads.
"""
from datetime import datetime, timezone
import hashlib
import re

from sqlalchemy import select

from backend.models.tables import OperationalEvent

IGNORED = {"Watchdog", "InfoInhibitor"}  # Alertmanager's dead-man's switch and inhibition helper
POD_SUFFIX = re.compile(r"-[a-z0-9]{8,10}-[a-z0-9]{5}$|-[a-z0-9]{5}$")


def now():
    return datetime.now(timezone.utc)


def parse_time(value):
    """Alertmanager timestamps (RFC 3339, possibly nanoseconds); the zero time means 'not set'."""
    if not value or value.startswith("0001-"):
        return None
    value = re.sub(r"(\.\d{6})\d+", r"\1", value.replace("Z", "+00:00"))
    return datetime.fromisoformat(value)


def correlation_key(labels):
    """The affected workload. `service`, `instance` and `job` on kube-state-metrics or exporter alerts name
    the scrape target that reported the problem, not the workload, so the pod outranks them (live finding:
    a chaos-shop crash was filed under nexora-monitoring-kube-state-metrics)."""
    namespace = labels.get("namespace", "cluster")
    for field in ("deployment", "statefulset", "daemonset", "job_name"):
        if labels.get(field):
            return f"{namespace}/{labels[field]}"
    if labels.get("pod"):
        return f"{namespace}/{POD_SUFFIX.sub('', labels['pod'])}"
    for field in ("service", "instance"):
        if labels.get(field):
            return f"{namespace}/{labels[field]}"
    return f"{namespace}/{labels.get('alertname', 'unknown')}"


def ingest(db, alerts):
    """Returns {"created": [...], "refreshed": [...], "resolved": [...], "healing_runs": [...]} event ids."""
    from backend.services import healing_service, incident_service
    from backend.services.rag_service import deterministic_diagnosis

    report = {"created": [], "refreshed": [], "resolved": [], "healing_runs": []}
    for alert in alerts:
        labels = alert.get("labels") or {}
        name = labels.get("alertname", "unknown")
        if name in IGNORED:
            continue
        fingerprint = alert.get("fingerprint") or hashlib.sha256(repr(sorted(labels.items())).encode()).hexdigest()[:16]
        key = hashlib.sha256(f"alert/{fingerprint}".encode()).hexdigest()
        event = db.scalar(select(OperationalEvent).where(OperationalEvent.key == key, OperationalEvent.status != "resolved"))
        if alert.get("status") == "resolved":
            if event is not None:
                event.status, event.resolved_at = "resolved", parse_time(alert.get("endsAt")) or now()
                report["resolved"].append(event.id)
            continue
        summary = (alert.get("annotations") or {}).get("summary") or (alert.get("annotations") or {}).get("description") or name
        if event is not None:
            event.occurrences += 1
            event.last_seen = now()
            report["refreshed"].append(event.id)
            continue
        event = OperationalEvent(source="alertmanager", kind=name, key=key, correlation_key=correlation_key(labels),
                                 severity=labels.get("severity", "warning"), summary=summary[:2000], labels_json=labels,
                                 evidence_json={"annotations": alert.get("annotations") or {}, "generator": alert.get("generatorURL")},
                                 started_at=parse_time(alert.get("startsAt")) or now())
        db.add(event)
        db.flush()
        report["created"].append(event.id)
        peer = db.scalar(select(OperationalEvent).where(OperationalEvent.correlation_key == event.correlation_key,
                                                        OperationalEvent.incident_id.is_not(None),
                                                        OperationalEvent.status != "resolved", OperationalEvent.id != event.id))
        if peer is not None:
            event.incident_id, event.healing_run_id = peer.incident_id, peer.healing_run_id
            continue
        log = f"Alert {name} ({event.severity}) on {event.correlation_key}: {summary}\n" + \
            "\n".join(f"{k}={v}" for k, v in sorted(labels.items()))
        incident = incident_service.record(db, signal=log, diagnosis=deterministic_diagnosis(log, reason="alert correlation"),
                                           source="alertmanager")
        event.incident_id = incident.id
        runs = healing_service.detect(db, [alert], trigger="alert")
        if runs:
            event.healing_run_id = runs[0].id
            report["healing_runs"].append(runs[0].id)
    db.commit()
    return report
