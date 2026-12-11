import streamlit as st
from client import setup, cached_get, authorized, activate_project, signed_out_hint
import insights
import status

setup("Dashboard")
st.markdown(
    '<div class="nx-hero"><span class="nx-eyebrow">Platform overview</span>'
    '<p class="nx-hero-line">Build, release and <span class="nx-accent">heal</span> from one workspace.</p>'
    '<p class="nx-hero-copy">Health, delivery and recovery for every workload, read live from the NEXORA backend.</p></div>',
    unsafe_allow_html=True,
)
if st.button("Refresh dashboard", icon=":material/refresh:"):
    from client import invalidate
    invalidate("dash.projects", "dash.runs", "dash.verified_ci", "dash.cloud_builds", "dash.deployments", "models", "dash.operations", "dash.health",
               "dash.selftest", "dash.gitops", "dash.alerts")
projects = cached_get("dash.projects", "/api/projects")
runs = cached_get("dash.runs", "/api/pipelines")
deployments = cached_get("dash.deployments", "/api/deployments")
health = cached_get("dash.health", "/health")
models = cached_get("models", "/api/models")
if health is not None and health.get("service") != "NEXORA AI":
    st.error("A different service responded at the configured backend URL. Verify BACKEND_URL.")


def tile(col, label, value, state=None, note=None, help=None):
    """One health tile: the delta line carries the canonical state colour (failed stays red)."""
    colour = {"successful": "green", "recovered": "violet", "failed": "red", "blocked": "orange",
              "degraded": "orange", "running": "blue"}.get(status.resolve(state) if state else None, "gray")
    col.metric(label, value, delta=note, delta_color=colour, delta_arrow="off", help=help)


st.subheader("Platform health")
health_cols = st.columns(6)
# Functional self-test: 503 carries the failed result, so a failure is shown with its checks, not hidden.
selftest = insights.fetch("dash.selftest", "/api/selftest", accept=(200, 503))
result = selftest["value"] or {}
if "passed" in result:
    checks = result.get("checks", [])
    tile(health_cols[0], "Functional self-test", "Passed" if result["passed"] else "Failed",
         "passed" if result["passed"] else "failed",
         f"{sum(c.get('passed') is True for c in checks)} of {len(checks)} checks passed",
         help="GET /api/selftest: NEXORA's business-logic checks on known inputs.")
else:
    tile(health_cols[0], "Functional self-test", "Unavailable", "unavailable", selftest["error"])
# GitOps: Argo CD's own comparison of the cluster with Git (needs a workspace token).
if authorized():
    gitops = insights.fetch("dash.gitops", "/api/gitops/status")
    if gitops["value"] is not None:
        app = gitops["value"]
        drifted = len(app.get("drifted_resources") or [])
        state = "synced" if app.get("sync_status") == "Synced" and app.get("health") == "Healthy" else "degraded"
        tile(health_cols[1], "GitOps sync / health", f"{app.get('sync_status')} · {app.get('health')}", state,
             f"{drifted} drifted resource(s)", help="GET /api/gitops/status (Argo CD application).")
    else:
        tile(health_cols[1], "GitOps sync / health", "Unavailable", "unavailable", gitops["error"])
else:
    tile(health_cols[1], "GitOps sync / health", "Sign in required", None, "Workspace token needed")
if deployments is not None:
    healthy = sum(d.get("status") == "healthy" for d in deployments)
    tile(health_cols[2], "Healthy workloads", f"{healthy}/{len(deployments)}",
         None if not deployments else "healthy" if healthy == len(deployments) else "degraded",
         "No workloads returned" if not deployments else f"{len(deployments) - healthy} not healthy",
         help="GET /api/deployments: Deployment readiness in the platform namespace.")
else:
    tile(health_cols[2], "Healthy workloads", "Unavailable", "unavailable")
# Self-healing figures come from the operations overview (operator access), 7-day window.
ops = cached_get("dash.operations", "/api/operations/overview") if authorized("operator") else None
figures = (ops or {}).get("reliability") or {}
if ops is None:
    for col, label in [(health_cols[3], "Self-healing success"), (health_cols[4], "Mean time to heal")]:
        tile(col, label, "Operator access" if not authorized("operator") else "Unavailable", None,
             "Required for reliability figures" if not authorized("operator") else None)
