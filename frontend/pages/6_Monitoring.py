import streamlit as st
from client import setup, api

setup("Monitoring")
if st.button("Retrieve live Prometheus metrics"):
    result = api("GET", "/api/monitoring")
    if result:
        st.session_state["metrics"] = result
        st.session_state["monitoring_failed"] = False
    else:
        st.session_state["monitoring_failed"] = True
result = st.session_state.get("metrics")
if result:
    st.caption("Last successful retrieval: " + result["retrieved_at"])
    if st.session_state.get("monitoring_failed"):
        st.warning("Showing the last successful result; current retrieval failed.")
    st.link_button("Open real Grafana dashboard", result["grafana_url"])
    st.json(result["metrics"])
    st.caption(result["note"])
else:
    st.info("Retrieve metrics after installing the monitoring stack. No live data loaded.")
