import re
import streamlit as st
from client import setup, api, snapshot, snapshot_note, authorized, need_admin, IMAGE_PATTERN, project_flow

setup("Kubernetes deployments")
active = project_flow(2)
refresh = st.button("Refresh deployments and pods")
record = snapshot("kube.deployments", "/api/deployments", refresh)
snapshot_note(record)
if record["value"] == []:
    st.info("No deployments exist in the configured namespace.")
rows = record["value"] or []
if active:
    selected_name = f"project-{active['id']}-preview"
    platform_rows = [row for row in rows if row["name"] != selected_name]
    rows = [row for row in rows if row["name"] == selected_name]
    with st.expander("Kubernetes platform services — separate from the selected project"):
        st.dataframe(platform_rows, hide_index=True)
    if not rows:
        st.info(
            "No Kubernetes preview exists for this project. Validate and publish its source; other platform pods are not evidence that this app is running."
        )
for dep in rows:
    name = dep["name"]
    st.subheader(name)
    cols = st.columns(3)
    cols[0].metric("Desired replicas", dep["desired_replicas"])
    cols[1].metric("Ready replicas", dep["ready_replicas"])
    cols[2].metric("Rollout", dep["status"])
    st.caption(
        f"Namespace: {dep['namespace']} · Environment: {dep.get('environment') or 'n/a'} · Revision: {dep['revision']}"
    )
    st.code("\n".join(dep["images"]), language="text")
    with st.expander("Deployment details and conditions"):
        st.json(dep)
    if st.button("Read pod status", key=f"kube.pods.{name}"):
        st.session_state[f"kube.pods.result.{name}"] = api("GET", f"/api/deployments/{name}/pods")
    pods = st.session_state.get(f"kube.pods.result.{name}")
    if pods is not None:
        if pods:
            st.dataframe(
                [
                    {
                        "pod": p["name"],
                        "phase": p["phase"],
                        "restarts": sum(c.get("restartCount", 0) for c in p["containers"]),
                        "images": ", ".join(p["images"]),
                    }
                    for p in pods
                ],
                width="stretch",
                hide_index=True,
            )
            with st.expander("Container status details"):
                st.json(pods)
        else:
            st.info("No pods returned for this deployment.")
st.subheader("Authorized release")
st.caption("Only an exact SHA-tagged image with successful trusted main CI can be released.")
with st.expander("Staging release target"):
    if st.button("Load staging deployments"):
        st.session_state["kube.staging"] = api("GET", "/api/deployments", params={"environment": "staging"})
    if st.session_state.get("kube.staging") is not None:
        st.dataframe(st.session_state["kube.staging"], width="stretch", hide_index=True)
environment = st.radio("Release environment", ["staging", "production"], horizontal=True, key="kube.environment")
st.caption(
    "Release to staging first. Production accepts only an image whose exact digest passed staging's post-deploy checks."
)
image = st.text_input(
    "Exact tested image", placeholder="ghcr.io/owner/repository:40-character-commit-sha", key="kube.image"
)
valid_image = bool(re.fullmatch(IMAGE_PATTERN, image))
if image and not valid_image:
    st.warning("Enter a lowercase GHCR image reference with its full 40-character commit SHA.")
need_admin()
if st.button("Deploy and verify; recover on failure", disabled=not (authorized("operator") and valid_image and active)):
    response = api(
        "POST",
        "/api/deployments/nexora-app/release",
        json={"image": image, "project_id": active["id"], "environment": environment},
    )
    st.session_state["kube.release"] = response
    st.session_state["kube.release_error"] = st.session_state.get("api.last_error") if response is None else None
    snapshot("kube.deployments", "/api/deployments", True)
    snapshot("kube.history", "/api/deployment-history", True)
    for key in list(st.session_state):
        if key.startswith("kube.pods.result."):
            del st.session_state[key]
    st.rerun()
if st.session_state.get("kube.release_error"):
    st.error("Last release request failed: " + st.session_state["kube.release_error"])
if st.session_state.get("kube.release"):
    response = st.session_state["kube.release"]
    if response.get("status") == "healthy":
        st.success("Release verified healthy by Kubernetes readiness checks.")
    st.json(response)
refresh_history = st.button("Load deployment history")
history = snapshot("kube.history", "/api/deployment-history", refresh_history)
snapshot_note(history)
if history["value"]:
    records = history["value"]
    if active:
        selected = [item for item in records if item.get("project_id") == active["id"]]
        if selected:
            st.dataframe(selected, width="stretch", hide_index=True)
        else:
            st.info("No release events are recorded for this project.")
        with st.expander("Workspace deployment history — includes other projects and legacy releases"):
            st.dataframe(records, width="stretch", hide_index=True)
    else:
        st.dataframe(records, width="stretch", hide_index=True)
elif history["value"] == []:
    st.info("No deployment events recorded yet.")
