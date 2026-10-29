import streamlit as st
from client import setup, api

setup("AI failure diagnostics")
log = st.text_area("Failure log (secrets are redacted before retrieval and LLM calls)", height=180)
if st.button("Retrieve runbooks and diagnose"):
    result = api("POST", "/api/diagnose", json={"log": log})
    if result:
        st.session_state["diagnosis"] = result
if st.session_state.get("diagnosis"):
    st.json(st.session_state["diagnosis"])
st.subheader("Review a suggested patch")
projects = api("GET", "/api/projects") or []
projects = [p for p in projects if p["files"]]
if projects:
    project = st.selectbox("Project", projects, format_func=lambda p: p["name"])
    allowed = [
        p for p in project["files"] if p in ["app/main.py", "tests/test_main.py", "requirements.txt", "README.md"]
    ]
    path = st.selectbox("Approved file", allowed)
    if st.button("Suggest fix for this file"):
        st.session_state["proposal"] = api(
            "POST",
            "/api/fixes/suggest",
            json={"log": log, "project_id": project["id"], "file_path": path, "before": project["files"][path]},
        )
proposal = st.session_state.get("proposal")
if proposal:
    st.code(proposal["diff"], language="diff")
    st.write(proposal["explanation"])
    st.json(proposal["verification"])
    if st.button("Approve patch and stage in project"):
        response = api(
            "POST", f"/api/fixes/{proposal['diagnosis_id']}/apply", json={"content_hash": proposal["content_hash"]}
        )
        if response:
            st.json(response)
            st.info("Reload the project on the generator page, review and approve before publishing a review branch.")
