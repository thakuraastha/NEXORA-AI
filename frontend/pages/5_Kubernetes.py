import streamlit as st
from client import setup, api

setup("Kubernetes deployments")
if st.button("Refresh deployments and pods"):
    st.session_state["deployments"] = api("GET", "/api/deployments")
for dep in st.session_state.get("deployments") or []:
    st.subheader(dep["name"])
    st.json(dep)
    if st.button("Read pod status", key=dep["name"]):
        st.json(api("GET", f"/api/deployments/{dep['name']}/pods"))
st.subheader("Authorized release")
image = st.text_input("Exact tested image", placeholder="ghcr.io/owner/repository:40-character-commit-sha")
if st.button("Deploy and verify; recover on failure"):
    result = api("POST", "/api/deployments/nexora-app/release", json={"image": image})
    if result:
        st.json(result)
if st.button("Load deployment history"):
    st.json(api("GET", "/api/deployment-history"))
