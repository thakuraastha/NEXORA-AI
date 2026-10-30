import re
import streamlit as st
from client import setup, api, snapshot, snapshot_note, authorized, need_admin

setup("Recovery and rollback history")
refresh = st.button("Refresh rollback history")
record = snapshot("rollback.history", "/api/rollback-history", refresh)
snapshot_note(record)
if record["value"]:
    st.dataframe(record["value"], width="stretch", hide_index=True)
elif record["value"] == []:
    st.info("No rollback attempts recorded.")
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
    "Request manual rollback", disabled=not (confirm and authorized() and name_valid and len(reason.strip()) >= 5)
):
    response = api("POST", f"/api/deployments/{name}/rollback", json={"reason": reason})
    st.session_state["rollback.result"] = response
    snapshot("rollback.history", "/api/rollback-history", True)
    st.rerun()
response = st.session_state.get("rollback.result")
if response is not None:
    if response.get("status") == "recovered":
        st.success("Previous release restored and recovery verified.")
    st.json(response)
