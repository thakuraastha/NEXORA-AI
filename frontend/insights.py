"""Summary figures for the Dashboard, Monitoring, Watchdog, Self-healing and Incidents pages.

Every figure is derived only from backend responses. Missing data returns None (shown as an empty state),
never zero, and failed or degraded states are counted, not filtered out.
"""
import math
import statistics
import time
from collections import Counter
from datetime import datetime, timezone

import httpx
import streamlit as st

import status
from client import BASE, CACHE_SECONDS, action_id, error_detail, fingerprint

# Prometheus series shown on Monitoring: key -> (readable name, unit, scale applied to the raw value).
SERIES = {
    "cpu_cores": ("CPU usage", "cores", 1),
    "memory_bytes": ("Memory", "MiB", 1 / (1024**2)),
    "ready_pods": ("Ready pods", "", 1),
    "restarts": ("Container restarts", "", 1),
    "requests_per_second": ("HTTP requests", "req/s", 1),
    "error_rate": ("Server error rate", "%", 100),
    "p95_latency_seconds": ("P95 latency", "ms", 1000),
    "available_replicas": ("Available replicas", "", 1),
    "backend_api_p95": ("Backend API P95", "ms", 1000),
    "generation_p95": ("Generation P95", "s", 1),
    "backend_error_rate": ("Backend errors", "%", 100),
    "deployment_duration": ("Average release duration", "s", 1),
}


def fetch(key, path, accept=(200,), ttl=CACHE_SECONDS):
    """GET for summary tiles: an unavailable integration is reported on its tile, not as a page-wide error banner.

    Returns {"value", "status", "error"}. Responses whose status is in accept (for example the self-test's 503,
    whose body is the failed result) are data and are cached like client.cached_get; other failures never are.
    """
    token = st.session_state.get("admin_token", "").strip()
    slot = "cache:" + fingerprint(token) + ":" + key
    entry = st.session_state.get(slot)
    if entry and time.monotonic() - entry["at"] < ttl:
        return entry["value"]
    headers = {"X-Request-ID": action_id()}
    if token and all(32 <= ord(char) <= 126 for char in token):
        headers["Authorization"] = "Bearer " + token
    if st.session_state.get("workspace.id"):
        headers["X-NEXORA-Workspace"] = str(int(st.session_state["workspace.id"]))
    try:
        response = httpx.request("GET", BASE + path, headers=headers, timeout=30)
    except httpx.TimeoutException:
        return {"value": None, "status": None, "error": "The backend request timed out."}
    except httpx.RequestError:
        return {"value": None, "status": None, "error": f"Cannot reach the NEXORA backend at {BASE}."}
    if response.status_code not in accept:
        detail = "Sign in with a workspace token." if response.status_code == 401 else error_detail(response)
        return {"value": None, "status": response.status_code, "error": f"{response.status_code}: {detail}"}
    try:
        record = {"value": response.json(), "status": response.status_code, "error": None}
    except ValueError:
        return {"value": None, "status": response.status_code, "error": "The backend returned an unreadable response."}
    st.session_state[slot] = {"value": record, "at": time.monotonic()}
    return record


# Same rule as backend/services/reliability.py: runs that never reached a healing decision are reported,
# not counted as failed heals.
NOT_DECIDED = {"superseded", "cleared", "skipped_baseline", "detected", "diagnosing", "validating",
               "awaiting_approval", "approved", "stale"}
RECENT_RUNS = 20


def healing_figures(runs):
    """Healed share of decided runs overall and of the newest RECENT_RUNS decided runs (runs newest first)."""
    decided = [r for r in runs if r.get("status") not in NOT_DECIDED]
    recent = decided[:RECENT_RUNS]
    return {"decided": len(decided), "healed": sum(r.get("status") == "healed" for r in decided),
            "recent": len(recent), "recent_healed": sum(r.get("status") == "healed" for r in recent),
            "not_decided": len(runs) - len(decided)}


def duration(seconds):
    """Human duration; None means nothing was measured, never zero."""
    if seconds is None:
        return "no data yet"
    if seconds >= 60:
        minutes, rest = divmod(round(seconds), 60)
        return f"{minutes} min {rest} s"
    return f"{round(seconds, 1):g} s"


def percent(part, whole=None):
    """Share as a percentage truncated to one decimal (never rounded up); 'no data yet' when nothing was counted.

    percent(ratio) takes a ratio from the API; percent(part, whole) takes two counts.
    """
    if whole is not None:
        return "no data yet" if not whole else f"{part * 1000 // whole / 10:g}%"
    return "no data yet" if part is None else f"{math.floor(round(part * 1000, 6)) / 10:g}%"


def share(part, whole):
    """'x of y (z%)' from two counts, or 'no data yet' when there is nothing to count."""
    return "no data yet" if not whole else f"{part} of {whole} ({percent(part, whole)})"


