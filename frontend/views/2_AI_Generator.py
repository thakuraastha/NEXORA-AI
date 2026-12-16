import json
import streamlit as st
from client import setup, api, valid_name, snapshot, project_flow, activate_project, authorized, invalidate

MODEL_START_SECONDS = 90
MODEL_POLL_SECONDS = float(__import__("os").getenv("NEXORA_MODEL_POLL_SECONDS", "3"))

setup("AI application generator")
active = project_flow(0)
with st.expander("Supported application profiles"):
    capabilities = snapshot("generation.capabilities", "/api/generation-capabilities")["value"]
    if capabilities:
        st.json(capabilities)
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
        if selected.get("reason"):
            st.caption(selected["profile"] + " · " + selected["reason"])
            if selected.get("source"):
                st.link_button("Model documentation / rationale", selected["source"])
        if selected.get("observed", {}).get("tasks"):
            observation = selected["observed"]
            duration = observation.get("generation_seconds")
            speed = observation.get("tokens_per_second")
            st.caption(
                f"Observed coding microtask: {observation['passed_tasks']}/{observation['tasks']} passed"
                + (
                    f" · {duration}s · {speed} tokens/s"
                    if duration is not None
                    else " · rejected before runtime validation"
                )
            )
            if observation["passed_tasks"] < observation["tasks"]:
                st.warning(
                    "This model failed the recorded microtask. Treat generated code as a candidate; independent validation is required."
                )
            st.caption(selected["benchmark_scope"])
        if selected.get("size_bytes"):
            st.caption(f"{selected.get('family', 'Local model')} · {selected['size_bytes'] / 1024**3:.1f} GB on disk")
    else:
        st.info((catalog or {}).get("message", "Start local models, then refresh. Saved projects remain available."))
    running = bool((catalog or {}).get("connected") or (catalog or {}).get("starting"))
    if (catalog or {}).get("runtime") == "host":
        st.caption("AI runs on your Mac's Ollama (GPU). It starts with your Mac; no cluster model to start or pause.")
    elif st.button(
        "Pause local models" if running else "Start local models",
        disabled=not authorized("operator"),
    ):
        result = api("POST", "/api/deployments/ollama/power", json={"enabled": not running})
        if result and result.get("enabled"):
            # Scaling up returns at once; wait for Ollama so the page never caches a stale "unavailable".
            import time

            deadline = time.monotonic() + MODEL_START_SECONDS
            with st.status("Starting local models… usually 10–30 seconds") as progress:
                while time.monotonic() < deadline:
                    time.sleep(MODEL_POLL_SECONDS)
                    current = api("GET", "/api/models")
                    if current and current.get("connected"):
                        progress.update(label="Local models are ready", state="complete")
                        break
                else:
                    progress.update(label="Models are still starting; use Refresh models shortly", state="error")
        if result:
            invalidate("models")
            st.rerun()
    st.caption(
        "Run one model at a time. Pause models after AI work to release memory; saved projects and monitoring stay available."
    )
    st.markdown(
        """<div class="preview-panel"><span class="eyebrow">WHAT YOU'LL GET</span><h3>Your idea, with a strong foundation.</h3><p>A complete browser-app or Python API candidate, tests, and deployment files. Runtime checks are required before release. Preview the code and its quality checks before you approve anything.</p><code>app/ &nbsp; web/ &nbsp; tests/ &nbsp; deployment recipe &nbsp; README</code></div>""",
        unsafe_allow_html=True,
    )
    with st.expander("About model choices"):
        st.write(
            "Choose from the models already installed in your Ollama server. Different models vary in speed, memory needs, and code quality. The choice applies to this generation only."
        )
        st.caption("Hosted providers are not enabled in this workspace.")
