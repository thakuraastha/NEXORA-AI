import html
import streamlit as st
from client import setup, api, snapshot, snapshot_note, valid_name, authorized, need_admin, activate_project

setup("Overview")
projects = api("GET", "/api/projects")
if projects is not None:
    metrics = st.columns(3)
    metrics[0].metric("Projects", len(projects))
    metrics[1].metric("With generated files", sum(bool(p["files"]) for p in projects))
    metrics[2].metric("Approved for publishing", sum(bool(p.get("approved_hash")) for p in projects))
    st.markdown(
        '<div class="section-label"><h3>Your projects</h3><span>EVERY IDEA HAS A HOME</span></div>',
        unsafe_allow_html=True,
    )
    if projects:
        for offset in range(0, len(projects), 2):
            for col, project in zip(st.columns(2), projects[offset : offset + 2]):
                status = (
                    "Approved"
                    if project.get("approved_hash")
                    else "Ready for review"
                    if project["files"]
                    else "New project"
                )
                name = html.escape(project["name"])
                description = html.escape((project.get("description") or "Ready for your next idea.")[:150])
                col.markdown(
                    f'<div class="project-card"><span class="project-icon">⌘</span><h3>{name}</h3><p>{description}</p><span class="tag">{status}</span></div>',
                    unsafe_allow_html=True,
                )
                if project["files"] and col.button("Review files →", key=f"overview.open.{project['id']}"):
                    st.session_state["generated"] = {
                        "project_id": project["id"],
                        "files": project["files"],
                        "content_hash": project["content_hash"],
                        "approved_hash": project["approved_hash"],
                        "generation_mode": "saved project",
                        "validation": None,
                    }
                    st.session_state["generate.project"] = project["id"]
                    activate_project(project["id"])
                    st.switch_page("views/3_AST_Review.py")
        with st.expander("Project records"):
            st.dataframe(
                [{k: p[k] for k in ["id", "name", "description", "template", "created_at"]} for p in projects],
                width="stretch",
                hide_index=True,
            )
    else:
        st.info("No projects yet. Create a project or use the AI Generator.")
with st.expander("Start a blank project", expanded=False):
    with st.form("overview.create"):
        name = st.text_input("Project name", "my-api", key="overview.name", max_chars=62)
        description = st.text_input("Description", key="overview.description", max_chars=5000)
        submitted = st.form_submit_button("Create project", type="primary")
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
    with st.expander("Project settings"):
        st.caption("Edit a project or manage its saved source.")
        by_id = {p["id"]: p for p in projects}
        selected_id = st.selectbox(
            "Project to edit",
            list(by_id),
            format_func=lambda pid: f"{pid} · {by_id[pid]['name']}",
            key="overview.project",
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
            "Delete this project; scan snapshots and operational history remain",
            key=f"overview.delete.{selected_id}",
        )
        if st.button("Delete project", disabled=not (confirmed and authorized())):
            if api("DELETE", f"/api/projects/{selected_id}") is not None:
                st.session_state["overview.notice"] = "Project deleted; operational history retained."
                st.rerun()
