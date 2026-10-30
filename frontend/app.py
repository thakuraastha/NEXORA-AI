import streamlit as st
from client import setup, api

setup("Development command center")
st.markdown("Generate → Analyze → Test → Build → Deploy → Monitor → Diagnose → Recover")
health = api("GET", "/health")
if health is not None:
    if health.get("service") == "NEXORA AI":
        st.success("NEXORA AI backend connected")
    else:
        st.error(
            "A different service responded at the configured backend URL. Start the NEXORA local runtime or correct BACKEND_URL."
        )
st.info("Choose a page in the sidebar to begin.")
