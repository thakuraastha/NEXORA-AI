"""Review, explain and approve one immutable project version before publication."""

import re
import runpy
from pathlib import Path
import streamlit as st
from client import setup, api, project_flow, authorized, need_admin
import status

setup("AST code review")
project = project_flow(1)
if not project:
    if st.session_state.get("admin_token", "").strip():  # signed-out visitors already got the sign-in hint
        st.info("Create an app first. Its files will appear here automatically.")
    st.stop()
pid = project["id"]
record = api("GET", f"/api/projects/{pid}/review")
if not record:
    st.stop()
p = record["project"]
version = p["content_hash"]
source_tab, assistant_tab, dead_tab, github_tab = st.tabs(
    ["Source & validation", "Developer assistant", "Dead-code review", "GitHub changes"]
)
with source_tab:
    st.caption("Original request")
    st.write(p["prompt"])
    path = st.selectbox("Project file", sorted(p["files"]), key=f"review.file.{pid}")
    st.code(p["files"][path], language="python" if path.endswith(".py") else "text", line_numbers=True, height=340)
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for file_path, content in p["files"].items():
            archive.writestr(p["name"] + "/" + file_path, content)
    st.download_button(
        "Download complete project ZIP",
        buffer.getvalue(),
        file_name=p["name"] + ".zip",
        mime="application/zip",
        on_click="ignore",
    )
    latest = {}
    for item in record["reviews"]:
        latest.setdefault(item["path"], item["report"])
    findings = [issue for report in latest.values() for issue in report["issues"]]
    summary = st.columns(3)
    summary[0].metric("Current Python files", len(latest))
    summary[1].metric("Blocking findings", sum(issue["severity"] == "error" for issue in findings))
    summary[2].metric("Advisory findings", sum(issue["severity"] == "warning" for issue in findings))
    st.caption(
        "Static reports match source "
        + version[:12]
        + ". A clean parser/security report does not prove requested behavior."
    )
    with st.expander("Static quality and security findings"):
        for file_path, report in latest.items():
            st.caption(file_path)
            if report["issues"]:
                st.dataframe(report["issues"], hide_index=True)
            else:
                st.write("No reported findings")
    persisted = record.get("findings") or {}
    gate = [item for item in persisted.get("findings", []) if item["severity"] == "error"]
    with st.expander(
        f"Generation findings for {version[:12]} · {len(gate)} blocking", expanded=bool(gate)
    ):
        st.caption(
            "Static, contract, routing, web, JavaScript, UI-wiring, AST and security findings recorded for this "
            "exact source. Error findings block approval until the source changes."
        )
        if persisted.get("findings"):
            st.dataframe(
                [{key: item.get(key) for key in ["severity", "stage", "file", "line", "message"]}
                 for item in persisted["findings"]],
                hide_index=True,
            )
        else:
            st.write("No recorded findings")
    if p.get("approval_blocked"):
        st.error("Approval is blocked: fix the error findings above (or regenerate) first.")
    st.subheader("Review → validate → publish")
    need_admin()
    accepted = st.checkbox(
        "I reviewed this exact source and checked it against my requested scope", key=f"review.accept.{pid}.{version}"
    )
    if p["approved"]:
        st.success("This exact source version is approved.")
        if status.approval_line(p.get("approval")):
            st.caption(status.approval_line(p["approval"]))
    # Separation of duties: only an operator can approve source for release.
    if st.button(
        "Approve reviewed source",
        disabled=not (authorized("operator") and accepted and not p["approved"] and not p.get("approval_blocked")),
    ):
        if api("POST", f"/api/projects/{pid}/approve", json={"content_hash": version}):
            st.rerun()
    st.caption(
        "Validation executes generated tests and starts the API in a restricted Kubernetes Job with deny-all networking and read-only source. It does not install model-suggested dependencies or deploy anything."
    )
    execute = st.checkbox(
        "Allow isolated tests and startup check for this approved source", key=f"review.execute.{pid}.{version}"
    )
    if st.button(
        "Validate runnable project", type="primary", disabled=not (authorized() and p["approved"] and execute)
    ):
        started = api("POST", f"/api/projects/{pid}/validate", json={"content_hash": version, "approved": True},
                      timeout=60)
        if started:
            if started.get("run_status") in {"queued", "running"}:
                st.session_state[f"review.validation.{pid}.{version}"] = started["validation_run_id"]
            st.rerun()
    pending = st.session_state.get(f"review.validation.{pid}.{version}")
    if pending:
        @st.fragment(run_every="3s")
        def validation_progress():
            run = api("GET", f"/api/validation-runs/{pending}")
            if not run or run["run_status"] not in {"queued", "running"}:
                st.session_state.pop(f"review.validation.{pid}.{version}", None)
                st.rerun()
            st.info(f"Runtime validation {run['run_status']} · {run['message']} (the backend keeps it across restarts)")

        validation_progress()
    runtime = next((check["result"] for check in record["checks"] if check["kind"] == "runtime"), None)
    if runtime:
        if runtime.get("executor") != "kubernetes":
            st.warning(
                "Historical validation did not run in Kubernetes. Run the current Kubernetes validation before publishing."
            )
        {"passed": st.success, "failed": st.error, "unavailable": st.warning}.get(runtime["status"], st.info)(
            "Runtime validation: " + runtime["status"] + " · " + runtime["detail"]
        )
        with st.expander("Runtime evidence and limitations"):
            st.json(runtime)
    else:
        st.info("This version has not passed runtime validation yet.")
    ready = runtime and runtime["status"] == "passed" and runtime.get("executor") == "kubernetes" and p["approved"]
    st.caption("You can keep the ZIP and stop here. GitHub publication and deployment are separate choices.")
    branch = st.text_input(
        "GitHub review branch", f"nexora-review-{pid}-{version[:8]}", key=f"review.branch.{pid}.{version}"
    )
    branch_valid = bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", branch)) and branch not in {"main", "master", "HEAD"}
    publish = st.checkbox(
        "Publish this validated version to a GitHub review branch and pull request",
        key=f"review.publish.{pid}.{version}",
    )
    if st.button(
        "Publish approved code to GitHub",
        disabled=not (authorized() and ready and publish and branch_valid and not p["pull_request"]),
    ):
        response = api(
            "POST", f"/api/projects/{pid}/publish", json={"content_hash": version, "branch": branch}, timeout=120
        )
        if response:
            st.rerun()
    if p["pull_request"]:
        st.link_button("Open source pull request", p["pull_request"])
    if ready:
        st.page_link("views/4_CI_CD.py", label="Choose whether to release →", query_params={"project_id": pid})
with assistant_tab:
    from assistant import render_assistant
    render_assistant(p)
with dead_tab:
    st.session_state["review.embedded.project"] = pid
    try:
        runpy.run_path(str(Path(__file__).with_name("10_Dead_Code.py")))
    finally:
        st.session_state.pop("review.embedded.project", None)

with github_tab:
    runpy.run_path(str(Path(__file__).with_name("11_GitHub_Workspace.py")), init_globals={"EMBEDDED_PROJECT": pid})
