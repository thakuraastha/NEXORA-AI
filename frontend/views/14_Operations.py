import streamlit as st
from client import setup, api, authorized, need_admin
import insights
import status

duration = insights.duration

setup("Operations")
st.caption(
    "Live watchdog, incident and recovery state. Every figure is computed from recorded events and timestamps; "
    "nothing here is simulated. Monitoring runs on the same VM, so a complete VM outage cannot report itself."
)
if not authorized("operator"):
    need_admin()
    st.stop()
data = api("GET", "/api/operations/overview") or {}
# The self-test answers 503 with the failed result: read it as data so failing checks stay visible.
selftest = insights.fetch("operations.selftest", "/api/selftest", accept=(200, 503), ttl=0)
figures = data.get("reliability") or {}
days = figures.get("window_days", 7)
cols = st.columns(6)
cols[0].metric(f"MTTD ({days} days)", duration(figures.get("mttd_seconds")),
               help="Mean of NEXORA receipt minus the alert's own start time, Alertmanager alerts only.")
cols[1].metric(f"MTTR ({days} days)", duration(figures.get("mttr_seconds")),
               help="Mean of resolution minus start for resolved events (correlation-only signals excluded).")
cols[2].metric("Self-healing MTTR", duration(figures.get("healing_mttr_seconds")),
               help="Mean detection-to-verified-heal time of healed runs.")
rate = figures.get("recent_success_rate")
cols[3].metric(f"Healing success (last {figures.get('recent_runs', 0)} decided runs)", insights.percent(rate),
               delta=None if rate is None else f"{figures.get('recent_healed')} of {figures.get('recent_runs')} healed · "
                                               f"7 days: {figures.get('healed')} of {figures.get('healing_runs')}",
               delta_color="gray", delta_arrow="off",
               help="The newest decided self-healing runs (rolling). The 7-day figure counts every decided run in the "
                    "window, including earlier failures. Not counted as failures: " + (", ".join(
                        f"{n} {k.replace('_', ' ')}" for k, n in (figures.get("healing_not_decided") or {}).items()) or "none") + ".")
escalations = figures.get("escalations")
cols[4].metric("Escalations", "no data yet" if escalations is None else escalations,
               delta="automatic recovery exhausted" if escalations else None, delta_color="red", delta_arrow="off")
open_events = figures.get("open_events")
cols[5].metric("Open events", "no data yet" if open_events is None else open_events,
               delta=None if figures.get("events") is None else f"of {figures['events']} in {days} days",
               delta_color="orange" if open_events else "gray", delta_arrow="off")

st.subheader("Functional correctness")
result = selftest["value"]
if result and "passed" in result:
    checks = result.get("checks", [])
    (st.success if result["passed"] else st.error)(
        "Business-logic self-test " + ("passed" if result["passed"] else "FAILED")
        + f" · {sum(c.get('passed') is True for c in checks)} of {len(checks)} checks passed")
    st.dataframe([{"check": c["name"], "state": status.label("passed" if c["passed"] else "failed"), "ms": c["ms"]}
                  for c in checks], hide_index=True)
elif selftest["error"]:
    st.warning("Self-test result unavailable: " + selftest["error"])
else:
    st.caption("The self-test returned no result.")

st.subheader("Events")
if figures.get("events") is not None and open_events is not None:
    # The overview counts events first seen in the window and those of them not yet resolved.
    left, middle, right = st.columns(3)
    left.metric(f"Events ({days} days)", figures["events"])
    middle.metric("Open", open_events)
    right.metric("Resolved", figures["events"] - open_events)
else:
    st.caption(f"No event counts reported for the {days}-day window.")
kinds = insights.events_by_kind(data)
if kinds is not None:
    st.bar_chart(kinds, horizontal=True, stack=False, height=max(140, 40 * len(kinds)))
    st.caption("Open: every unresolved signal listed below. Recently resolved: the latest "
               f"{len(data.get('recently_resolved') or [])} resolved events returned by the overview.")
else:
    st.caption("No open or recently resolved events recorded.")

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
    late = [b for b in beats if insights.overdue(b)]
    failing = [b for b in beats if b["status"] != "ok"]
    st.caption(f"{len(beats)} supervised activities · {len(late)} overdue · {len(failing)} reporting failure")
    # An overdue heartbeat is degraded even if its last report was ok: silence is not success.
    st.dataframe([{"activity": b["name"],
                   "state": status.label(insights.heartbeat_state(b)),
                   "seconds since": b["age_seconds"], "deadline (s)": b["deadline_seconds"],
                   "overdue": insights.overdue(b),
                   "margin (s)": b["deadline_seconds"] - b["age_seconds"]} for b in beats],
                 hide_index=True)
else:
    st.caption("No heartbeats recorded yet.")

st.subheader("Recently resolved")
for event in data.get("recently_resolved", []):
    st.caption(f"{event['resolved_at'] or '-'} · {event['correlation_key']} · {event['kind']}")
