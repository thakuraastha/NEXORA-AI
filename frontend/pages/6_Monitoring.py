import math
import streamlit as st
from client import setup, snapshot, snapshot_note, steps

setup("Monitoring")
steps(3)
refresh = st.button("Retrieve live Prometheus metrics")
record = snapshot("monitor.metrics", "/api/monitoring", refresh)
snapshot_note(record)
result = record["value"]
if result is not None:
    st.link_button("Open real Grafana dashboard", result["grafana_url"])
    st.caption("Grafana has a separate administrator account. The README documents how to retrieve its local password.")
    labels = [
        ("cpu_cores", "CPU usage", "cores", 1),
        ("memory_bytes", "Memory", "MiB", 1 / (1024**2)),
        ("ready_pods", "Ready pods", "", 1),
        ("restarts", "Container restarts", "", 1),
        ("requests_per_second", "HTTP requests", "req/s", 1),
        ("error_rate", "Server error rate", "%", 100),
        ("p95_latency_seconds", "P95 latency", "ms", 1000),
        ("available_replicas", "Available replicas", "", 1),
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
    st.caption(result["note"])
    with st.expander("Raw Prometheus series and sample timestamps"):
        st.json(result["metrics"])
else:
    st.info("No monitoring data is available. Verify the Prometheus connection and refresh.")
