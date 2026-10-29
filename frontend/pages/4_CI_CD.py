import streamlit as st
from client import setup, api

setup("CI/CD pipelines")
if st.button("Refresh workflow runs"):
    st.session_state["runs"] = api("GET", "/api/pipelines")
for run in st.session_state.get("runs") or []:
    with st.expander(f"{run['workflow']} · {run['run_id']} · {run['conclusion'] or run['status']}"):
        st.json(run)
        st.link_button("Open GitHub Actions", run["url"])
        if st.button("Read actual job results", key=str(run["run_id"])):
            st.json(api("GET", f"/api/pipelines/{run['run_id']}"))
if st.button("Dispatch CI on main"):
    result = api("POST", "/api/pipelines/trigger", json={})
    if result:
        st.json(result)
