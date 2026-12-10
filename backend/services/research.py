"""Research baselines: run the comparison configurations of the research spec on one deployment.

The active baseline is read from the database at the start of every self-healing run (never cached), so an
operator can switch configurations between experiments without a redeploy:

* E - complete NEXORA (default, unchanged behaviour).
* D - NEXORA with AI and RAG as it was before the evidence upgrades: runbook retrieval and incident memory, but
  no Prometheus metric evidence, no business-check evidence, no measured-cause headline override (the headline
  stays the model's) and no deterministic slow-response / CPU-throttling / probe-failure signatures.
* C - AI-assisted diagnosis without RAG: D without runbook retrieval and without incident-memory recall.
  Remediation planning (rule-based, not AI), isolated validation and approval still run.
* B - conventional CI/CD and Kubernetes automation: NEXORA self-healing does nothing (runs are recorded as
  skipped_baseline); only what Kubernetes does on its own (restarts, rolling-update safety) can recover.

Baseline A (manual DevOps recovery) needs a human operator and is deliberately not automated.
"""
from datetime import datetime, timezone

from backend.core.config import settings

BASELINES = ("B", "C", "D", "E")
KEY = "research_baseline"
# Deterministic signatures added after the RAG version; they must not shape the headline in C and D.
LATER_SIGNATURES = frozenset({"slow_response", "cpu_throttled", "probe_failing"})

PROFILES = {
    "E": {"self_healing": True, "metrics": True, "business_check": True, "measured_headline": True,
          "later_signatures": True, "runbooks": True, "memory": True},
    "D": {"self_healing": True, "metrics": False, "business_check": False, "measured_headline": False,
          "later_signatures": False, "runbooks": True, "memory": True},
    "C": {"self_healing": True, "metrics": False, "business_check": False, "measured_headline": False,
          "later_signatures": False, "runbooks": False, "memory": False},
    "B": {"self_healing": False, "metrics": False, "business_check": False, "measured_headline": False,
          "later_signatures": False, "runbooks": False, "memory": False},
}


def profile(baseline):
    return dict(PROFILES[baseline])


def normalize(value):
    value = str(value or "").strip().upper()
    if value not in BASELINES:
        raise ValueError(f"Unknown research baseline {value!r}; choose one of {', '.join(BASELINES)}"
                         + (" (A needs a human operator and is not automated)" if value == "A" else ""))
    return value


def current(db):
    """The active baseline: the operator-set value stored in the database, else the configured default."""
    from backend.models.tables import PlatformSetting

    row = db.get(PlatformSetting, KEY)
    if row is not None:
        try:
            return normalize(row.value)
        except ValueError:
            pass  # never act on a corrupt row; fall back to the configured default
    return settings().research_baseline


def view(db):
    from backend.models.tables import PlatformSetting

    row = db.get(PlatformSetting, KEY)
    baseline = current(db)
    return {"baseline": baseline, "source": "database" if row is not None else "configuration",
            "updated_by": row.updated_by if row is not None else None,
            "updated_at": row.updated_at.isoformat() if row is not None and row.updated_at else None,
            "features": profile(baseline)}


def set_baseline(db, value, actor):
    from backend.models.tables import PlatformSetting

    baseline = normalize(value)
    row = db.get(PlatformSetting, KEY)
    if row is None:
        db.add(PlatformSetting(key=KEY, value=baseline, updated_by=actor[:64]))
    else:
        row.value, row.updated_by = baseline, actor[:64]
        row.updated_at = datetime.now(timezone.utc)
    db.commit()
    return view(db)
