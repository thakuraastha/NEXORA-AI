import streamlit as st
from client import setup, cached_get, authorized, activate_project, signed_out_hint

setup("Dashboard")
if st.button("Refresh dashboard", icon=":material/refresh:"):
    from client import invalidate
    invalidate("dash.projects", "dash.runs", "dash.deployments", "models", "dash.operations", "dash.health")
projects = cached_get("dash.projects", "/api/projects")
runs = cached_get("dash.runs", "/api/pipelines")
deployments = cached_get("dash.deployments", "/api/deployments")
health = cached_get("dash.health", "/health")
models = cached_get("models", "/api/models")
if health is not None and health.get("service") != "NEXORA AI":
    st.error("A different service responded at the configured backend URL. Verify BACKEND_URL.")
cols = st.columns(5)
cols[0].metric("Projects", len(projects) if projects is not None else "Unavailable")
cols[1].metric("Latest CI", (runs[0].get("conclusion") or runs[0].get("status")) if runs else "Not executed" if runs == [] else "Unavailable")
cols[2].metric("Healthy workloads", f"{sum(d.get('status') == 'healthy' for d in deployments)}/{len(deployments)}" if deployments is not None else "Unavailable")
cols[3].metric("Backend", "Connected" if health and health.get("service") == "NEXORA AI" else "Unavailable")
cols[4].metric("Ollama", "Connected" if models and models.get("connected") else "Paused" if models and models.get("paused") else "Unavailable")
st.caption("Current backend evidence, cached for up to 30 seconds. CI success, delivery approval and deployment are separate states.")
left, right = st.columns([3, 2])
with left:
    st.subheader("Project activity")
    if projects:
        by_id = {p['id']: p for p in projects}
        current = st.session_state.get("active.project")
        pid = st.selectbox("Active project", list(by_id), index=list(by_id).index(current) if current in by_id else 0,
                           format_func=lambda p: by_id[p]['name'])
        activate_project(pid)
        p = by_id[pid]
        st.dataframe([{"Project": p['name'], "Source files": len(p.get('files') or {}),
                       "Source approval": "Approved" if p.get('approved_hash') == p.get('content_hash') and p.get('approved_hash') else "Awaiting approval"}], hide_index=True, width="stretch")
        st.page_link("views/3_AST_Review.py", label="Review selected project", query_params={"project_id": pid})
    elif projects == []:
        if not signed_out_hint():
            st.info("No projects yet. Start in Create app.")
    st.page_link("views/2_AI_Generator.py", label="Create app", icon=":material/add:")
    if runs:
        st.subheader("Recent CI activity")
        st.dataframe([{k: r.get(k) for k in ('workflow', 'branch', 'status', 'conclusion', 'commit_sha')} for r in runs[:5]], hide_index=True)
        st.link_button("Open latest workflow evidence", runs[0]['url'])
with right:
    st.subheader("Platform workloads")
    if deployments:
        st.dataframe([{k: d.get(k) for k in ('name', 'namespace', 'status', 'ready_replicas', 'desired_replicas')} for d in deployments], hide_index=True)
    elif deployments == []:
        st.info("No workloads returned.")
    st.page_link("views/6_Monitoring.py", label="Inspect utilization and latency")
    st.subheader("Incidents and security")
    if authorized("operator"):
        ops = cached_get("dash.operations", "/api/operations/overview")
        st.metric("Open incident groups", len(ops.get("incidents", [])) if ops is not None else "Unavailable")
    else:
        st.caption("Operator access is required to retrieve active incidents.")
    st.page_link("views/20_Security.py", label="Inspect security findings and CI gates")
    st.page_link("views/14_Operations.py", label="Inspect watchdog and heartbeats")
st.subheader("Application lifecycle")
for col, (label, path) in zip(st.columns(5), [("Plan / generate", "2_AI_Generator"), ("Review / validate", "3_AST_Review"),
    ("Secure / build / test", "16_Pipelines"), ("Release / deploy", "4_CI_CD"), ("Monitor", "6_Monitoring")]):
    col.page_link(f"views/{path}.py", label=label)
