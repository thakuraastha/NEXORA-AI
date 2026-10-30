import streamlit as st
from client import setup, api, snapshot, snapshot_note, valid_name, authorized, need_admin

setup("Overview")
projects = api("GET", "/api/projects")
if projects is not None:
    st.metric("Projects", len(projects))
    if projects:
        st.dataframe(
            [{k: p[k] for k in ["id", "name", "description", "template", "created_at"]} for p in projects],
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("No projects yet. Create a project or use the AI Generator.")
with st.form("overview.create"):
    name = st.text_input("Project name", "my-api", key="overview.name", max_chars=62)
    description = st.text_input("Description", key="overview.description", max_chars=5000)
    submitted = st.form_submit_button("Create project")
if submitted:
    if not valid_name(name):
        st.error("Use 2–62 lowercase letters, digits or hyphens, starting with a letter.")
    elif api("POST", "/api/projects", json={"project_name": name, "description": description}) is not None:
        st.session_state["overview.notice"] = "Project created."
        st.rerun()
if st.session_state.get("overview.notice"):
    st.success(st.session_state.pop("overview.notice"))

st.subheader("Operational health")
refresh = st.button("Refresh pipeline and cluster health")
runs = snapshot("overview.runs", "/api/pipelines", refresh)
deployments = snapshot("overview.deployments", "/api/deployments", refresh)
history = snapshot("overview.recovery", "/api/rollback-history", refresh)
for record in [runs, deployments, history]:
    snapshot_note(record)
if runs["value"]:
    latest = runs["value"][0]
    st.write(f"Latest workflow: {latest['workflow']} · {latest['conclusion'] or latest['status']}")
    st.link_button("Open latest workflow", latest["url"])
elif runs["value"] == []:
    st.info("No workflow runs returned.")
if deployments["value"] is not None:
    st.metric("Healthy deployments", sum(d["status"] == "healthy" for d in deployments["value"]))
if history["value"]:
    st.dataframe(history["value"][:10], width="stretch", hide_index=True)
elif history["value"] == []:
    st.info("No recovery events recorded.")

if projects:
    st.subheader("Manage a project")
    by_id = {p["id"]: p for p in projects}
    selected_id = st.selectbox(
        "Project to edit", list(by_id), format_func=lambda pid: f"{pid} · {by_id[pid]['name']}", key="overview.project"
    )
    selected = by_id[selected_id]
    description = st.text_input(
        "Updated description", selected["description"], key=f"overview.edit.{selected_id}", max_chars=5000
    )
    need_admin()
    if st.button("Save project details", disabled=not authorized()):
        if api("PATCH", f"/api/projects/{selected_id}", json={"description": description}) is not None:
            st.session_state["overview.notice"] = "Project details saved."
            st.rerun()
    confirmed = st.checkbox(
        "Delete this project and its source; retain unlinked operational history", key=f"overview.delete.{selected_id}"
    )
    if st.button("Delete project", disabled=not (confirmed and authorized())):
        if api("DELETE", f"/api/projects/{selected_id}") is not None:
            st.session_state["overview.notice"] = "Project deleted; operational history retained."
            st.rerun()
