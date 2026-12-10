"""Dashboard, Monitoring, Watchdog, Self-healing and Incidents summaries: every figure comes from the API.

Rows are seeded in the test database and the expected figures are computed here from those rows, independently
of the page code. External systems (Prometheus, the self-test's retrieval) are mocked as in test_frontend.
"""
import copy
import statistics
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
from streamlit.testing.v1 import AppTest

from backend.core.config import settings
from backend.core.database import get_db
from backend.main import app
from backend.models.tables import HealingRun, Heartbeat, Incident, OperationalEvent
from tests import test_frontend
from tests.test_frontend import FRONTEND, TOKEN, clean, page

ui = test_frontend.ui  # the shared UI test backend fixture


def seed(*rows):
    with contextmanager(app.dependency_overrides[get_db])() as db:
        db.add_all(rows)
        db.commit()


def utc_now():
    # Stored like the backend's own rows read back from SQLite: naive UTC.
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def run(state, detected, heal=None, kind=None):
    return HealingRun(fingerprint="f" * 64, namespace="nexora-chaos", deployment="chaos-shop", status=state,
                      alert="KubePodCrashLooping", plan_json={"kind": kind} if kind else {}, detected_at=detected,
                      resolved_at=detected + timedelta(seconds=heal) if heal is not None else None)


def spoken(seconds):
    """The pages' duration wording, written out independently."""
    if seconds >= 60:
        return f"{int(seconds // 60)} min {int(seconds % 60)} s"
    return f"{seconds:g} s"


def truncated(part, whole):
    return f"{part * 1000 // whole / 10:g}%"


def metrics(view):
    return {m.label: m for m in view.metric}


def chart_frames(view):
    """The data behind every st.bar_chart / st.line_chart on the page."""
    import pyarrow as pa

    return [pa.ipc.open_stream(chart.proto.datasets[0].data.data).read_pandas() for chart in view.get("vega_lite_chart")]


def serve(monkeypatch, ui, responses):
    """Serve fixed (status, body) responses for GET paths in front of the UI test backend."""
    def request(method, url, **kwargs):
        path = urlsplit(url).path
        if method == "GET" and path in responses:
            ui.calls.append((method, path, copy.deepcopy(kwargs)))
            code, body = responses[path]
            return httpx.Response(code, json=body, request=httpx.Request(method, url))
        return ui.request(method, url, **kwargs)

    monkeypatch.setattr(httpx, "request", request)


def dashboard(token=""):
    view = AppTest.from_file(str(FRONTEND / "app.py"), default_timeout=30)
    if token:
        view.session_state["admin_token"] = token
    return view.run()


def test_dashboard_health_tiles_come_from_the_apis(ui, monkeypatch):
    now = utc_now()
    heals = [120, 300, 45]
    seed(*[run("healed", now - timedelta(hours=n + 1), heal) for n, heal in enumerate(heals)],
         run("redeploy_failed", now - timedelta(hours=5)), run("needs_human", now - timedelta(days=9)))
    in_window = len(heals) + 1  # the needs_human run is older than the 7-day reliability window
    ui.deployments = [ui.deployments[0], {**ui.deployments[0], "name": "worker", "status": "not_ready"}]
    alerts = [{"name": "A", "state": "firing", "severity": "critical"}, {"name": "B", "state": "firing", "severity": "warning"},
              {"name": "C", "state": "pending", "severity": "warning"}]
    failed = {"passed": False, "checks": [{"name": "static_analysis", "passed": True, "ms": 1},
                                          {"name": "runbook_retrieval", "passed": False, "ms": 9}]}
    # The self-test answers 503 with its failed result; the tile must show it, not hide it behind an error banner.
    serve(monkeypatch, ui, {"/api/selftest": (503, failed), "/api/monitoring/alerts": (200, alerts)})
    view = dashboard(TOKEN)
    clean(view)
    tiles = metrics(view)
    assert tiles["Functional self-test"].value == "Failed"
    assert tiles["Functional self-test"].delta == "1 of 2 checks passed"
    assert any("runbook_retrieval" in c.value for c in view.caption)
    assert tiles["Healthy workloads"].value == "1/2" and tiles["Healthy workloads"].delta == "1 not healthy"
    assert tiles["Firing alerts"].value == "2" and tiles["Firing alerts"].delta == "1 pending"
    # Outside a cluster the backend cannot read Argo CD: the tile says so instead of inventing a sync state.
    assert tiles["GitOps sync / health"].value == "Unavailable"
    assert "503" in tiles["GitOps sync / health"].delta
    # Rolling: the newest decided runs whatever their age (all 5 here, so 3 of 5); the 7-day figure beside it
    # counts the decided runs inside the window (3 of 4: the needs_human run is older).
    recent = len(heals) + 2
    expected_rate = round(len(heals) / recent, 3)
    tile_name = f"Self-healing success (last {recent} runs)"
    assert tiles[tile_name].value == f"{int(expected_rate * 1000) / 10:g}%"
    assert tiles[tile_name].delta == f"{len(heals)} of {recent} healed · 7 days: {len(heals)} of {in_window}"
    assert tiles["Mean time to heal (7 days)"].value == spoken(round(statistics.mean(heals)))


