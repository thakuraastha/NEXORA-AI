import streamlit as st
from client import setup, api

setup("Overview")
projects = api("GET", "/api/projects")
if projects is not None:
    st.metric("Projects", len(projects))
    st.dataframe(
        [{k: v for k, v in p.items() if k not in ("files", "approved_hash")} for p in projects],
        use_container_width=True,
    )
with st.form("create"):
    name = st.text_input("Project name", "my-api")
    description = st.text_input("Description")
    if st.form_submit_button("Create project"):
        if api("POST", "/api/projects", json={"project_name": name, "description": description}):
            st.rerun()

st.subheader("Operational health")
if st.button("Refresh pipeline and cluster health"):
    runs = api("GET", "/api/pipelines")
    deployments = api("GET", "/api/deployments")
    history = api("GET", "/api/rollback-history")
    if runs:
        st.write("Most recent pipeline")
        st.json(runs[0])
    if deployments is not None:
        st.metric("Healthy deployments", sum(d["status"] == "healthy" for d in deployments))
    if history is not None:
        st.write("Recent recovery events")
        st.dataframe(history[:10], use_container_width=True)