with config:
    st.subheader("What would you like to build?")
    st.caption(
        "Describe the app domain, pages, user actions, data and acceptance examples. Browser apps can combine a UI with Python APIs; other framework/native runtimes require a supported profile."
    )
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
    strategy = st.radio(
        "Build mode", ["Custom app · local AI", "Instant starter · unchanged template"], horizontal=True
    )
    strategy_value = "starter" if strategy.startswith("Instant") else "custom"
    authoring = (
        st.radio("Scope authoring", ["Local AI plan", "Developer JSON"], horizontal=True)
        if strategy_value == "custom"
        else "Local AI plan"
    )
    st.caption(
        "Instant starters target 2–5 seconds. Custom multi-file generation depends on model speed and request size; validation runs separately."
    )
    with st.form("generate"):
        name = st.text_input("Project name", "task-manager", key="generate.name", max_chars=62, persist_state="session")
        # The same profiles the backend advertises (and its starters genuinely support).
        profiles = {item["id"]: item for item in (capabilities or {}).get("profiles", [])}
        if not profiles:
            st.error("Generation profiles are unavailable from the backend; reload when it is reachable.")
        template = st.selectbox(
            "Template",
            list(profiles),
            format_func=lambda value: profiles[value]["name"],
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
        manual_json = ""
        if authoring == "Developer JSON":
            st.caption(
                "Write requirements with id, description and routes such as POST /api/add. Add concrete acceptance_checks with method, path, status, request_json and expected_json. Include GET / and GET /health. Saving scope does not approve generation or execution."
            )
            manual_json = st.text_area(
                "Developer-authored scope JSON",
                '{"requirements":[],"proposed_additions":[],"limitations":[],"acceptance_checks":[]}',
                height=230,
                max_chars=16000,
            )
        submitted = st.form_submit_button(
            "Save developer scope" if authoring == "Developer JSON" else "Review app scope",
            type="primary",
            width="stretch",
            icon=":material/auto_awesome:",
        )
if submitted:
    if not valid_name(name):
        st.error("Use 2–62 lowercase letters, digits or hyphens, starting with a letter.")
    elif len(prompt.strip()) < 10:
        st.error("Describe the application using at least 10 characters.")
    elif not model and strategy_value == "custom":
        st.error("Choose an installed Ollama model before generating.")
    else:
        request = {
            "project_name": name,
            "prompt": prompt,
            "template": template,
            "model": model,
            "strategy": strategy_value,
        }
        if authoring == "Developer JSON":
            try:
                scope = json.loads(manual_json)
            except ValueError:
                st.error("Scope must be valid JSON. No model or generation job was started.")
                scope = None
            plan = (
                api("POST", "/api/generation-plans/manual", json={"request": request, "scope": scope})
                if isinstance(scope, dict)
                else None
            )
        else:
            plan = api("POST", "/api/generation-plans", json=request)
        if plan:
            st.session_state["generate.scope"] = {"request": request, "plan": plan}
scoped = st.session_state.get("generate.scope")
if scoped:
    request, plan = scoped["request"], scoped["plan"]
    matches = request == {
        "project_name": name,
        "prompt": prompt,
        "template": template,
        "model": model,
        "strategy": strategy_value,
    }
    st.subheader("Approve what will be built")
    for feature in plan["requirements"]:
        st.write("• " + feature["description"])
        st.caption(" · ".join(feature["routes"]))
    if plan.get("acceptance_checks"):
        st.caption(
            "Review these response examples against your request; runtime validation will enforce them independently of generated tests."
        )
        st.json(plan["acceptance_checks"])
    additions = st.multiselect(
        "Optional additions — only selected items are permitted",
        [f["id"] for f in plan["proposed_additions"]],
        format_func=lambda fid: next(f["description"] for f in plan["proposed_additions"] if f["id"] == fid),
        key="generate.additions." + plan["plan_id"],
    )
    for limitation in plan["limitations"]:
        st.warning(limitation)
    with st.expander("Retrieved starter references"):
        st.caption(plan["retrieval"])
        for reference in plan["references"]:
            st.caption(reference["id"])
    accepted = st.checkbox(
        "I approve this scope and the selected additions", key="generate.scope.approved." + plan["plan_id"]
    )
    if not matches:
        st.warning("Inputs changed. Review a new app scope before generating.")
    if st.button("Generate approved app", type="primary", disabled=not (matches and accepted)):
        result = api(
            "POST",
            "/api/generation-jobs",
            json={**request, "plan_id": plan["plan_id"], "scope_approved": True, "approved_additions": additions},
            idempotency_key="plan-" + plan["plan_id"],  # a resend of this plan returns its job, never a second one
        )
        if result:
            st.query_params["generation_job"] = result["job_id"]
            st.rerun()
job_id = st.query_params.get("generation_job")
if job_id:
    st.caption("This generation is saved on the backend. You can refresh this page or keep its URL to return.")

    terminal_key = "generation.terminal." + job_id

    @st.fragment(run_every=None if st.session_state.get(terminal_key) else "1s")
    def job_progress():
        job = api("GET", f"/api/generation-jobs/{job_id}")
        if not job:
            if st.session_state.get("api.last_status") == 404:
                st.query_params.pop("generation_job", None)
                st.rerun()
            return
        terminal = {"awaiting_approval", "completed", "review_blocked", "failed", "cancelled", "interrupted",
                    "recoverable"}
        if job["status"] in terminal and not st.session_state.get(terminal_key):
            st.session_state[terminal_key] = True
            st.rerun()
        if job["status"] == "review_blocked":
            st.warning("Review blocked · " + job["message"])
        else:
            st.info(job["status"].title() + " · " + job["message"])
        supervision = job.get("watchdog")
        if supervision:
            st.caption(f"Watchdog: {supervision['state']} · job age {job['elapsed_seconds']:.0f}s · last update {supervision['heartbeat_age_seconds']:.0f}s ago · heartbeat deadline {supervision['heartbeat_deadline_seconds']}s")
            if supervision['state'] == 'Deadline exceeded':
                st.warning("A configured generation deadline has been exceeded. Inspect watchdog evidence before retrying.")
            st.page_link("views/14_Operations.py", label="Inspect watchdog and incident evidence")
        if job.get("trace_id"):
            st.caption("Request trace: " + job["trace_id"])
            st.link_button("Investigate this request", "/Workspace_Operations?trace_id=" + job["trace_id"])
        if job["status"] in {"queued", "running"}:
            if st.button("Cancel generation"):
                api("POST", f"/api/generation-jobs/{job_id}/cancel")
                st.rerun()
        elif job["status"] in {"recoverable", "interrupted"} and not job.get("result"):
            if st.button("Retry this generation", help="Requeues the same approved plan; nothing was saved before the restart"):
                if api("POST", f"/api/generation-jobs/{job_id}/retry"):
                    st.session_state.pop(terminal_key, None)
                    st.rerun()
        elif job["status"] in {"awaiting_approval", "releasing", "completed", "review_blocked"} and job.get("result"):
            if st.button("Open generated project", type="primary"):
                result = job["result"]
                st.session_state["generated"] = {**result, "approved_hash": ""}
                st.session_state["generate.project"] = result["project_id"]
                activate_project(result["project_id"])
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
        activate_project(pid)
        st.session_state["generated"] = {
            "project_id": p["id"],
            "files": p["files"],
            "content_hash": p["content_hash"],
            "approved_hash": p["approved_hash"],
            "generation_mode": "saved project",
            "validation": None,
        }
        st.session_state.pop("generate.published", None)
        st.rerun()
elif projects is not None:
    st.info("No generated projects saved yet.")
if active and (
    st.session_state.get("generated", {}).get("project_id") != active["id"]
    or st.session_state.get("generated", {}).get("content_hash") != active["content_hash"]
):
    st.session_state["generated"] = {
        "project_id": active["id"],
        "files": active["files"],
        "content_hash": active["content_hash"],
        "approved_hash": active["approved_hash"],
        "generation_mode": "saved project",
        "validation": None,
    }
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
    current_name = next(
        (p["name"] for p in (projects or []) if p["id"] == result["project_id"]),
        f"nexora-project-{result['project_id']}",
    )
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in result["files"].items():
            archive.writestr(current_name + "/" + path, content)
    st.download_button(
        "Download complete project",
        bundle.getvalue(),
        file_name=current_name + ".zip",
        mime="application/zip",
        on_click="ignore",
    )
    if result.get("timing"):
        st.caption(f"Generation: {result['timing']['total_seconds']:.2f}s · cache hit: {result['timing']['cache_hit']}")
    st.page_link(
        "views/3_AST_Review.py", label="Continue to Code review →", query_params={"project_id": result["project_id"]}
    )
    st.caption(
        "Code review includes source quality, dead-code suggestions, developer chat, isolated tests, and approved GitHub publication. Deployment remains optional."
    )
