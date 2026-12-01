import streamlit as st
from client import setup, api, authorized, need_admin
import status

setup("Incident memory")
st.caption(
    "Every diagnosed failure is remembered with its root cause, the fix that was proposed, and whether that fix "
    "passed isolated validation and was deployed or rolled back. Similar past incidents are recalled automatically "
    "when a new failure is diagnosed, so NEXORA reuses what worked."
)
if not authorized():
    need_admin()
    st.stop()
query = st.text_area("Find incidents similar to this failure log (leave empty for the latest)", height=120,
                     max_chars=30000, key="incidents.query")
rows = api("GET", "/api/incidents", params={"q": query} if query.strip() else {"limit": 50}) or []
if not rows:
    st.info("No remembered incidents yet. Diagnose a failure on the Troubleshoot page to start the memory.")
for row in rows:
    title = f"#{row['incident_id']} · {row['summary'][:90]}"
    if "relevance" in row:
        title += f" · similarity {row['relevance']:.2f}"
    with st.expander(title, icon=status.icon(row["outcome"])):
        status.show(row["outcome"])
        cols = st.columns(2)
        cols[0].metric("Occurrences", row["occurrences"])
        cols[1].metric("Source", row["source"])
        st.markdown("**Root cause**")
        st.text(row["root_cause"] or "Not recorded")
        if row["fix"]:
            st.markdown(f"**Fix** ({row['fix_file']})")
            st.text(row["fix"])
        if row["resolution"]:
            st.markdown("**Resolution**")
            st.text(row["resolution"])
        st.caption("Outcome: " + row["outcome"] + (" · last seen " + row["seen_at"] if row["seen_at"] else ""))
