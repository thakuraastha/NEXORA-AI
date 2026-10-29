import streamlit as st
from client import setup, api

setup("Recovery and rollback history")
result = api("GET", "/api/rollback-history")
if result:
    st.dataframe(result, use_container_width=True)
elif result == []:
    st.info("No rollback attempts recorded.")
name = st.text_input("Deployment name", "nexora-app")
reason = st.text_input("Reason")
confirm = st.checkbox("I authorize restoration of the recorded previous healthy template")
if st.button("Request manual rollback", disabled=not confirm):
    response = api("POST", f"/api/deployments/{name}/rollback", json={"reason": reason})
    if response:
        st.json(response)
