import streamlit as st
from client import setup, api

setup("AST code review")
source = st.text_area("Python source", 'def greet():\n    return "Hello"', height=250)
if st.button("Analyze without execution"):
    st.session_state["review"] = api("POST", "/api/analyze", json={"source": source})
result = st.session_state.get("review")
if result:
    st.json(result["counts"])
    severities = st.multiselect("Severity", ["error", "warning"], default=["error", "warning"])
    st.dataframe([i for i in result["issues"] if i["severity"] in severities], use_container_width=True)
    st.json(result["tools"])