def test_dashboard_without_data_or_access_shows_no_invented_figures(ui):
    view = dashboard()
    clean(view)
    tiles = metrics(view)
    assert tiles["GitOps sync / health"].value == "Sign in required"
    assert tiles["Self-healing success"].value == "Operator access"
    assert tiles["Mean time to heal"].value == "Operator access"
    assert not any(c[1] in {"/api/gitops/status", "/api/operations/overview"} for c in ui.calls)
    ui.deployments = []
    view = dashboard(TOKEN)
    clean(view)
    tiles = metrics(view)
    assert tiles["Self-healing success (last 0 runs)"].value == "no data yet"
    assert tiles["Self-healing success (last 0 runs)"].delta == "No decided runs yet"
    assert tiles["Mean time to heal (7 days)"].value == "no data yet"
    assert tiles["Healthy workloads"].value == "0/0" and tiles["Healthy workloads"].delta == "No workloads returned"
    assert tiles["Firing alerts"].value == "0" and tiles["Functional self-test"].value == "Passed"


def test_monitoring_compares_live_values_with_the_configured_targets(ui, monkeypatch):
    ui.metrics["metrics"]["backend_api_p95"] = [{"value": [1, "0.25"]}]
    ui.metrics["metrics"]["backend_error_rate"] = [{"value": [1, "0.08"]}]
    targets = ui.client.get("/api/operations/targets").json()
    stamp = 1_764_000_000
    history = {"retrieved_at": "2026-12-02T10:00:00Z", "failures": {}, "metrics": {
        "cpu_cores": [{"metric": {"nexora_metric": "cpu_cores"},
                       "values": [[stamp, "0.5"], [stamp + 30, "NaN"], [stamp + 60, "0.75"]]}],
        "memory_bytes": []}}
    alerts = [{"name": "A", "state": "firing", "severity": "critical"}, {"name": "B", "state": "firing", "severity": "warning"},
              {"name": "C", "state": "pending", "severity": "warning"}, {"name": "D", "state": "firing", "severity": None}]
    serve(monkeypatch, ui, {"/api/monitoring/history": (200, history), "/api/monitoring/alerts": (200, alerts)})
    view = page("6_Monitoring.py")
    clean(view)
    kpis = metrics(view)
    api_ms, limit_ms = 250, targets["api_p95_seconds"] * 1000
    assert kpis["Backend API P95 vs target"].value == f"{api_ms:,.0f} ms"
    verdict = "Within target" if api_ms <= limit_ms else "Above target"
    assert kpis["Backend API P95 vs target"].delta.startswith(verdict)
    error_pct, limit_pct = 8.0, targets["error_rate"] * 100
    assert error_pct > limit_pct
    assert kpis["Backend error rate vs target"].delta == (f"Above target · {error_pct - limit_pct:,.2f} % over {limit_pct:,.2f} %")
    # No generation samples: an empty state, not 0 s within target.
    assert kpis["Generation P95 vs target"].value == "No samples"
    assert kpis["Generation P95 vs target"].delta == f"target ≤ {targets['generation_p95_seconds']:,.1f} s"

    cpu = chart_frames(view)[0]  # the last 30 minutes and the alerts load with the page
    assert sorted(cpu.select_dtypes("number").stack().tolist()) == [0.5, 0.75]  # the NaN sample is not drawn
    assert any(c.value == "No samples in this window: Memory (MiB)" for c in view.caption)

    shown = metrics(view)
    assert shown["Active alerts"].value == str(len(alerts))
    assert shown["Firing"].value == str(sum(a["state"] == "firing" for a in alerts))
    assert shown["Pending"].value == str(sum(a["state"] == "pending" for a in alerts))
    severity = chart_frames(view)[-1].set_index("severity")["count"].to_dict()
    assert severity == dict(Counter(a["severity"] or "unlabelled" for a in alerts))


