import streamlit as st
from client import setup, api, snapshot, snapshot_note, authorized, need_admin, project_flow
import status

STAGE_LABELS = {"review": "Review", "ci": "CI", "release": "Release", "monitoring": "Monitoring"}

setup("CI/CD pipelines")
active = project_flow(2)
lineage = None
st.caption(
    "A Kubernetes preview, a successful CI run, CD preparation and an approved production release are distinct evidence stages."
)
if active:
    st.caption("Release decisions below are scoped to the active project's merged source.")
    refresh_lineage = st.button("Load / refresh project release evidence")
    if refresh_lineage:
        st.session_state[f"release.lineage.{active['id']}.{active['content_hash']}"] = api(
            "GET", f"/api/projects/{active['id']}/journey"
        )
    lineage = st.session_state.get(f"release.lineage.{active['id']}.{active['content_hash']}")
    if lineage:
        for stage in ["review", "ci", "release", "monitoring"]:
            st.write(STAGE_LABELS[stage] + " · " + lineage[stage])
        if status.approval_line(lineage.get("approval")):
            st.caption(status.approval_line(lineage["approval"]))
        for error in lineage["errors"]:
            st.warning(error)
        if lineage.get("next_action"):
            st.info(lineage["next_action"])
        if lineage.get("preview"):
            st.write("Exact-source Kubernetes preview:", lineage["preview"])
        for label, url in lineage.get("links", {}).items():
            if url:
                st.link_button(label, url)
        for key, label in [
            ("pull_request", "Project source PR"),
            ("ci_url", "Exact project CI run"),
            ("cd_url", "Exact project CD run"),
        ]:
            if lineage.get(key):
                st.link_button(label, lineage[key])
    else:
        st.info(
            "Load project release evidence after publishing and merging its reviewed pull request. Other projects' images cannot be selected here."
        )
st.subheader("Approve your next release")
st.caption("CD prepares a tested image on GitHub. Deployment starts only after you approve the exact image here.")
refresh_delivery = st.button("Refresh delivery requests")
delivery_record = snapshot("ci.deliveries", "/api/deliveries", refresh_delivery)
snapshot_note(delivery_record)
deliveries = delivery_record["value"] or []
if active:
    deliveries = [item for item in deliveries if lineage and item["commit_sha"] == lineage.get("commit_sha")]
pending = [item for item in deliveries if item["state"] == "pending" and not item.get("local_status")]
if pending:
    choices = {item["delivery_id"]: item for item in pending}
    selected = st.selectbox(
        "Tested delivery request",
        list(choices),
        format_func=lambda value: f"{value} · {choices[value]['commit_sha'][:12]}",
        key="ci.delivery",
    )
    item = choices[selected]
    st.code(item["image"], language="text")
    st.link_button("Inspect successful CI", item["ci_url"])
    if st.button("Check release readiness", disabled=not authorized("operator")):
        st.session_state["ci.preflight"] = api(
            "POST", "/api/deployments/nexora-app/preflight", json={"image": item["image"]}
        )
    checks = st.session_state.get("ci.preflight")
    if checks and checks.get("image") == item["image"]:
        for check in checks["checks"]:
            st.write(("Passed: " if check["passed"] else "Failed: ") + check["check"] + " · " + check["detail"])
    approve = st.checkbox(
        "I approve deploying this exact tested image to the local Kubernetes cluster",
        key=f"ci.delivery.approve.{selected}.{item['commit_sha']}",
    )
    need_admin()
    if st.button("Approve and deploy locally", type="primary", disabled=not (approve and authorized("operator"))):
        response = api(
            "POST",
            f"/api/deliveries/{selected}/approve",
            json={
                "commit_sha": item["commit_sha"],
                "approved": True,
                **({"project_id": active["id"]} if active else {}),
            },
        )
        st.session_state["ci.delivery.result"] = response
        st.session_state["ci.delivery.error"] = st.session_state.get("api.last_error") if response is None else None
        snapshot("ci.deliveries", "/api/deliveries", True)
        st.session_state.pop("snapshot:kube.deployments", None)
        st.session_state.pop("snapshot:kube.history", None)
        st.rerun()
