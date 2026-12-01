import streamlit as st
from client import setup, api, authorized, need_admin
import status


def duration(seconds):
    if seconds is None:
        return "no data yet"
    return f"{seconds // 60} min {seconds % 60} s" if seconds >= 60 else f"{seconds} s"


setup("Operations")
st.caption(
    "Live watchdog, incident and recovery state. Every figure is computed from recorded events and timestamps; "
    "nothing here is simulated. Monitoring runs on the same VM, so a complete VM outage cannot report itself."
)
if not authorized("operator"):
    need_admin()
    st.stop()
data = api("GET", "/api/operations/overview") or {}
selftest = api("GET", "/api/selftest") or {}
figures = data.get("reliability", {})
cols = st.columns(5)
cols[0].metric("MTTD (7 days)", duration(figures.get("mttd_seconds")))
cols[1].metric("MTTR (7 days)", duration(figures.get("mttr_seconds")))
cols[2].metric("Self-healing MTTR", duration(figures.get("healing_mttr_seconds")))
rate = figures.get("healing_success_rate")
cols[3].metric("Healing success", "no data yet" if rate is None else f"{rate:.0%}")
cols[4].metric("Escalations", figures.get("escalations", 0))

st.subheader("Functional correctness")
if selftest:
    (st.success if selftest.get("passed") else st.error)(
        "Business-logic self-test " + ("passed" if selftest.get("passed") else "FAILED"))
    st.dataframe([{"check": c["name"], "passed": c["passed"], "ms": c["ms"]} for c in selftest.get("checks", [])],
                 hide_index=True)

st.subheader("Open incidents (correlated)")
incidents = data.get("incidents", [])
if not incidents:
    st.success("No open incidents.")
for group in incidents:
    label = f"{group['correlation_key']} · {group['severity']} · {len(group['signals'])} signal(s)"
    with st.expander(label, expanded=group["severity"] == "critical"):
        if group.get("incident_id"):
            st.caption(f"Incident #{group['incident_id']}" + (f" · self-healing run #{group['healing_run_id']}"
                                                               if group.get("healing_run_id") else ""))
        for signal in group["signals"]:
            status.show(signal["status"])
            st.text(f"[{signal['source']}] {signal['kind']} (x{signal['occurrences']}, "
                    f"{signal['attempts']} recovery attempt(s)): {signal['summary']}")
            for attempt in signal.get("recovery_log", []):
                st.caption(f"  L{attempt['level']} attempt {attempt['attempt']}: {attempt['outcome']} - {attempt['result']}")
        evidence = group.get("evidence") or {}
        if evidence.get("events") or evidence.get("logs"):
            st.caption(f"Collected evidence ({evidence['from']})")
            for event in evidence.get("events", []):
                st.text(f"event {event.get('type')} {event.get('reason')} {event.get('object')}: {event.get('message')}")
            for log in evidence.get("logs", []):
                st.code(log["excerpt"], language="text")

unattached = data.get("unattached_signals", [])
if unattached:
    st.caption("Signals with no open incident to join (Kubernetes Warning events, Argo CD status):")
    for group in unattached:
        for signal in group["signals"]:
            st.caption(f"{group['correlation_key']} · {signal['kind']} (x{signal['occurrences']}): {signal['summary']}")

st.subheader("Heartbeats")
beats = data.get("heartbeats", [])
if beats:
    # An overdue heartbeat is degraded even if its last report was ok: silence is not success.
    st.dataframe([{"activity": b["name"],
                   "state": status.label("overdue" if b["status"] == "ok" and b["age_seconds"] > b["deadline_seconds"]
                                         else b["status"]),
                   "seconds since": b["age_seconds"], "deadline (s)": b["deadline_seconds"],
                   "overdue": b["age_seconds"] > b["deadline_seconds"]} for b in beats],
                 hide_index=True)
else:
    st.caption("No heartbeats recorded yet.")

st.subheader("Recently resolved")
for event in data.get("recently_resolved", []):
    st.caption(f"{event['resolved_at'] or '-'} · {event['correlation_key']} · {event['kind']}")
