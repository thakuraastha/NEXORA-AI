import streamlit as st
from client import setup, api, snapshot, snapshot_note, authorized, need_admin

setup("CI/CD pipelines")
refresh = st.button("Refresh workflow runs")
record = snapshot("ci.runs", "/api/pipelines", refresh)
snapshot_note(record)
runs = record["value"]
if runs == []:
    st.info("No workflow runs returned for the configured repository.")
if any(run["workflow"] == "NEXORA CD" and run.get("conclusion") == "failure" for run in runs or []):
    st.info(
        "The history includes failed or blocked CD runs. Inspect their actual job results for the cause; running application health is shown separately in Kubernetes."
    )
for run in runs or []:
    run_id = run["run_id"]
    with st.expander(f"{run['workflow']} · {run_id} · {run['conclusion'] or run['status']}"):
        st.json(run)
        st.link_button("Open GitHub Actions", run["url"])
        if st.button("Read actual job results", key=f"ci.jobs.{run_id}"):
            st.session_state[f"ci.details.{run_id}"] = api("GET", f"/api/pipelines/{run_id}")
        details = st.session_state.get(f"ci.details.{run_id}")
        if details is not None:
            st.json(details)
need_admin()
if st.button("Dispatch CI on main", disabled=not authorized()):
    response = api("POST", "/api/pipelines/trigger", json={})
    if response is not None:
        st.session_state["ci.dispatch"] = response
if st.session_state.get("ci.dispatch"):
    st.info("CI dispatch requested. Refresh runs to see the real execution; acceptance is not a success result.")
    st.json(st.session_state["ci.dispatch"])
