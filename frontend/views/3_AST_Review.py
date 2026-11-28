"""Review, explain and approve one immutable project version before publication."""

import re
import runpy
from pathlib import Path
import streamlit as st
from client import setup, api, project_flow, authorized, need_admin, fingerprint, cached_get

setup("AST code review")
project = project_flow(1)
if not project:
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
    st.subheader("Review → validate → publish")
    need_admin()
    accepted = st.checkbox(
        "I reviewed this exact source and checked it against my requested scope", key=f"review.accept.{pid}.{version}"
    )
    if p["approved"]:
        st.success("This exact source version is approved.")
    if st.button("Approve reviewed source", disabled=not (authorized() and accepted and not p["approved"])):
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
        if api("POST", f"/api/projects/{pid}/validate", json={"content_hash": version, "approved": True}, timeout=160):
            st.rerun()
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
    st.subheader("Understand this code")
    st.caption(
        "Read-only Ollama assistant. Answers retrieve source from this project version; they cannot approve, edit, publish or deploy."
    )
    catalog = cached_get("models", "/api/models") or {}
    models = [item["name"] for item in catalog.get("models", [])]
    model = st.selectbox("Assistant model", models, disabled=not models)
    selected_model = next((item for item in catalog.get("models", []) if item["name"] == model), {})
    if selected_model.get("reason"):
        st.caption(selected_model["profile"] + " · " + selected_model["reason"])
    history_key = f"review.chat.{pid}.{version}"
    for message in st.session_state.get(history_key, []):
        with st.chat_message(message["role"]):
            st.write(message["text"])
            if message.get("interpretation"):
                with st.expander("Model interpretation — verify against source"):
                    st.write(message["interpretation"])
            if message.get("references"):
                with st.expander("Retrieved source citations"):
                    for ref in message["references"]:
                        st.caption(ref["id"])
                        st.code(ref["excerpt"], language="python" if ref["path"].endswith(".py") else "text")
    question = st.chat_input("Ask how a route, function, or file works…", disabled=not models, key=f"review.ask.{pid}")
    if question:
        response = api(
            "POST",
            f"/api/projects/{pid}/chat",
            json={"question": question, "model": model, "content_hash": version},
            timeout=200,
        )
        if response:
            st.session_state.setdefault(history_key, []).extend(
                [
                    {"role": "user", "text": question},
                    {
                        "role": "assistant",
                        "text": "\n\n".join(response.get("source_facts", []))
                        or "No matching symbol could be verified. Select a function or route from this project and ask about it.",
                        "interpretation": response["answer"] + "\n\nModel uncertainty: " + response["uncertainty"],
                        "references": response["references"],
                    },
                ]
            )
            st.rerun()
    with st.expander("Analyze a separate Python snippet"):
        source = st.text_area(
            "Python source",
            'def greet():\n    return "Hello"',
            height=160,
            key="ast.source",
            persist_state="session",
            max_chars=200000,
        )
        if st.button("Analyze without execution", disabled=not source.strip()):
            report = api("POST", "/api/analyze", json={"source": source})
            if report:
                st.session_state["ast.review"] = {"source": fingerprint(source), "result": report}
        snippet = st.session_state.get("ast.review")
        if snippet:
            if snippet["source"] != fingerprint(source):
                st.warning("The source changed. Analyze again.")
            st.json(snippet["result"])
with dead_tab:
    st.session_state["review.embedded.project"] = pid
    try:
        runpy.run_path(str(Path(__file__).with_name("10_Dead_Code.py")))
    finally:
        st.session_state.pop("review.embedded.project", None)

with github_tab:
    runpy.run_path(str(Path(__file__).with_name("11_GitHub_Workspace.py")), init_globals={"EMBEDDED_PROJECT": pid})
