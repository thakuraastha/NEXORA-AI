"""Reliability figures computed from recorded timestamps only (never estimated or simulated)."""
from collections import Counter
from datetime import datetime, timedelta, timezone

from prometheus_client import Gauge
from sqlalchemy import select

from backend.models.tables import HealingRun, OperationalEvent
from backend.services.watchdog_kinds import SIGNAL_KINDS

GAUGES = {
    "mttd_seconds": Gauge("nexora_mttd_seconds", "Mean time to detect (alert start to NEXORA receipt), 7 days"),
    "mttr_seconds": Gauge("nexora_mttr_seconds", "Mean time to recover (alert start to resolution), 7 days"),
    "healing_mttr_seconds": Gauge("nexora_healing_mttr_seconds", "Mean detection-to-verified-heal time, 7 days"),
    "healing_success_rate": Gauge("nexora_healing_success_ratio", "Share of healing runs verified healed, 7 days"),
    "open_events": Gauge("nexora_open_operational_events", "Unresolved deduplicated operational events"),
    "escalations": Gauge("nexora_escalated_events", "Events whose automatic recovery was exhausted, 7 days"),
}


def mean_seconds(pairs):
    values = [(end - start).total_seconds() for start, end in pairs if start and end and end >= start]
    return round(sum(values) / len(values)) if values else None


def aware(value):
    return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)


# Healing runs that never reached a healing decision: replaced by a newer run for the same failure, ended
# because the failure stopped on its own, a research baseline that deliberately does not heal, or still in
# progress. They are reported, but not counted as failed heals.
NOT_DECIDED = {"superseded", "cleared", "skipped_baseline", "detected", "diagnosing", "validating",
               "awaiting_approval", "approved", "stale"}


RECENT_RUNS = 20  # rolling window: the newest decided self-healing runs, whatever their age


def recent_healing(db, size=RECENT_RUNS):
    """Healed share of the newest ``size`` decided runs: how the current self-healing performs. The 7-day
    figure next to it still counts every decided run in the window, including earlier failures."""
    newest = [r for r in db.scalars(select(HealingRun).order_by(HealingRun.detected_at.desc()).limit(size * 5))
              if r.status not in NOT_DECIDED][:size]
    healed = sum(r.status == "healed" for r in newest)
    return {"recent_runs": len(newest), "recent_healed": healed,
            "recent_success_rate": round(healed / len(newest), 3) if newest else None,
            "recent_since": newest[-1].detected_at.isoformat() if newest else None}


def reliability(db, days=7):
    """MTTD and MTTR from recorded timestamps (never estimated). Alerts: detection = NEXORA receipt minus
    the alert's own start; recovery = resolution minus start. Healing: detection to verified heal."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    events = [e for e in db.scalars(select(OperationalEvent).where(OperationalEvent.first_seen >= since))]
    runs = [r for r in db.scalars(select(HealingRun).where(HealingRun.detected_at >= since))]
    alert_events = [e for e in events if e.source == "alertmanager"]
    healed = [r for r in runs if r.status == "healed"]
    decided = [r for r in runs if r.status not in NOT_DECIDED]
    return {
        "window_days": days,
        "events": len(events), "open_events": sum(e.status != "resolved" for e in events),
        "mttd_seconds": mean_seconds([(aware(e.started_at), aware(e.first_seen)) for e in alert_events]),
        # Correlation signals resolve by ageing out of their window, not by recovery: not part of MTTR.
        "mttr_seconds": mean_seconds([(aware(e.started_at), aware(e.resolved_at)) for e in events
                                      if e.resolved_at and e.kind not in SIGNAL_KINDS]),
        # Success = healed / runs that reached a decision (healed, failed, needs a person, rejected...).
        "healing_runs": len(decided), "healed": len(healed), "healing_runs_total": len(runs),
        "healing_not_decided": dict(Counter(r.status for r in runs if r.status in NOT_DECIDED)),
        "healing_success_rate": round(len(healed) / len(decided), 3) if decided else None,
        **recent_healing(db),
        "healing_mttr_seconds": mean_seconds([(aware(r.detected_at), aware(r.resolved_at)) for r in healed]),
        "recovery_attempts": sum(len(e.recovery_log or []) for e in events),
        "escalations": sum(e.status == "escalated" for e in events),
    }




def publish(db):
    figures = reliability(db)
    for name, gauge in GAUGES.items():
        value = figures.get(name)
        gauge.set(value if value is not None else float("nan"))
    return figures
