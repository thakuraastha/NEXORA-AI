import streamlit as st
from client import setup, api, fingerprint, steps

setup("AST code review")
steps(1)
source = st.text_area(
    "Python source",
    'def greet():\n    return "Hello"',
    height=250,
    key="ast.source",
    persist_state="session",
    max_chars=200000,
)
if st.button("Analyze without execution", type="primary", disabled=not source.strip()):
    report = api("POST", "/api/analyze", json={"source": source})
    if report is not None:
        st.session_state["ast.review"] = {"source": fingerprint(source), "result": report}
result = st.session_state.get("ast.review")
if result:
    if result["source"] != fingerprint(source):
        st.warning("The source changed. These findings describe the previous input; analyze again.")
    report = result["result"]
    cols = st.columns(4)
    for col, (label, value) in zip(cols, report["counts"].items()):
        col.metric(label.title(), value)
    if report["valid"]:
        st.success("No blocking syntax or security findings in this analysis.")
    else:
        st.error("Review required: blocking syntax or security findings were detected.")
    severities = st.multiselect("Severity", ["error", "warning"], default=["error", "warning"], key="ast.severities")
    issues = [i for i in report["issues"] if i["severity"] in severities]
    if issues:
        st.dataframe(issues, width="stretch", hide_index=True)
    else:
        st.info("No findings match the selected severities.")
    with st.expander("Analyzer execution status"):
        st.json(report["tools"])
else:
    st.info("Enter Python source and analyze it. Submitted code is parsed, never executed.")
