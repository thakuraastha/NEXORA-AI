import streamlit as st
from client import setup, api

setup("Development command center")
st.markdown("Generate → Analyze → Test → Build → Deploy → Monitor → Diagnose → Recover")
if api("GET", "/health"):
    st.success("FastAPI backend connected")
st.info("Choose a page in the sidebar to begin.")