def test_monitoring_history_without_samples_says_so(ui, monkeypatch):
    serve(monkeypatch, ui, {"/api/monitoring/history": (200, {"metrics": {"cpu_cores": [], "error_rate": []},
                                                              "failures": {}, "retrieved_at": "now"})})
    view = page("6_Monitoring.py")
    clean(view)
    assert not view.get("vega_lite_chart")
    assert any("No samples in this window" in item.value for item in view.info)


def test_watchdog_headline_and_event_breakdown_are_computed_from_recorded_events(ui, monkeypatch):
    now = utc_now()

    def event(kind, status, started, seen, resolved=None, source="alertmanager"):
        return OperationalEvent(source=source, kind=kind, key=kind + status + str(started), status=status,
                                correlation_key="nexora/" + kind, summary=kind, severity="critical",
                                started_at=now - timedelta(seconds=started), first_seen=now - timedelta(seconds=seen),
                                last_seen=now - timedelta(seconds=seen),
                                resolved_at=now - timedelta(seconds=resolved) if resolved is not None else None)

    events = [event("NexoraHighLatency", "firing", 700, 640), event("KubePodCrashLooping", "escalated", 900, 780),
              event("KubePodCrashLooping", "resolved", 2000, 1970, 1400),
              event("worker_down", "resolved", 1000, 1000, 400, source="watchdog")]
    heals = [100, 260]
    seed(*events, *[run("healed", now - timedelta(hours=1 + n), heal) for n, heal in enumerate(heals)],
         run("validation_failed", now - timedelta(hours=4)),
         Heartbeat(name="backup", status="ok", deadline_seconds=600, last_seen=now - timedelta(seconds=900)),
         Heartbeat(name="worker", status="ok", deadline_seconds=600, last_seen=now - timedelta(seconds=10)))
    view = page("14_Operations.py", TOKEN)
    clean(view)
    alert_rows = [(700, 640), (900, 780), (2000, 1970)]  # (started, first seen) seconds ago, Alertmanager only
    recovered = [(2000, 1400), (1000, 400)]  # (started, resolved)
    shown = metrics(view)
    assert shown["MTTD (7 days)"].value == spoken(round(statistics.mean(s - f for s, f in alert_rows)))
    assert shown["MTTR (7 days)"].value == spoken(round(statistics.mean(s - r for s, r in recovered)))
    assert shown["Self-healing MTTR"].value == spoken(round(statistics.mean(heals)))
    assert shown["Healing success (last 3 decided runs)"].value == f"{int(round(len(heals) / 3, 3) * 1000) / 10:g}%"
    assert shown["Escalations"].value == "1"
    still_open = sum(e.status != "resolved" for e in events)
    assert shown["Open events"].value == str(still_open)
    assert shown["Events (7 days)"].value == str(len(events))
    assert shown["Resolved"].value == str(len(events) - still_open)
    (kinds,) = chart_frames(view)
    table = kinds.pivot_table(index="kind", columns=kinds.columns[1], values=kinds.columns[2], aggfunc="sum")
    assert table.loc["KubePodCrashLooping"].to_dict() == {"open": 1, "recently resolved": 1}
    assert table.loc["worker_down"].to_dict() == {"open": 0, "recently resolved": 1}
    beats = view.dataframe[-1].value.set_index("activity")
    assert beats.loc["backup", "state"] == "Degraded (overdue)" and bool(beats.loc["backup", "overdue"])
    assert beats.loc["worker", "state"] == "Successful (ok)"


def test_watchdog_failed_self_test_stays_visible_and_empty_figures_are_not_zero(ui, monkeypatch):
    failed = {"passed": False, "checks": [{"name": "database", "passed": False, "ms": 3}]}
    serve(monkeypatch, ui, {"/api/selftest": (503, failed)})
    view = page("14_Operations.py", TOKEN)
    assert not view.exception
    assert any("FAILED" in e.value and "0 of 1 checks passed" in e.value for e in view.error)
    assert view.dataframe[0].value["state"].tolist() == ["Failed"]
    shown = metrics(view)
    assert [shown[k].value for k in ["MTTD (7 days)", "MTTR (7 days)", "Self-healing MTTR",
                                     "Healing success (last 0 decided runs)"]] == \
        ["no data yet"] * 4
    assert shown["Escalations"].value == "0" and shown["Open events"].value == "0"  # counted: nothing happened
    assert any("No open or recently resolved events recorded" in c.value for c in view.caption)


