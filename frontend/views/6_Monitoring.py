import streamlit as st
from client import setup, snapshot, snapshot_note, project_flow, cached_get
import insights

setup("Monitoring")
active = project_flow(3)
st.caption(
    "Traffic includes probes, scrapes and verification requests. It is not a measurement of production user demand."
)
if active:
    st.caption(
        "Project workload cards are scoped to this project’s Kubernetes preview. Backend API, model latency and release-duration cards describe the NEXORA platform and are labelled separately."
    )
    if st.button("Verify this project's deployed version"):
        from client import api

        st.session_state[f"monitor.lineage.{active['id']}.{active['content_hash']}"] = api(
            "GET", f"/api/projects/{active['id']}/journey"
        )
    lineage = st.session_state.get(f"monitor.lineage.{active['id']}.{active['content_hash']}")
    if lineage:
        st.info(lineage["monitoring"])
        if lineage.get("image"):
            st.code(lineage["image"], language="text")
        for error in lineage["errors"]:
            st.warning(error)
    else:
        st.info("Verify the deployed version to connect this project's release to cluster monitoring.")
def kpi_header(metrics, targets):
    """Live platform values against the configured targets (/api/operations/targets)."""
    st.subheader("Targets")
    if not targets:
        st.caption("Targets are unavailable, so live values cannot be compared.")
        return
    rows = [("backend_api_p95", "Backend API P95 vs target", targets.get("api_p95_seconds"), 1000, "ms", "{:,.0f}"),
            ("backend_error_rate", "Backend error rate vs target", targets.get("error_rate"), 100, "%", "{:,.2f}"),
            ("generation_p95", "Generation P95 vs target", targets.get("generation_p95_seconds"), 1, "s", "{:,.1f}")]
    for col, (key, label, target, scale, unit, pattern) in zip(st.columns(len(rows)), rows):
        value = insights.series_value(metrics.get(key), scale)
        limit = None if target is None else target * scale
        verdict = insights.target_check(value, limit)
        if value is None:
            col.metric(label, "No samples", delta=f"target ≤ {pattern.format(limit)} {unit}" if limit is not None else None,
                       delta_color="gray", delta_arrow="off")
            continue
        gap = pattern.format(abs(value - limit)) + " " + unit if limit is not None else ""
        col.metric(label, pattern.format(value) + " " + unit,
                   delta=(f"Within target · {gap} under {pattern.format(limit)} {unit}" if verdict == "within" else
                          f"Above target · {gap} over {pattern.format(limit)} {unit}" if verdict == "above" else None),
                   delta_color="green" if verdict == "within" else "red", delta_arrow="off" if verdict == "within" else "up")
    st.caption(f"Live values from the latest Prometheus retrieval over a {targets.get('window_minutes', 5)}-minute rate "
               "window. Availability is not exposed by /api/monitoring; Blackbox probes record it in Prometheus.")


def history_charts(history):
    """One line chart per metric of the last 30 minutes; empty series are named, never drawn as zero."""
    st.caption("Last 30 minutes, 30-second resolution, retrieved " + str(history.get("retrieved_at", "")))
    empty = []
    shown = 0
    for key, series in history.get("metrics", {}).items():
        name, unit, scale = insights.SERIES.get(key, (key, "", 1))
        frame = insights.history_frame(series, scale)
        title = name + (f" ({unit})" if unit else "")
        if frame is None:
            empty.append(title)
            continue
        shown += 1
        st.markdown(f"**{title}**")
        st.line_chart(frame, height=180, y_label=unit or None)
    if not shown:
        st.info("No samples in this window. Prometheus returned no data points for any metric.")
    if empty:
        st.caption("No samples in this window: " + ", ".join(empty))
    for metric, message in history.get("failures", {}).items():
        st.warning(f"{metric}: {message}")


def alerts_summary(alerts):
    counts = insights.alert_counts(alerts)
    cols = st.columns(3)
    cols[0].metric("Active alerts", counts["total"])
    cols[1].metric("Firing", counts["by_state"].get("firing", 0))
    cols[2].metric("Pending", counts["by_state"].get("pending", 0))
    if counts["by_severity"]:
        insights.counts_chart(counts["by_severity"], "severity")
    real, _ = insights.split_alerts(alerts)
    if real:
        st.dataframe(real, hide_index=True)
    else:
        st.success("No alert is firing or pending.")
    if counts["heartbeat"]:
        st.caption("Alerting pipeline heartbeat: OK (Prometheus's always-on Watchdog alert is being delivered).")