else:
    st.info(
        "No unattempted delivery requests awaiting local approval. Successful main CI prepares a request automatically."
    )
if st.session_state.get("ci.delivery.error"):
    st.error("Last delivery request failed: " + st.session_state["ci.delivery.error"])
if st.session_state.get("ci.delivery.result"):
    result = st.session_state["ci.delivery.result"]
    if result.get("status") == "healthy":
        st.success("Approved image deployed; Kubernetes rollout verified healthy.")
    if result.get("warning"):
        st.warning(result["warning"])
    st.json(result)
if deliveries:
    with st.expander("Delivery request history — preparation is separate from rollout"):
        st.dataframe(deliveries, width="stretch", hide_index=True)
for delivery in deliveries:
    if delivery.get("local_status"):
        stage = delivery.get("stage", delivery["local_status"])
        with st.expander(f"Release {delivery['delivery_id']} · {status.label(stage)}", icon=status.icon(stage)):
            status.show(stage)
            st.write("CI passed → awaiting approval → deploying → " + delivery.get("stage", delivery["local_status"]))
            st.code(delivery["image"], language="text")
            if status.approval_line(delivery.get("approval")):
                st.caption(status.approval_line(delivery["approval"]))
            if delivery.get("result"):
                st.json(delivery["result"])
            st.caption(f"Started: {delivery.get('started_at')} · Completed: {delivery.get('completed_at')}")
            if st.button(
                "Reconcile actual cluster result", key=f"reconcile.{delivery['delivery_id']}", disabled=not authorized()
            ):
                response = api("POST", f"/api/deliveries/{delivery['delivery_id']}/reconcile")
                if response:
                    st.success("Exact image verified healthy and GitHub status synchronized.")
                    st.json(response)
st.divider()
refresh = st.button("Refresh workflow runs")
if refresh and authorized():
    # Reading runs is side-effect free; recording them in history is an explicit, authorized write.
    synced = api("POST", "/api/pipelines/sync")
    if synced is not None:
        st.caption(f"Run history recorded · {synced['created']} new · {synced['updated']} updated")
record = snapshot("ci.runs", "/api/pipelines", refresh)
snapshot_note(record)
runs = record["value"]
if active:
    runs = [run for run in (runs or []) if lineage and run["commit_sha"] == lineage.get("commit_sha")]
if runs == []:
    st.info(
        "No CI runs match the loaded project commit. Load project release evidence or publish this draft; repository-wide workflow links remain available above."
    )
if any(run["workflow"] == "NEXORA CD" and run.get("conclusion") == "failure" for run in runs or []):
    st.info(
        "The history includes failed or blocked CD runs. Inspect their actual job results for the cause; running application health is shown separately in Kubernetes."
    )
for run in runs or []:
    run_id = run["run_id"]
    state = run["conclusion"] or run["status"]
    with st.expander(f"{run['workflow']} · {run_id} · {status.label(state)}", icon=status.icon(state)):
        status.show(state)
        st.json(run)
        st.link_button("Open GitHub Actions", run["url"])
        if st.button("Read actual job results", key=f"ci.jobs.{run_id}"):
            st.session_state[f"ci.details.{run_id}"] = api("GET", f"/api/pipelines/{run_id}")
        details = st.session_state.get(f"ci.details.{run_id}")
        if details is not None:
            st.json(details)
need_admin()
if st.button("Dispatch CI on the default branch", disabled=not authorized()):
    # Target the active project's verified repository binding, not a previously selected one.
    response = api("POST", "/api/pipelines/trigger", json={"project_id": active["id"]} if active else {})
    if response is not None:
        st.session_state["ci.dispatch"] = response
if st.session_state.get("ci.dispatch"):
    st.info("CI dispatch requested. Refresh runs to see the real execution; acceptance is not a success result.")
    st.json(st.session_state["ci.dispatch"])
