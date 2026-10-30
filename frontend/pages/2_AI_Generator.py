import streamlit as st
from client import setup, api, valid_name, authorized, need_admin
import re

setup("AI application generator")
with st.form("generate"):
    name = st.text_input("Project name", "task-manager", key="generate.name", max_chars=62, persist_state="session")
    template = st.selectbox(
        "Template",
        ["fastapi-tasks", "fastapi-notes", "fastapi-hello"],
        key="generate.template",
        persist_state="session",
    )
    prompt = st.text_area(
        "Describe your application",
        "Create a FastAPI task management application with add, list, update and delete endpoints.",
        key="generate.prompt",
        max_chars=12000,
        persist_state="session",
    )
    submitted = st.form_submit_button("Generate for review")
if submitted:
    if not valid_name(name):
        st.error("Use 2–62 lowercase letters, digits or hyphens, starting with a letter.")
    elif len(prompt.strip()) < 10:
        st.error("Describe the application using at least 10 characters.")
    else:
        result = api("POST", "/api/generate", json={"project_name": name, "prompt": prompt, "template": template})
        if result is not None:
            st.session_state["generated"] = {**result, "approved_hash": ""}
            st.session_state.pop("generate.published", None)
projects = api("GET", "/api/projects")
existing = [p for p in (projects or []) if p["files"]]
if existing:
    by_id = {p["id"]: p for p in existing}
    pid = st.selectbox(
        "Reload an existing project for review",
        list(by_id),
        format_func=lambda p: f"{p} · {by_id[p]['name']}",
        key="generate.project",
    )
    if st.button("Load project files"):
        p = by_id[pid]
        st.session_state["generated"] = {
            "project_id": p["id"],
            "files": p["files"],
            "content_hash": p["content_hash"],
            "approved_hash": p["approved_hash"],
            "generation_mode": "saved project",
            "validation": None,
        }
        st.session_state.pop("generate.published", None)
elif projects is not None:
    st.info("No generated projects saved yet.")
result = st.session_state.get("generated")
if result:
    st.info(
        "Mode: "
        + result["generation_mode"]
        + " · Source preview. Generation and static review do not execute the application."
    )
    st.caption(f"Project {result['project_id']} · content {result['content_hash'][:12]}")
    for path, source in result["files"].items():
        with st.expander(path):
            st.code(source, language="python" if path.endswith(".py") else "text")
    if st.button("Analyze displayed Python files"):
        reports = {}
        for path, source in result["files"].items():
            if path.endswith(".py"):
                report = api(
                    "POST",
                    "/api/analyze",
                    json={"source": source, "file_path": path, "project_id": result["project_id"]},
                )
                if report is not None:
                    reports[path] = report
        expected = sum(path.endswith(".py") for path in result["files"])
        result["validation"] = reports if len(reports) == expected else None
        st.session_state["generated"] = result
    if result.get("validation") is None:
        st.info("Analyze the displayed Python files to obtain a current review before approving this saved project.")
    else:
        findings = [issue for report in result["validation"].values() for issue in report["issues"]]
        summary = st.columns(3)
        summary[0].metric("Python files reviewed", len(result["validation"]))
        summary[1].metric("Blocking findings", sum(i["severity"] == "error" for i in findings))
        summary[2].metric("Warnings", sum(i["severity"] == "warning" for i in findings))
        with st.expander("Static analysis results"):
            st.json(result["validation"])
    # Re-read approval/source metadata so changes in another page never leave a stale publish control.
    current = api("GET", f"/api/projects/{result['project_id']}")
    current_matches = current is not None and current["content_hash"] == result["content_hash"]
    approved = current_matches and current["approved_hash"] == result["content_hash"]
    if current is not None and not current_matches:
        st.warning("The saved project changed. Reload its files and review them again.")
    reviewed = bool(result.get("validation")) and all(
        report["valid"]
        and all(report.get("tools", {}).get(tool, {}).get("status") == "completed" for tool in ["ruff", "bandit"])
        for report in result["validation"].values()
    )
    need_admin()
    if approved:
        st.success("These exact files are approved.")
    if st.button(
        "Approve these exact files", disabled=not (authorized() and current_matches and reviewed and not approved)
    ):
        response = api(
            "POST", f"/api/projects/{result['project_id']}/approve", json={"content_hash": result["content_hash"]}
        )
        if response is not None:
            st.rerun()
    branch = st.text_input(
        "Review branch",
        f"nexora-review-{result['project_id']}-{result['content_hash'][:8]}",
        key=f"generate.branch.{result['project_id']}",
    )
    branch_valid = bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", branch)) and branch not in {"main", "master", "HEAD"}
    if not branch_valid:
        st.warning(
            "Use a new review branch with 1–60 letters, digits, underscores or hyphens; main, master and HEAD are reserved."
        )
    published_state = st.session_state.get("generate.published")
    already_published = bool(
        published_state
        and published_state["hash"] == result["content_hash"]
        and published_state.get("branch") == branch
    )
    st.caption("Use a new branch name for each publication. Existing branches are never overwritten.")
    if (
        st.button(
            "Push approved code and open pull request",
            disabled=not (authorized() and approved and branch_valid and not already_published),
        )
        and not already_published
    ):
        published = api(
            "POST",
            f"/api/projects/{result['project_id']}/publish",
            json={"content_hash": result["content_hash"], "branch": branch},
        )
        if published is not None:
            st.session_state["generate.published"] = {
                "hash": result["content_hash"],
                "branch": branch,
                "result": published,
            }
    published = st.session_state.get("generate.published")
    if published and published["hash"] == result["content_hash"]:
        st.success("Review branch and pull request created.")
        st.link_button("Open pull request", published["result"]["pull_request_url"])
