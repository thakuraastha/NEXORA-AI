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

from sqlalchemy import or_, select

from backend.models.tables import OperationalEvent
from backend.services.watchdog_kinds import SIGNAL_KINDS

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
    a chaos-shop crash was filed under nexora-monitoring-kube-state-metrics). `rollout` is an Argo Rollouts
    workload (NexoraRolloutAborted); its pods strip to the same key, so an abort and a pod alert share one."""
    namespace = labels.get("namespace", "cluster")
    for field in ("deployment", "statefulset", "daemonset", "rollout", "job_name"):
        if labels.get(field):
            return f"{namespace}/{labels[field]}"
    if labels.get("pod"):
        return f"{namespace}/{POD_SUFFIX.sub('', labels['pod'])}"
    for field in ("service", "instance"):
        if labels.get(field):
            return f"{namespace}/{labels[field]}"
    return f"{namespace}/{labels.get('alertname', 'unknown')}"


def open_peer(db, event):
    """An unresolved event of the same correlation group that already has an incident or self-healing run.
    Correlation signals (Kubernetes Warning events, Argo CD status) only borrow a group's incident, so they
    never count as its anchor: a signal outliving its incident must not pull a new failure into the old one."""
    return db.scalar(select(OperationalEvent).where(OperationalEvent.correlation_key == event.correlation_key,
                                                    or_(OperationalEvent.incident_id.is_not(None),
                                                        OperationalEvent.healing_run_id.is_not(None)),
                                                    OperationalEvent.kind.not_in(SIGNAL_KINDS),
                                                    OperationalEvent.status != "resolved", OperationalEvent.id != event.id)
                     .order_by(OperationalEvent.id))


def ingest(db, alerts):
    """Returns {"created": [...], "refreshed": [...], "resolved": [...], "healing_runs": [...]} event ids."""
    from backend.services import healing_service, incident_service, severity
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
        peer = open_peer(db, event)
        if peer is not None:
            event.incident_id, event.healing_run_id = peer.incident_id, peer.healing_run_id
            continue
        runs = healing_service.detect(db, [alert], trigger="alert")
        if runs:
            # Self-healing records the incident from its full evidence and links this alert to it
            # (healing_service.link_events). A second record from the alert text alone was a duplicate
            # with category and severity "unknown" (live, 1 Dec).
            event.healing_run_id = runs[0].id
            report["healing_runs"].append(runs[0].id)
            continue
        log = f"Alert {name} ({event.severity}) on {event.correlation_key}: {summary}\n" + \
            "\n".join(f"{k}={v}" for k, v in sorted(labels.items()))
        diagnosis = deterministic_diagnosis(log, reason="alert correlation")
        incident = incident_service.record(db, signal=log, diagnosis=diagnosis, source="alertmanager")
        found = incident_service.category(diagnosis)
        incident_service.enrich(db, incident, application=event.correlation_key,
                                category=found if found != "unknown" else f"alert:{name}"[:64],
                                confidence=diagnosis.get("confidence", ""))
        # The alert's severity label is one input; the alert's own evidence and its namespace weigh in too.
        severity.assess(db, incident, namespace=labels.get("namespace"), labels=[("alert label", event.severity)],
                        signals=diagnosis.get("signals"), alert=name)
        event.incident_id = incident.id
    db.commit()
    return report
