import json

import streamlit as st
from client import setup, api, authorized, need_admin
import insights
import status

setup("Self-healing")
st.caption(
    "Prometheus detects failing workloads in the chaos lab; NEXORA collects pod status, events and logs, diagnoses "
    "them with RAG and incident memory, proposes one bounded remediation, and runs it as a clone in the isolated "
    "validation namespace. Nothing is redeployed until an operator approves the exact validated plan."
)
if not authorized("operator"):
    need_admin()
    st.stop()
with st.expander("Start a run manually"):
    deployment = st.text_input("Deployment in nexora-chaos", value="chaos-shop", key="healing.deployment")
    if st.button("Detect and diagnose now"):
        created = api("POST", "/api/healing/runs", json={"namespace": "nexora-chaos", "deployment": deployment})
        if created:
            st.success(f"Run #{created['id']} started")
runs = api("GET", "/api/healing/runs") or []
if not runs:
    st.info("No self-healing runs yet. Inject a fault with scripts/chaos_lab.py or start a run manually.")
else:
    summary = insights.healing_summary(runs)
    cols = st.columns(4)
    cols[0].metric("Runs", summary["runs"], help="The latest runs returned by /api/healing/runs (at most 100).")
    cols[1].metric("Healed", insights.share(summary["healed"], summary["runs"]),
                   help="Runs whose redeployment was verified healed (status healed).")
    cols[2].metric("Median detection to verified heal", insights.duration(summary["median_heal_seconds"]),
                   delta=f"from {summary['heal_samples']} healed run(s)" if summary["heal_samples"] else None,
                   delta_color="gray", delta_arrow="off",
                   help="Median of resolved_at minus detected_at over healed runs.")
    cols[3].metric("Awaiting approval", sum(run["status"] == "awaiting_approval" for run in runs))
    left, right = st.columns(2)
    with left:
        st.markdown("**Outcome by state**")
        insights.counts_chart(summary["by_state"], "state")
    with right:
        st.markdown("**Proposed remediation**")
        insights.counts_chart(summary["by_remediation"], "remediation")
    st.caption("States use the shared status vocabulary: failed, blocked and unknown runs are counted, not hidden.")
for run in runs:
    with st.expander(f"#{run['id']} · {run['namespace']}/{run['deployment']} · {status.label(run['status'])} · {run['alert']}",
                     expanded=run["status"] == "awaiting_approval", icon=status.icon(run["status"])):
        status.show(run["status"])
        st.text(run["message"])
        cols = st.columns(4)
        for col, (label, key) in zip(cols, [("Detected", "detected_at"), ("Diagnosed", "diagnosed_at"),
                                            ("Validated", "validated_at"), ("Resolved", "resolved_at")]):
            col.caption(label)
            col.text((run[key] or "-")[:19].replace("T", " "))
        detail = api("GET", f"/api/healing/runs/{run['id']}") or {}
        diagnosis = (detail.get("evidence") or {}).get("diagnosis") or {}
        if diagnosis:
            st.markdown("**Diagnosis**")
            st.text(diagnosis.get("summary", ""))
            for item in diagnosis.get("similar_incidents", []):
                st.caption(f"Recalled incident #{item['incident_id']}: {item['summary'][:100]} - {item['outcome']}")
        if run["plan"]:
            st.markdown(f"**Proposed remediation: {run['plan'].get('kind')}**")
            st.text(run["plan"].get("summary", ""))
            st.code(json.dumps(run["plan"].get("changes", []), indent=2), language="json")
        if run["validation"]:
            (st.success if run["validation"].get("passed") else st.error)(
                "Isolated validation: " + run["validation"].get("reason", ""))
        if status.approval_line(run.get("approval")):
            st.caption(status.approval_line(run["approval"]))
        if run["status"] == "awaiting_approval":
            left, right = st.columns(2)
            if left.button("Approve and redeploy", key=f"approve.{run['id']}", type="primary"):
                result = api("POST", f"/api/healing/runs/{run['id']}/approve", json={"content_hash": run["content_hash"]})
                if result:
                    st.success(f"Run #{run['id']}: {result['status']} - {result['message']}")
            if right.button("Reject", key=f"reject.{run['id']}"):
                api("POST", f"/api/healing/runs/{run['id']}/reject", json={"reason": "Rejected in Studio"})
                st.rerun()