def test_self_healing_headline_and_breakdowns_match_the_recorded_runs(ui):
    now = utc_now()
    rows = [("healed", 120, "rollback"), ("healed", 45, "increase_memory"), ("healed", 300, "rollback"),
            ("redeploy_failed", None, "rollback"), ("needs_human", None, None), ("awaiting_approval", None, "restart")]
    seed(*[run(state, now - timedelta(hours=n + 1), heal, kind) for n, (state, heal, kind) in enumerate(rows)])
    view = page("13_Self_Healing.py", TOKEN)
    clean(view)
    heals = [heal for state, heal, _ in rows if state == "healed"]
    shown = metrics(view)
    assert shown["Runs"].value == str(len(rows))
    assert shown["Healed"].value == f"{len(heals)} of {len(rows)} ({truncated(len(heals), len(rows))})"
    assert shown["Median detection to verified heal"].value == spoken(statistics.median(heals))
    assert shown["Median detection to verified heal"].delta == f"from {len(heals)} healed run(s)"
    assert shown["Awaiting approval"].value == "1"
    canonical = {"healed": "Recovered", "redeploy_failed": "Failed", "needs_human": "Blocked", "awaiting_approval": "Blocked"}
    states, kinds = chart_frames(view)
    assert dict(zip(states["state"], states["count"])) == dict(Counter(canonical[s] for s, _, _ in rows))
    assert dict(zip(kinds["remediation"], kinds["count"])) == dict(Counter(k or "no plan proposed" for _, _, k in rows))
    assert len([e for e in view.expander if e.label.startswith("#")]) == len(rows)  # per-run details remain


def test_self_healing_without_runs_shows_an_empty_state(ui):
    view = page("13_Self_Healing.py", TOKEN)
    clean(view)
    assert any("No self-healing runs yet" in item.value for item in view.info)
    assert not view.metric and not view.get("vega_lite_chart")


def test_incident_counts_and_verified_share_match_the_remembered_incidents(ui):
    rows = [("oom_killed", "critical", "passed", "deployed"), ("oom_killed", "warning", "failed", "not_deployed"),
            ("image_pull", "critical", "passed", "rolled_back"), ("unknown", "unknown", "not_run", "not_deployed")]
    seed(*[Incident(signature=str(n) * 64, signal=f"failure {n}", summary=f"Failure {n}", category=category,
                    severity=severity, validation_status=validation, deployment_status=deployment, occurrences=n + 1)
           for n, (category, severity, validation, deployment) in enumerate(rows)])
    view = page("12_Incident_Memory.py", TOKEN)
    clean(view)
    verified = sum(v == "passed" and d == "deployed" for _, _, v, d in rows)
    shown = metrics(view)
    assert shown["Incidents"].value == str(len(rows))
    # Every row is a diagnosed failure (source "diagnosis"), which NEXORA repairs itself, so all count.
    assert shown["Verified fixes"].value == f"{verified} of {len(rows)} ({truncated(verified, len(rows))})"
    assert shown["Ended"].value == f"1 of {len(rows)} ({truncated(1, len(rows))})"
    assert shown["Recurrences"].value == str(sum(range(len(rows))))
    categories, severities, outcomes = chart_frames(view)
    assert dict(zip(categories["category"], categories["count"])) == dict(Counter(c for c, _, _, _ in rows))
    assert dict(zip(severities["severity"], severities["count"])) == dict(Counter(s for _, s, _, _ in rows))
    assert dict(zip(outcomes["outcome"], outcomes["count"])) == {"Recovered": 1, "Failed": 2, "Degraded": 1}
    assert len([e for e in view.expander if e.label.startswith("#")]) == len(rows)


def test_incident_memory_without_incidents_has_no_figures(ui):
    view = page("12_Incident_Memory.py", TOKEN)
    clean(view)
    assert any("No remembered incidents yet" in item.value for item in view.info)
    assert not view.metric and not view.get("vega_lite_chart")


def test_targets_used_by_monitoring_are_the_backend_configuration(client):
    assert client.get("/api/operations/targets").json()["api_p95_seconds"] == settings().api_latency_target_seconds
