import streamlit as st
from client import setup, api, valid_name, authorized, need_admin, snapshot, steps
import re

setup("AI application generator")
steps(0)
config, assist = st.columns([1.3, 1], gap="large")
with assist:
    st.subheader("Your AI engine")
    st.caption("Local Ollama · your prompts stay on this machine")
    refresh_models = st.button("Refresh models", icon=":material/refresh:")
    catalog = snapshot("models", "/api/models", refresh_models)["value"]
    available = [item["name"] for item in (catalog or {}).get("models", [])]
    default = (catalog or {}).get("default_model")
    if st.session_state.get("generate.model") not in available:
        st.session_state.pop("generate.model", None)
    model = st.selectbox(
        "Generation model",
        available,
        index=available.index(default) if default in available else 0,
        key="generate.model",
        disabled=not available,
        persist_state="session",
        placeholder="No installed models",
    )
    if catalog and catalog.get("connected") and available:
        import html

        st.markdown(
            '<div class="model-status"><span class="dot"></span> Connected to Ollama · '
            + html.escape(model or "")
            + "</div>",
            unsafe_allow_html=True,
        )
        selected = next((item for item in catalog["models"] if item["name"] == model), {})
        if selected.get("size_bytes"):
            st.caption(f"{selected.get('family', 'Local model')} · {selected['size_bytes'] / 1024**3:.1f} GB on disk")
    else:
        st.info("Start Ollama and install a model, then refresh. Your saved projects remain available below.")
    st.markdown(
        """<div class="preview-panel"><span class="eyebrow">WHAT YOU'LL GET</span><h3>Your idea, with a strong foundation.</h3><p>A working Python API, tests, and deployment files. Preview the code and its quality checks before you approve anything.</p><code>app/ &nbsp; tests/ &nbsp; Dockerfile &nbsp; README</code></div>""",
        unsafe_allow_html=True,
    )
    with st.expander("About model choices"):
        st.write(
            "Choose from the models already installed in your Ollama server. Different models vary in speed, memory needs, and code quality. The choice applies to this generation only."
        )
        st.caption("Hosted providers are not enabled in this workspace.")
with config:
    st.subheader("What would you like to build?")
    st.caption("Start with an idea")
    ideas = st.columns(3)
    for col, label, selected_template, example in [
        (
            ideas[0],
            "Team tasks",
            "fastapi-tasks",
            "Create a task manager for a small team, with endpoints to add tasks, update their status, list them, and delete completed tasks.",
        ),
        (
            ideas[1],
            "Study notes",
            "fastapi-notes",
            "Create a study notes API where I can save a note with a title and content, list notes, update them, and delete them.",
        ),
        (
            ideas[2],
            "Simple API",
            "fastapi-hello",
            "Create a welcoming FastAPI application with a greeting endpoint, a health check, and metrics.",
        ),
    ]:
        if col.button(label, width="stretch"):
            st.session_state["generate.prompt"] = example
            st.session_state["generate.template"] = selected_template
    with st.form("generate"):
        name = st.text_input("Project name", "task-manager", key="generate.name", max_chars=62, persist_state="session")
        template = st.selectbox(
            "Template",
            ["fastapi-tasks", "fastapi-notes", "fastapi-hello"],
            format_func=lambda value: {
                "fastapi-tasks": "Task manager · organize and track",
                "fastapi-notes": "Notes app · capture and search",
                "fastapi-hello": "Simple API · start with the basics",
            }[value],
            key="generate.template",
            persist_state="session",
        )
        prompt = st.text_area(
            "Describe your application",
            "Create a FastAPI task management application with add, list, update and delete endpoints.",
            key="generate.prompt",
            max_chars=12000,
            height=170,
            persist_state="session",
            placeholder="A task manager for my team, with priorities and due dates…",
        )
        st.caption("Be specific about what people should be able to do. You can review every file before release.")
        submitted = st.form_submit_button(
            "Generate for review", type="primary", width="stretch", icon=":material/auto_awesome:"
        )
