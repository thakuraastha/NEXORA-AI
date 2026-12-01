import httpx
import streamlit as st
from client import setup, api, authorized, need_admin, BASE, invalidate, cached_get, action_id
import insights

setup("Workspace operations")
st.caption("Back up projects and release history, review access events, or inspect a request trace.")
need_admin()
with st.expander("AI runtime resource controls", expanded=False):
    st.write(
        "These controls operate on the configured Ollama runtime. Model power state is reported by the backend; this page does not infer the cloud VM capacity from local development settings."
    )
    if (cached_get("models", "/api/models") or {}).get("runtime") == "host":
        st.caption("AI runs on your Mac's Ollama, so there is no cluster model to pause.")
    elif st.button("Pause local models to release memory", disabled=not authorized("operator")):
        result = api("POST", "/api/deployments/ollama/power", json={"enabled": False})
        if result:
            invalidate("models")
            st.success("Models paused. Saved projects and monitoring remain available.")
    st.caption("Cloud VM scheduling is managed separately through the existing cloud configuration.")
if st.button("Create verified database backup", disabled=not authorized("operator")):
    result = api("POST", "/api/backups")
    if result:
        st.session_state["operations.backup"] = result
        st.session_state.pop("operations.backup_bytes", None)
item = st.session_state.get("operations.backup")
if item:
    st.success("Backup created and integrity checked")
    st.caption(item["contents"])
    if st.button("Prepare backup download", disabled=not authorized("operator")):
        try:
            response = httpx.get(
                BASE + f"/api/backups/{item['id']}/download",
                headers={"Authorization": "Bearer " + st.session_state.get("admin_token", "").strip(),
                         "X-Request-ID": action_id()},
                timeout=30,
            )
            if response.status_code == 200:
                st.session_state["operations.backup_bytes"] = response.content
            else:
                st.error("Backup download failed; verify operator access and backup integrity")
        except (httpx.HTTPError, ValueError, UnicodeError):
            st.error("Backup download unavailable. Verify the local connection and token.")
    if st.session_state.get("operations.backup_bytes"):
        st.download_button(
            "Download database backup",
            st.session_state["operations.backup_bytes"],
            file_name=f"nexora-{item['id']}.sqlite",
        )
if st.button("Refresh audit, operations and topology", icon=":material/refresh:"):
    from client import invalidate

    invalidate("operations.audit", "operations.slow", "operations.ablation", "operations.topology")
if authorized("operator"):
    st.markdown("**Audit history**")
    audit = insights.fetch("operations.audit", "/api/audit")["value"]
    if audit:
        st.dataframe(audit, hide_index=True)
    elif audit == []:
        st.caption("No audited actions recorded yet.")
trace = st.text_input("Request trace ID", value=st.query_params.get("trace_id", ""), max_chars=32)
if st.button("Inspect trace", disabled=len(trace) != 32):
    result = api("GET", f"/api/traces/{trace}")
    if result is not None:
        st.session_state["operations.trace"] = {"id": trace, "spans": result}
saved_trace = st.session_state.get("operations.trace")
if saved_trace and saved_trace["id"] == trace:
    st.dataframe(saved_trace["spans"], hide_index=True)
st.info(
    "Restore is an offline operation. Follow docs/OPERATIONS.md after stopping the backend and preserving the current database."
)

window = "&".join(f"{target}={st.query_params[source]}" for source, target in [("from", "start_ms"), ("to", "end_ms")]
                  if st.query_params.get(source, "").isdigit())
st.markdown("**Slowest operations" + (" in the selected time window**" if window else " recently**"))
slow = insights.fetch("operations.slow." + window, "/api/traces" + ("?" + window if window else ""))["value"] or []
for span in slow[:8]:
    st.link_button(
        f"Investigate {span['operation']} · {span['duration_seconds']:.2f}s",
        "/Workspace_Operations?trace_id=" + span["trace_id"],
    )
if len(trace) == 32 and st.button("Read correlated local logs"):
    result = api("GET", f"/api/traces/{trace}/logs")
    if result:
        st.session_state["operations.logs"] = {"id": trace, **result}
saved_logs = st.session_state.get("operations.logs")
if saved_logs and saved_logs["id"] == trace:
    st.caption(saved_logs["message"])
    st.code("\n".join(saved_logs["lines"]) or "No matching lines in the recent log window", language="text")

with st.expander("Observed ablation experiments — Table V"):
    st.caption(
        "Controlled, isolated Kubernetes experiments. These counts are not estimates of production failure probability."
    )
    observed = insights.fetch("operations.ablation", "/api/experiments/latest")["value"]
    if observed and observed.get("status") == "observed":
        st.caption("Run: " + observed["run_id"] + " · namespace: " + observed["namespace"])
        st.dataframe(observed["table"], hide_index=True, width="stretch")
        st.json(observed["definitions"])
        import json

        st.download_button(
            "Download complete observed evidence",
            json.dumps(observed, indent=2),
            file_name="nexora-ablation-" + observed["run_id"] + ".json",
            mime="application/json",
        )
    elif observed:
        st.info(observed.get("detail", "No completed run is available."))

with st.expander("Verified runtime topology and service links"):
    topology = insights.fetch("operations.topology", "/api/operations/topology")["value"]
    if topology:
        st.caption("Observed at " + str(topology.get("observed_at", "")) + (" · " + topology["execution"] if topology.get("execution") else ""))
        st.dataframe(topology.get("components", []), hide_index=True)
        if topology.get("nodes"):
            st.dataframe(topology["nodes"], hide_index=True)
        if topology.get("cluster_error"):
            st.warning(topology["cluster_error"])
        for label, url in (topology.get("links") or {}).items():
            st.link_button(label, url)

with st.expander("Workspace, GitHub and Grafana access guide"):
    from pathlib import Path

    guide = Path(__file__).resolve().parents[2] / "docs/ACCESS_GUIDE.md"
    run_guide = guide.with_name("RUN_AND_TROUBLESHOOTING.md")
    if run_guide.is_file():
        st.download_button(
            "Download complete run and troubleshooting guide",
            run_guide.read_text(),
            file_name="NEXORA-run-and-troubleshooting.md",
            mime="text/markdown",
        )
    if guide.is_file():
        st.download_button(
            "Download access and credential guide",
            guide.read_text(),
            file_name="NEXORA-access-guide.md",
            mime="text/markdown",
        )
    else:
        st.info("The access guide is available in the project documentation.")
