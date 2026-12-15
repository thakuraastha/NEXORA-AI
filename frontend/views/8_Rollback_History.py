import re
import streamlit as st
from client import setup, api, snapshot, snapshot_note, authorized, need_admin
import status

setup("Recovery and rollback history")
refresh = st.button("Refresh rollback history")
record = snapshot("rollback.history", "/api/rollback-history", refresh)
snapshot_note(record)
if record["value"]:
    st.dataframe([{"state": status.label(row.get("status")), **{k: v for k, v in row.items() if k != "failure"},
                   "failure_message": (row.get("failure") or {}).get("message")} for row in record["value"]],
                 width="stretch", hide_index=True)
elif record["value"] == []:
    st.info("No rollback attempts recorded.")

st.subheader("Platform release history")
st.caption("Every NEXORA platform deploy that started: tested commit, image digest, start and finish, result "
           "(success, rolled back or failed) and the revision an automatic rollback restored. A rollback restores "
           "the last release that passed post-deploy verification, or the previous one when none is marked.")
if authorized():
    releases = snapshot("platform.releases", "/api/platform-releases", refresh)
    snapshot_note(releases)
    if releases["value"]:
        st.dataframe([{"state": status.label(row.get("result")), **row} for row in releases["value"]],
                     width="stretch", hide_index=True)
    elif releases["value"] == []:
        st.info("No platform deploy has been recorded yet. Each Cloud Build deploy records its outcome when it ends.")
else:
    st.caption("Sign in to read the platform release history.")

name = st.text_input("Deployment name", "nexora-app", key="rollback.name", max_chars=63)
reason = st.text_input("Reason", key="rollback.reason", max_chars=1000)
name_valid = bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name))
if name and not name_valid:
    st.warning("Enter a valid lowercase Kubernetes deployment name.")
if len(reason.strip()) < 5:
    st.caption("Enter a reason of at least 5 characters.")
confirm = st.checkbox(
    "I authorize restoration of the recorded previous healthy template", key="rollback.confirm." + name
)
need_admin()
if st.button(
    "Request manual rollback",
    disabled=not (confirm and authorized("operator") and name_valid and len(reason.strip()) >= 5),
):
    response = api("POST", f"/api/deployments/{name}/rollback", json={"reason": reason})
    st.session_state["rollback.result"] = response
    st.session_state["rollback.target"] = name
    st.session_state["rollback.error"] = st.session_state.get("api.last_error") if response is None else None
    snapshot("rollback.history", "/api/rollback-history", True)
    st.rerun()
if st.session_state.get("rollback.error"):
    st.error(
        f"Last rollback request for {st.session_state['rollback.target']} failed: {st.session_state['rollback.error']}"
    )
response = st.session_state.get("rollback.result")
if response is not None:
    st.caption("Last rollback request: " + st.session_state.get("rollback.target", name))
    if response.get("status") == "recovered":
        st.success("Previous release restored and recovery verified.")
    st.json(response)

with st.expander("Interrupted operation recovery"):
    st.caption(
        "Inspect the current lock and expected healthy image before clearing a lock left by this installation. Active local operations are protected."
    )
    details = None
    if authorized("operator") and name_valid:
        import insights

        details = insights.fetch(f"recovery.lock.{name}", f"/api/deployments/{name}/operation-lock")["value"]
    if details and not details.get("uid"):
        st.success(details.get("message", "No operation lock exists") + ": nothing is interrupted.")
    elif details:
        st.json(details)
    expected_image = st.text_input("Expected currently healthy image")
    confirm_lock = st.checkbox("I have checked that the previous operation was interrupted")
    if st.button(
        "Recover matching interrupted lock",
        disabled=not (authorized("operator") and confirm_lock and details and details.get("uid") and expected_image),
    ):
        response = api(
            "POST",
            f"/api/deployments/{name}/recover-lock",
            params={"expected_uid": details["uid"], "expected_image": expected_image},
        )
        if response:
            st.success("Matching interrupted lock cleared; no deployment was repeated.")