if submitted:
    if not valid_name(name):
        st.error("Use 2–62 lowercase letters, digits or hyphens, starting with a letter.")
    elif len(prompt.strip()) < 10:
        st.error("Describe the application using at least 10 characters.")
    elif not model:
        st.error("Choose an installed Ollama model before generating.")
    else:
        result = api(
            "POST",
            "/api/generation-jobs",
            json={"project_name": name, "prompt": prompt, "template": template, "model": model},
        )
        if result:
            st.query_params["generation_job"] = result["job_id"]
            st.rerun()
job_id = st.query_params.get("generation_job")
if job_id:
    st.caption("This generation is saved on the backend. You can refresh this page or keep its URL to return.")

    @st.fragment(run_every="3s")
    def job_progress():
        job = api("GET", f"/api/generation-jobs/{job_id}")
        if not job:
            return
        st.info(job["status"].title() + " · " + job["message"])
        if job.get("trace_id"):
            st.caption("Request trace: " + job["trace_id"])
            st.link_button("Investigate this request", "/Workspace_Operations?trace_id=" + job["trace_id"])
        if job["status"] in {"queued", "running"}:
            if st.button("Cancel generation"):
                api("POST", f"/api/generation-jobs/{job_id}/cancel")
                st.rerun()
        elif job["status"] == "completed":
            if st.button("Open generated project", type="primary"):
                result = job["result"]
                st.session_state["generated"] = {**result, "approved_hash": ""}
                st.session_state["generate.project"] = result["project_id"]
                st.query_params.pop("generation_job", None)
                st.rerun()

    job_progress()
st.divider()
st.subheader("Your generated files")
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
    mode_label = {
        "llm": "Created with local AI",
        "template": "Created from a starter template",
        "saved project": "Saved project loaded",
    }.get(result["generation_mode"], "Your project")
    st.info(mode_label + " · Explore your files, review the findings, then approve when you're ready.")
    st.caption(
        f"Project {result['project_id']} · version {result['content_hash'][:12]}"
        + (f" · Ollama / {result['model_used']}" if result.get("model_used") else "")
    )
    with st.expander("Explore generated source", expanded=True):
        paths = sorted(result["files"], key=lambda path: (path != "app/main.py", path))
        file_path = st.selectbox("Preview file", paths, key=f"generate.file.{result['project_id']}")
        st.code(result["files"][file_path], language="python" if file_path.endswith(".py") else "text")
        st.download_button(
            "Download this file", result["files"][file_path], file_name=file_path.rsplit("/", 1)[-1], mime="text/plain"
        )
    import io
    import zipfile

    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in result["files"].items():
            archive.writestr(path, content)
    st.download_button(
        "Download complete project",
        bundle.getvalue(),
        file_name=f"nexora-project-{result['project_id']}.zip",
        mime="application/zip",
        on_click="ignore",
    )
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

if result:
    with st.expander("Your next steps"):
        st.write(
            "Review these files → approve the exact version → open a pull request → merge after CI → approve a prepared release → monitor the app."
        )
        st.page_link("views/4_CI_CD.py", label="Continue to releases", icon=":material/rocket_launch:")
        st.page_link("views/6_Monitoring.py", label="See app monitoring", icon=":material/monitoring:")

if result:
    if st.button("Track this project's journey"):
        st.session_state["project.journey"] = api("GET", f"/api/projects/{result['project_id']}/journey")
    journey = st.session_state.get("project.journey")
    if journey and journey["project_id"] == result["project_id"]:
        for stage in ["generation", "review", "ci", "release", "monitoring"]:
            st.write(stage.title() + " · " + journey[stage])
        for key, label in [("pull_request", "Open source review"), ("ci_url", "Open linked CI")]:
            if journey.get(key):
                st.link_button(label, journey[key])
        for error in journey["errors"]:
            st.warning(error)
