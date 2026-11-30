import streamlit as st
from client import setup, api, fingerprint, authorized, need_admin, professional_text

setup("AI failure diagnostics")
log = st.text_area(
    "Failure log (secrets are redacted before retrieval and LLM calls)",
    height=180,
    key="diagnostics.log",
    persist_state="session",
    max_chars=30000,
)
log_valid = len(log.strip()) >= 5
if not log_valid:
    st.caption("Enter at least 5 characters of actual failure evidence to enable diagnosis.")
if st.button("Retrieve runbooks and diagnose", disabled=not log_valid):
    result = api("POST", "/api/diagnose", json={"log": log})
    if result is not None:
        st.session_state["diagnostics.result"] = {"context": fingerprint(log), "value": result}
saved = st.session_state.get("diagnostics.result")
if saved:
    if saved["context"] != fingerprint(log):
        st.warning("The log changed. Run diagnosis again for the current evidence.")
    else:
        result = saved["value"]
        st.subheader("Diagnosis")
        st.text(professional_text(result["summary"]))
        for label, key in [
            ("Possible causes", "possible_causes"),
            ("Evidence from your log", "evidence"),
            ("Recommended checks", "recommended_checks"),
            ("Corrective actions", "corrective_actions"),
        ]:
            st.markdown("**" + label + "**")
            for text in result.get(key, []):
                st.text("• " + (text if key == "evidence" else professional_text(text)))
        st.warning("Uncertainty: " + professional_text(result.get("uncertainty", "No additional evidence provided")))
        similar = result.get("similar_incidents") or []
        st.markdown("**Similar past incidents from memory**")
        if not similar:
            st.caption("None yet - this failure is now remembered for next time.")
        for item in similar:
            st.text(f"• #{item['incident_id']} ({item['relevance']:.2f}) {item['summary'][:120]} - {item['outcome']}")
        for ref in result.get("references", []):
            with st.expander(ref["source"]):
                st.text(ref["excerpt"])
st.subheader("Review a suggested patch")
projects = api("GET", "/api/projects")
existing = [p for p in projects or [] if p["files"]]
context = None
if existing:
    by_id = {p["id"]: p for p in existing}
    pid = st.selectbox(
        "Project", list(by_id), format_func=lambda p: f"{p} · {by_id[p]['name']}", key="diagnostics.project"
    )
    project = by_id[pid]
    allowed = [
        p for p in project["files"] if p in ["app/main.py", "tests/test_main.py", "requirements.txt", "README.md"]
    ]
    if allowed:
        path = st.selectbox("Approved file", allowed, key=f"diagnostics.file.{pid}")
        before = project["files"][path]
        context = fingerprint([log, pid, path, before])
        with st.expander("Current file before proposing a change"):
            st.code(before, language="python" if path.endswith(".py") else "text")
        if st.button("Suggest fix for this file", disabled=not log_valid):
            request = {"log": log, "project_id": pid, "file_path": path, "before": before}
            diagnosed = st.session_state.get("diagnostics.result")
            if diagnosed and diagnosed["context"] == fingerprint(log) and diagnosed["value"].get("diagnosis_id"):
                # The diagnosis above is for this exact log: reuse it instead of diagnosing again.
                request["diagnosis_id"] = diagnosed["value"]["diagnosis_id"]
            proposal = api("POST", "/api/fixes/suggest", json=request)
            if proposal is not None:
                st.session_state["diagnostics.proposal"] = {"context": context, "value": proposal}
    else:
        st.info("This project has no approved patch targets.")
elif projects is not None:
    st.info("Generate a project before requesting a file patch.")
saved = st.session_state.get("diagnostics.proposal")
if saved:
    if saved["context"] != context:
        st.info("The log, project, file or source changed. Request a new proposal for the current selection.")
    else:
        proposal = saved["value"]
        has_change = proposal["after"] != proposal["before"] and bool(proposal["diff"])
        if has_change:
            st.code(proposal["diff"], language="diff")
        else:
            st.info("No file change was proposed. Review the diagnosis and verification checks instead.")
        st.text(proposal["explanation"])
        st.json(proposal["verification"])
        need_admin()
        if st.button("Approve patch and stage in project", disabled=not (authorized() and has_change)):
            response = api(
                "POST", f"/api/fixes/{proposal['diagnosis_id']}/apply", json={"content_hash": proposal["content_hash"]}
            )
            if response is not None:
                st.session_state.pop("diagnostics.proposal", None)
                st.session_state["diagnostics.staged"] = response
                st.rerun()
if st.session_state.get("diagnostics.staged"):
    st.success("Patch staged in the project; no deployed files were changed.")
    st.json(st.session_state["diagnostics.staged"])
    st.info(
        "Reload this project in AI Generator, analyze and approve its updated files before publishing a new review branch."
    )