def timestamp(value):
    """ISO timestamp from the API as an aware datetime; naive values are UTC (as stored by the backend)."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def series_value(series, scale=1):
    """Instant Prometheus value as the Monitoring cards compute it (sum of returned series); None if no sample."""
    if not series:
        return None
    try:
        value = sum(float(item["value"][1]) for item in series) * scale
    except (TypeError, ValueError, KeyError, IndexError):
        return None
    return value if math.isfinite(value) else None


def target_check(value, target):
    """'within' when value <= target, 'above' otherwise; None when either side is missing."""
    if value is None or target is None:
        return None
    return "within" if value <= target else "above"


def history_frame(series, scale=1):
    """Range-query series as one DataFrame (index: UTC time, one column per returned series); None if empty."""
    import pandas as pd

    columns = {}
    for item in series or []:
        labels = {k: v for k, v in (item.get("metric") or {}).items() if k not in {"__name__", "nexora_metric"}}
        name = ", ".join(f"{k}={v}" for k, v in sorted(labels.items())) or "value"
        points = {}
        for stamp, raw in item.get("values", []):
            try:
                value = float(raw) * scale
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                points[pd.to_datetime(float(stamp), unit="s", utc=True)] = value
        if points:
            columns[name] = pd.Series(points)
    if not columns:
        return None
    return pd.DataFrame(columns).sort_index()


def is_heartbeat(alert):
    """kube-prometheus's 'Watchdog' alert (severity none) fires permanently by design: it proves the alerting
    pipeline works. It is a heartbeat, not a problem, so it is reported apart from the real alerts."""
    return alert.get("name") == "Watchdog" and (alert.get("severity") or "none") == "none"


def split_alerts(alerts):
    alerts = alerts or []
    return [a for a in alerts if not is_heartbeat(a)], [a for a in alerts if is_heartbeat(a)]


def alert_counts(alerts):
    """Prometheus alerts by state and by severity (a missing severity label is counted as 'unlabelled').
    The always-firing alerting heartbeat is reported as ``heartbeat`` and not counted as an alert."""
    alerts, heartbeats = split_alerts(alerts)
    return {"total": len(alerts),
            "by_state": dict(Counter(a.get("state") or "unknown" for a in alerts)),
            "by_severity": dict(Counter(a.get("severity") or "unlabelled" for a in alerts)),
            "heartbeat": "firing" if any(a.get("state") == "firing" for a in heartbeats) else None}


def overdue(beat):
    """A heartbeat silent past its deadline is overdue even if its last report was ok: silence is not success."""
    return beat["age_seconds"] > beat["deadline_seconds"]


def heartbeat_state(beat):
    return "overdue" if beat["status"] == "ok" and overdue(beat) else beat["status"]


def open_signals(overview):
    return [signal for group in (overview.get("incidents") or []) + (overview.get("unattached_signals") or [])
            for signal in group.get("signals", [])]


def events_by_kind(overview):
    """Open signals (every unresolved event the overview lists) and recently resolved events, counted by kind."""
    import pandas as pd

    opened = Counter(signal.get("kind") or "unknown" for signal in open_signals(overview))
    resolved = Counter(event.get("kind") or "unknown" for event in overview.get("recently_resolved") or [])
    kinds = sorted(set(opened) | set(resolved))
    if not kinds:
        return None
    return pd.DataFrame({"open": [opened[k] for k in kinds], "recently resolved": [resolved[k] for k in kinds]},
                        index=pd.Index(kinds, name="kind"))


def heal_seconds(runs):
    """Detection-to-heal seconds of each healed run that has both timestamps (the backend's own definition)."""
    values = []
    for run in runs:
        if run.get("status") != "healed":
            continue
        start, end = timestamp(run.get("detected_at")), timestamp(run.get("resolved_at"))
        if start and end and end >= start:
            values.append((end - start).total_seconds())
    return values


def healing_summary(runs):
    runs = runs or []
    healed = sum(run.get("status") == "healed" for run in runs)
    samples = heal_seconds(runs)
    return {
        "runs": len(runs),
        "healed": healed,
        "median_heal_seconds": statistics.median(samples) if samples else None,
        "heal_samples": len(samples),
        "by_state": dict(Counter(status.STATES[status.resolve(run.get("status"))][0] for run in runs)),
        "by_remediation": dict(Counter(((run.get("plan") or {}).get("kind") or "no plan proposed") for run in runs)),
    }


# Incident sources for which NEXORA itself proposes, validates and deploys a fix. Only these can have a
# verified fix; CI failures, watchdog checks or configuration drift are recorded and end, but nothing deploys.
REPAIRABLE_SOURCES = {"self-healing", "diagnosis"}


def incident_summary(rows):
    rows = rows or []
    recorded = [row["trusted"] for row in rows if isinstance(row.get("trusted"), bool)]
    repairable = [row for row in rows if row.get("source") in REPAIRABLE_SOURCES and isinstance(row.get("trusted"), bool)]
    return {
        "ended": sum(status.resolve(row.get("outcome")) == "recovered" for row in rows),
        "repairable": len(repairable),
        "repaired": sum(row["trusted"] for row in repairable),
        "incidents": len(rows),
        "by_category": dict(Counter(row.get("category") or "not recorded" for row in rows)),
        "by_severity": dict(Counter(row.get("severity") or "not recorded" for row in rows)),
        "by_outcome": dict(Counter(status.STATES[status.resolve(row.get("outcome"))][0] for row in rows)),
        "verified": sum(recorded),
        "recorded": len(recorded),
    }


def counts_chart(counts, label):
    """Bar chart of {category: count}; nothing is drawn for an empty mapping."""
    import pandas as pd

    if counts:
        frame = pd.DataFrame({"count": list(counts.values())}, index=pd.Index(list(counts), name=label))
        st.bar_chart(frame, horizontal=True, height=max(120, 36 * len(counts)))
