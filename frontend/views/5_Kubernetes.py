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
    import insights

    if refresh:
        from client import invalidate

        invalidate(f"kube.pods.{name}")
    fetched = insights.fetch(f"kube.pods.{name}", f"/api/deployments/{name}/pods")
    pods = fetched["value"]
    if pods is None:
        st.caption("Pod status unavailable: " + (fetched["error"] or "no response"))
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


def running_releases():
    """What the release controller targets run now, in both environments (read on page load)."""
    import insights

    rows = []
    for env in ("staging", "production"):
        found = insights.fetch(f"kube.release_target.{env}", f"/api/deployments?environment={env}")["value"] or []
        for dep in found:
            if dep.get("name") != "nexora-app":
                continue
            ready = dep.get("ready_replicas") or 0
            rows.append({"environment": env, "namespace": dep.get("namespace"),
                         "health": "Healthy" if ready and ready == dep.get("desired_replicas") else "Not ready",
                         "ready": f"{ready}/{dep.get('desired_replicas')}", "revision": dep.get("revision"),
                         "image": ", ".join(dep.get("images") or []),
                         "conditions": ", ".join(f"{c.get('type')}={c.get('status')}" for c in dep.get("conditions") or [])})
    return rows


current = running_releases()
st.markdown("**Running releases**")
if current:
    st.dataframe(current, width="stretch", hide_index=True)
else:
    st.caption("No release target is running in staging or production.")
environment = st.radio("Release environment", ["staging", "production"], horizontal=True, key="kube.environment")
st.caption(
    "Release to staging first. Production accepts only an image whose exact digest passed staging's post-deploy checks."
)
image = st.text_input(
    "Exact tested image", placeholder="ghcr.io/owner/repository:40-character-commit-sha", key="kube.image"
)
valid_image = bool(re.fullmatch(IMAGE_PATTERN, image))
if image and not valid_image:
    if "@sha256:" in image:
        st.info("That is an image digest, such as the running image above. A release takes the image tagged with the "
                "40-character commit SHA that trusted CI built, for example ghcr.io/owner/repository:<commit>.")
    else:
        st.warning("Enter a lowercase GHCR image reference with its full 40-character commit SHA.")
st.caption("Release verification checks the image's successful GitHub Actions CI run on main. While GitHub Actions "
           "cannot run on this account (until 1 January), new application images cannot be released; the running "
           "releases above are unchanged.")
need_admin()
if st.button("Deploy and verify; recover on failure", disabled=not (authorized("operator") and valid_image and active)):
    import uuid

    # One key per intended release: a retry after a timeout returns the recorded result instead of redeploying.
    release_key = f"kube.release.key.{active['id']}.{environment}.{image}"
    key = st.session_state.setdefault(release_key, "release-" + uuid.uuid4().hex)
    response = api(
        "POST",
        "/api/deployments/nexora-app/release",
        json={"image": image, "project_id": active["id"], "environment": environment},
        idempotency_key=key,
    )
    if response is not None or st.session_state.get("api.last_status"):
        st.session_state.pop(release_key, None)  # answered (success or a recorded refusal): next click is new
    st.session_state["kube.release"] = response
    st.session_state["kube.release_error"] = st.session_state.get("api.last_error") if response is None else None
    snapshot("kube.deployments", "/api/deployments", True)
    snapshot("kube.history", "/api/deployment-history", True)
    from client import invalidate

    invalidate(*[f"kube.pods.{dep['name']}" for dep in rows])
    st.rerun()
if st.session_state.get("kube.release_error"):
    st.error("Last release request failed: " + st.session_state["kube.release_error"])
if st.session_state.get("kube.release"):
    response = st.session_state["kube.release"]
    if response.get("status") == "healthy":
        st.success("Release verified healthy by Kubernetes readiness checks.")
    st.json(response)
refresh_history = st.button("Refresh deployment history")
history = snapshot("kube.history", "/api/deployment-history", refresh_history)
snapshot_note(history)
if history["value"]:
    # The nested failure record stays in the API; the table shows its class and message as plain columns.
    records = [{**{k: v for k, v in item.items() if k != "failure"},
                "failure_message": (item.get("failure") or {}).get("message")} for item in history["value"]]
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
    st.caption("No release has gone through NEXORA's release controller yet; the running releases above were "
               "placed directly. Each controlled release, verification and recovery is recorded here.")
