import streamlit as st
from client import setup, api, authorized, need_admin
import insights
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
    st.info("No remembered incidents yet. Diagnose a failure on the Troubleshoot page to start the memory."
            if not query.strip() else "No similar past incident found for this log.")
else:
    summary = insights.incident_summary(rows)
    st.caption(("Similar incidents" if query.strip() else "Latest incidents") + f": figures cover the {len(rows)} listed below.")
    cols = st.columns(4)
    cols[0].metric("Incidents", summary["incidents"])
    cols[1].metric("Ended", insights.share(summary["ended"], summary["incidents"]),
                   help="Incidents whose failure is over: a validated fix was deployed, self-healing verified the "
                        "recovery, or every recorded signal resolved.")
    cols[2].metric("Verified fixes", insights.share(summary["repaired"], summary["repairable"])
                   if summary["repairable"] else "none to repair",
                   help="Of the incidents NEXORA repairs itself (self-healing and diagnosed failures): the fix passed "
                        f"isolated validation and was deployed. All incidents with a verified fix: {summary['verified']}; "
                        "CI failures, watchdog checks and configuration drift are recorded, not repaired by NEXORA.")
    cols[3].metric("Recurrences", sum(row["occurrences"] - 1 for row in rows),
                   help="Repeat occurrences of an identical failure signature.")
    left, middle, right = st.columns(3)
    with left:
        st.markdown("**By category**")
        insights.counts_chart(summary["by_category"], "category")
    with middle:
        st.markdown("**By severity**")
        insights.counts_chart(summary["by_severity"], "severity")
    with right:
        st.markdown("**By outcome**")
        insights.counts_chart(summary["by_outcome"], "outcome")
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