else:
    rate, total = figures.get("recent_success_rate"), figures.get("recent_runs")
    note = ("Not reported" if total is None else "No decided runs yet" if not total
            else f"{figures.get('recent_healed')} of {total} healed · 7 days: {figures.get('healed')} of "
                 f"{figures.get('healing_runs')}")
    tile(health_cols[3], f"Self-healing success (last {total or 0} runs)", insights.percent(rate),
         None if rate is None else "healed" if rate == 1 else "degraded", note,
         help="Healed share of the newest decided self-healing runs (rolling); the 7-day figure counts every "
              "decided run in the window. Superseded, cleared, baseline and in-progress runs are not counted as failures.")
    tile(health_cols[4], f"Mean time to heal ({figures.get('window_days', 7)} days)",
         insights.duration(figures.get("healing_mttr_seconds")), None,
         "Detection to verified heal", help="Mean of recorded detection-to-heal times; nothing is estimated.")
alerts = insights.fetch("dash.alerts", "/api/monitoring/alerts")
if alerts["value"] is not None:
    counts = insights.alert_counts(alerts["value"])
    firing = counts["by_state"].get("firing", 0)
    tile(health_cols[5], "Firing alerts", str(firing), "firing" if firing else "ok" if not counts["total"] else "pending",
         f"{counts['by_state'].get('pending', 0)} pending", help="GET /api/monitoring/alerts (Prometheus rule state).")
else:
    tile(health_cols[5], "Firing alerts", "Unavailable", "unavailable", alerts["error"])
failed_checks = [c.get("name") for c in result.get("checks", []) if c.get("passed") is not True]
if failed_checks:
    st.caption("Failing self-test checks: " + ", ".join(map(str, failed_checks)))

cols = st.columns(4)
cols[0].metric("Projects", len(projects) if projects is not None else "Unavailable")
# Latest CI is the newest CI that actually tested main (Cloud Build or an executed GitHub Actions run).
verified = insights.fetch("dash.verified_ci", "/api/pipelines/verified")["value"]
if verified and verified.get("conclusion"):
    cols[1].metric("Latest CI on main", status.label(verified["conclusion"]).split(" (")[0],
                   delta=f"{verified['source']} · {verified['commit_sha'][:7]}", delta_arrow="off",
                   delta_color={"successful": "green", "failed": "red"}.get(status.resolve(verified["conclusion"]), "gray"),
                   help="Newest decisive CI result on main: " + (verified.get("message") or ""))
else:
    cols[1].metric("Latest CI on main", "Not executed" if verified else "Unavailable")
cols[2].metric("Backend", "Connected" if health and health.get("service") == "NEXORA AI" else "Unavailable")
cols[3].metric("Ollama", "Connected" if models and models.get("connected") else "Paused" if models and models.get("paused") else "Unavailable")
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
    builds = insights.fetch("dash.cloud_builds", "/api/pipelines/cloud-builds")["value"] or []
    activity = [{"workflow": b["workflow"], "branch": b["branch"], "commit_sha": b["commit_sha"][:12],
                 "result": status.label(b["conclusion"]), "url": b.get("url")} for b in builds]
    activity += [{**{k: r.get(k) for k in ('workflow', 'branch')}, "commit_sha": (r.get('commit_sha') or '')[:12],
                  "result": status.label(r.get('conclusion') or r.get('status')), "url": r.get('url')} for r in runs or []]
    if activity:
        st.subheader("Recent CI activity")
        st.dataframe([{k: v for k, v in a.items() if k != "url"} for a in activity[:5]], hide_index=True)
        if activity[0].get("url"):
            st.link_button("Open latest CI evidence", activity[0]["url"])
with right:
    st.subheader("Platform workloads")
    if deployments:
        st.dataframe([{k: d.get(k) for k in ('name', 'namespace', 'status', 'ready_replicas', 'desired_replicas')} for d in deployments], hide_index=True)
    elif deployments == []:
        st.info("No workloads returned.")
    st.page_link("views/6_Monitoring.py", label="Inspect utilization and latency")
    st.subheader("Incidents and security")
    if authorized("operator"):
        st.metric("Open incident groups", len(ops.get("incidents", [])) if ops is not None else "Unavailable")
    else:
        st.caption("Operator access is required to retrieve active incidents.")
    st.page_link("views/20_Security.py", label="Inspect security findings and CI gates")
    st.page_link("views/14_Operations.py", label="Inspect watchdog and heartbeats")
st.subheader("Application lifecycle")
stages = [("Plan / generate", "2_AI_Generator"), ("Review / validate", "3_AST_Review"),
          ("Secure / build / test", "16_Pipelines"), ("Release / deploy", "4_CI_CD"), ("Monitor", "6_Monitoring")]
for number, (col, (label, path)) in enumerate(zip(st.columns(5), stages), start=1):
    col.markdown(f'<span class="nx-step-num">{number:02}</span><span class="nx-step-label">Stage {number}</span>',
                 unsafe_allow_html=True)
    col.page_link(f"views/{path}.py", label=label)
