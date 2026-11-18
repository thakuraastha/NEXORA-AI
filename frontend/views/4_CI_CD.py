import streamlit as st
from client import setup, api, snapshot, snapshot_note, authorized, need_admin, steps

setup("CI/CD pipelines")
steps(2)
st.subheader("Approve your next release")
st.caption("CD prepares a tested image on GitHub. Deployment starts only after you approve the exact image here.")
refresh_delivery = st.button("Refresh delivery requests")
delivery_record = snapshot("ci.deliveries", "/api/deliveries", refresh_delivery)
snapshot_note(delivery_record)
deliveries = delivery_record["value"] or []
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
            st.write(("✓ " if check["passed"] else "⚠ ") + check["check"] + " · " + check["detail"])
    approve = st.checkbox(
        "I approve deploying this exact tested image to local Minikube",
        key=f"ci.delivery.approve.{selected}.{item['commit_sha']}",
    )
    need_admin()
    if st.button("Approve and deploy locally", type="primary", disabled=not (approve and authorized("operator"))):
        response = api(
            "POST", f"/api/deliveries/{selected}/approve", json={"commit_sha": item["commit_sha"], "approved": True}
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
        with st.expander(f"Release {delivery['delivery_id']} · {delivery.get('stage', delivery['local_status'])}"):
            st.write("CI passed → awaiting approval → deploying → " + delivery.get("stage", delivery["local_status"]))
            st.code(delivery["image"], language="text")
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
