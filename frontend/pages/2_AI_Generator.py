import streamlit as st
from client import setup, api

setup("AI application generator")
with st.form("generate"):
    name = st.text_input("Project name", "task-manager")
    template = st.selectbox("Template", ["fastapi-tasks", "fastapi-notes", "fastapi-hello"])
    prompt = st.text_area(
        "Describe your application",
        "Create a FastAPI task management application with add, list, update and delete endpoints.",
    )
    if st.form_submit_button("Generate for review"):
        result = api("POST", "/api/generate", json={"project_name": name, "prompt": prompt, "template": template})
        if result:
            st.session_state["generated"] = result
projects = api("GET", "/api/projects") or []
existing = [p for p in projects if p["files"]]
if existing:
    selected = st.selectbox(
        "Reload an existing project for review", existing, format_func=lambda p: f"{p['id']} · {p['name']}"
    )
    if st.button("Load project files"):
        st.session_state["generated"] = {
            "project_id": selected["id"],
            "files": selected["files"],
            "content_hash": selected["content_hash"],
            "generation_mode": "saved project",
            "validation": {},
        }
result = st.session_state.get("generated")
if result:
    st.info("Mode: " + result["generation_mode"] + " · Review required; generated code has not been executed.")
    for path, source in result["files"].items():
        with st.expander(path):
            st.code(source, language="python" if path.endswith(".py") else "text")
    st.json(result["validation"])
    if st.button("Approve these exact files"):
        approved = api(
            "POST", f"/api/projects/{result['project_id']}/approve", json={"content_hash": result["content_hash"]}
        )
        if approved:
            st.success("Reviewed content approved")
    branch = st.text_input("Review branch", "nexora-review")
    if st.button("Push approved code and open pull request"):
        published = api(
            "POST",
            f"/api/projects/{result['project_id']}/publish",
            json={"content_hash": result["content_hash"], "branch": branch},
        )
        if published:
            st.json(published)