application, platform = st.tabs(["Application Metrics", "Platform Health"])
with application:
    refresh = st.button("Refresh live metrics", icon=":material/refresh:")
    if refresh:
        from client import invalidate

        invalidate("monitor.history.all", "monitor.alerts", "monitor.topology", "monitor.selftest", "monitor.workloads")
    record = snapshot(
        "monitor.metrics." + str(active["id"] if active else "all"),
        "/api/monitoring" + ("?project_id=" + str(active["id"]) if active else ""),
        refresh,
    )
    snapshot_note(record)
    result = record["value"]
    targets = cached_get("monitor.targets", "/api/operations/targets")
    if result is not None:
        kpi_header(result["metrics"], targets)
        st.link_button("Open real Grafana dashboard", result["grafana_url"])
        st.caption("Grafana has a separate administrator account. The README documents how to retrieve its local password.")
        if result.get("scope"):
            st.caption(
                "Metric source: "
                + result["scope"]["namespace"]
                + "/"
                + result["scope"]["workload"]
                + " · platform latency cards remain workspace-wide"
            )
        labels = list(insights.SERIES.items())
        for offset in range(0, len(labels), 2):
            for col, (key, (label, unit, scale)) in zip(st.columns(2), labels[offset : offset + 2]):
                value = insights.series_value(result["metrics"].get(key, []), scale)
                col.metric(label, "No data" if value is None else f"{value:,.3g} {unit}".strip())
        for metric, message in result.get("failures", {}).items():
            st.warning(f"{metric}: {message}")
        st.caption(result["note"])
        st.subheader("Last 30 minutes")
        history = insights.fetch("monitor.history." + str(active["id"] if active else "all"),
                                 "/api/monitoring/history" + ("?project_id=" + str(active["id"]) if active else ""))
        if history["value"]:
            history_charts(history["value"])
        else:
            st.caption("History unavailable: " + (history["error"] or "no response"))
        with st.expander("Raw Prometheus series and sample timestamps"):
            st.json(result["metrics"])
    else:
        st.info("No monitoring data is available. Verify the Prometheus connection and refresh.")

    with st.expander("Latency targets and investigation"):
        if targets:
            st.caption(
                f"Initial targets: API P95 ≤ {targets['api_p95_seconds']}s · generation P95 ≤ {targets['generation_p95_seconds']}s · server error ratio ≤ {targets['error_rate']:.0%}"
            )
            if targets.get("logs_url"):
                st.link_button("Explore logs (Cloud Logging)", targets["logs_url"])
            else:
                st.caption("The log explorer link is not configured on this backend.")
            st.caption("Request traces (by request ID) are in Workspace tools.")

    st.subheader("Alerts")
    alerts = insights.fetch("monitor.alerts", "/api/monitoring/alerts")
    if alerts["value"] is None:
        st.caption("Alerts unavailable: " + (alerts["error"] or "no response"))
    elif alerts["value"]:
        alerts_summary(alerts["value"])
    else:
        st.success("No alert is firing or pending.")
with platform:
    st.caption("Live topology and service availability are separate from project metrics.")
    selftest = insights.fetch("monitor.selftest", "/api/selftest", accept=(200, 503))["value"]
    workloads = insights.fetch("monitor.workloads", "/api/deployments")["value"]
    cols = st.columns(2)
    if selftest and "passed" in selftest:
        checks = selftest.get("checks", [])
        cols[0].metric("Functional self-test", "Passed" if selftest["passed"] else "Failed",
                       delta=f"{sum(c.get('passed') is True for c in checks)} of {len(checks)} checks passed",
                       delta_color="green" if selftest["passed"] else "red", delta_arrow="off")
    else:
        cols[0].metric("Functional self-test", "Unavailable")
    if workloads is not None:
        healthy = sum(w.get("status") == "healthy" for w in workloads)
        cols[1].metric("Healthy workloads", f"{healthy}/{len(workloads)}",
                       delta="All ready" if workloads and healthy == len(workloads) else f"{len(workloads) - healthy} not ready",
                       delta_color="green" if workloads and healthy == len(workloads) else "orange", delta_arrow="off")
    else:
        cols[1].metric("Healthy workloads", "Unavailable")
    if selftest and selftest.get("checks"):
        st.dataframe([{"check": c.get("name"), "result": "Passed" if c.get("passed") is True else "Failed",
                       "duration (ms)": c.get("ms")} for c in selftest["checks"]], hide_index=True, width="stretch")
    if workloads:
        st.dataframe([{k: w.get(k) for k in ("name", "namespace", "status", "ready_replicas", "desired_replicas")}
                      for w in workloads], hide_index=True, width="stretch")
    topology = insights.fetch("monitor.topology", "/api/operations/topology")["value"]
    if topology:
        st.subheader("Topology")
        st.caption("Observed at " + topology["observed_at"])
        st.dataframe(topology.get("components", []), hide_index=True)
        st.dataframe(topology.get("workloads", []), hide_index=True)
        if topology.get("cluster_error"):
            st.warning(topology["cluster_error"])
    st.caption("Blackbox availability and functional checks are recorded in Prometheus. Inspect actual alerts in Logs & alerts.")
    st.page_link("views/23_Logs.py", label="Inspect alerts and correlated logs")
