import math
import streamlit as st
from client import setup, snapshot, snapshot_note, project_flow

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
application, platform, checks = st.tabs(["Application Metrics", "Platform Health", "Nagios Checks"])
with application:
    refresh = st.button("Retrieve live Prometheus metrics")
    record = snapshot(
        "monitor.metrics." + str(active["id"] if active else "all"),
        "/api/monitoring" + ("?project_id=" + str(active["id"]) if active else ""),
        refresh,
    )
    snapshot_note(record)
    result = record["value"]
    if result is not None:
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
        labels = [
            ("cpu_cores", "CPU usage", "cores", 1),
            ("memory_bytes", "Memory", "MiB", 1 / (1024**2)),
            ("ready_pods", "Ready pods", "", 1),
            ("restarts", "Container restarts", "", 1),
            ("requests_per_second", "HTTP requests", "req/s", 1),
            ("error_rate", "Server error rate", "%", 100),
            ("p95_latency_seconds", "P95 latency", "ms", 1000),
            ("available_replicas", "Available replicas", "", 1),
            ("backend_api_p95", "Backend API P95", "ms", 1000),
            ("generation_p95", "Generation P95", "s", 1),
            ("backend_error_rate", "Backend errors", "%", 100),
            ("deployment_duration", "Average release duration", "s", 1),
        ]
        for offset in range(0, len(labels), 2):
            for col, (key, label, unit, scale) in zip(st.columns(2), labels[offset : offset + 2]):
                series = result["metrics"].get(key, [])
                try:
                    value = sum(float(item["value"][1]) for item in series) * scale
                    text = f"{value:,.3g} {unit}".strip() if series and math.isfinite(value) else "No data"
                except (TypeError, ValueError, KeyError, IndexError):
                    text = "No data"
                col.metric(label, text)
        for metric, message in result.get("failures", {}).items():
            st.warning(f"{metric}: {message}")
        st.caption(result["note"])
        history_key = "monitor.history." + str(active["id"] if active else "all")
        if st.button("Load last 30 minutes"):
            from client import api

            st.session_state[history_key] = api(
                "GET", "/api/monitoring/history" + ("?project_id=" + str(active["id"]) if active else "")
            )
        history = st.session_state.get(history_key)
        if history:
            import pandas as pd

            for metric, series in history["metrics"].items():
                points = [
                    (pd.to_datetime(float(t), unit="s", utc=True), float(v))
                    for item in series
                    for t, v in item.get("values", [])
                    if math.isfinite(float(v))
                ]
                if points:
                    st.caption(metric)
                    st.line_chart(pd.DataFrame(points, columns=["time", "value"]).set_index("time"))
        with st.expander("Raw Prometheus series and sample timestamps"):
            st.json(result["metrics"])
    else:
        st.info("No monitoring data is available. Verify the Prometheus connection and refresh.")

    with st.expander("Latency targets and investigation"):
        from client import api

        targets = api("GET", "/api/operations/targets")
        if targets:
            st.caption(
                f"Initial targets: API P95 ≤ {targets['api_p95_seconds']}s · generation P95 ≤ {targets['generation_p95_seconds']}s · server error ratio ≤ {targets['error_rate']:.0%}"
            )
            for label, key in [("Explore correlated logs", "logs_url"), ("Explore traces", "traces_url")]:
                if targets.get(key):
                    st.link_button(label, targets[key])
            if not targets.get("logs_url") or not targets.get("traces_url"):
                st.caption(
                    "Log/trace datasource links require workspace configuration. Request traces are available in Workspace tools."
                )

    if st.button("Read active alerts"):
        from client import api

        st.session_state["monitor.alerts"] = api("GET", "/api/monitoring/alerts")
    alerts = st.session_state.get("monitor.alerts")
    if alerts is not None:
        if alerts:
            st.dataframe(alerts, hide_index=True)
        else:
            st.info("No active alerts returned. This does not verify external notification delivery.")
with platform:
    from client import api, authorized
    st.caption("Live topology and service availability are separate from project metrics.")
    if st.button("Retrieve platform topology"):
        st.session_state["monitor.topology"] = api("GET", "/api/operations/topology")
    topology = st.session_state.get("monitor.topology")
    if topology:
        st.caption("Observed at " + topology["observed_at"])
        st.dataframe(topology.get("components", []), hide_index=True)
        st.dataframe(topology.get("workloads", []), hide_index=True)
        if topology.get("cluster_error"):
            st.warning(topology["cluster_error"])
with checks:
    from client import authorized, cached_get
    if authorized("operator"):
        nagios = cached_get("nagios.status", "/api/studio/integrations/nagios")
        if nagios:
            st.info(nagios["status"] + ": " + nagios["detail"])
    else:
        st.info("Operator access is required to inspect integration configuration.")
    st.caption("Blackbox availability and functional checks are recorded in Prometheus. Inspect actual alerts in Logs & alerts.")
    st.page_link("views/23_Logs.py", label="Inspect alerts and correlated logs")
