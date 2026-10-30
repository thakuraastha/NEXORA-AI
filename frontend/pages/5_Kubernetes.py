import streamlit as st
from client import setup, api

setup("Kubernetes deployments")
if st.button("Refresh deployments and pods"):
    st.session_state["deployments"] = api("GET", "/api/deployments")
if "deployments" not in st.session_state:
    st.info("Refresh to retrieve live deployment state from the configured namespace.")
elif st.session_state["deployments"] == []:
    st.info("No deployments exist in the configured namespace.")
for dep in st.session_state.get("deployments") or []:
    st.subheader(dep["name"])
    st.json(dep)
    if st.button("Read pod status", key=dep["name"]):
        pods = api("GET", f"/api/deployments/{dep['name']}/pods")
        if pods is not None:
            st.json(pods)
st.subheader("Authorized release")
image = st.text_input("Exact tested image", placeholder="ghcr.io/owner/repository:40-character-commit-sha")
if st.button("Deploy and verify; recover on failure"):
    result = api("POST", "/api/deployments/nexora-app/release", json={"image": image})
    if result:
        st.json(result)
if st.button("Load deployment history"):
    history = api("GET", "/api/deployment-history")
    if history is not None:
        st.json(history)
