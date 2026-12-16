import hashlib
import json
import os
import re
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo
import httpx
import streamlit as st

BASE = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
NAME_PATTERN = r"[a-z][a-z0-9-]{1,61}"
IMAGE_PATTERN = r"ghcr\.io/[a-z0-9._/-]+:[a-f0-9]{40}"


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def valid_name(value):
    return bool(re.fullmatch(NAME_PATTERN, value))


def authorized(required="developer"):
    token = st.session_state.get("admin_token", "").strip()
    access = st.session_state.get("workspace.access")
    if access and access.get("token_hash") == fingerprint(token):
        return {"viewer": 0, "developer": 1, "operator": 2}.get(access["role"], -1) >= {"developer": 1, "operator": 2}[
            required
        ]
    return bool(token)


def error_detail(response):
    try:
        detail = response.json().get("detail", response.reason_phrase)
    except (ValueError, AttributeError):
        return response.reason_phrase
    if isinstance(detail, list):
        return "; ".join(
            f"{'.'.join(str(p) for p in item.get('loc', []) if p != 'body')}: {item.get('msg', 'Invalid value')}"
            for item in detail
        )
    return detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)


def action_id():
    """One X-Request-ID per Streamlit script run, so every backend call made for one UI action shares it."""
    from streamlit.runtime.scriptrunner import get_script_run_ctx

    ctx = get_script_run_ctx(suppress_warning=True)
    # The run context gets a fresh cursor map on every rerun; holding it keeps identity checks exact.
    run = getattr(ctx, "cursors", None)
    if run is None:
        return uuid.uuid4().hex
    current = getattr(ctx, "_nexora_action", None)
    if current is None or current[0] is not run:
        current = (run, uuid.uuid4().hex)
        ctx._nexora_action = current
    return current[1]


def request_error(message):
    st.session_state["api.last_error"] = message
    st.error(message)


def api(method, path, **kwargs):
    st.session_state.pop("api.last_error", None)
    st.session_state.pop("api.last_status", None)
    token = st.session_state.get("admin_token", "").strip()
    if any(ord(char) < 32 or ord(char) > 126 for char in token):
        request_error("The admin token must be a single-line token. Paste only the value from ADMIN_TOKEN.")
        return None
    headers = {"Authorization": "Bearer " + token} if token else {}
    headers["X-Request-ID"] = action_id()
    idempotency_key = kwargs.pop("idempotency_key", None)
    if idempotency_key:
        # A retried request (timeout, double click) returns the original job or release instead of a second one.
        headers["Idempotency-Key"] = idempotency_key
    if st.session_state.get("workspace.id"):
        # The Account page's workspace switcher; the backend accepts it only for workspaces the caller belongs to.
        headers["X-NEXORA-Workspace"] = str(int(st.session_state["workspace.id"]))
    timeout = kwargs.pop("timeout", 300 if method != "GET" else 30)
    try:
        with st.spinner("Loading workspace data..."):
            response = httpx.request(method, BASE + path, headers=headers, timeout=timeout, **kwargs)
            st.session_state["api.last_request_id"] = response.headers.get("X-Request-ID", "")
            response.raise_for_status()
            st.session_state["api.last_status"] = response.status_code
            return response.json() if response.content else {"status": "completed"}
    except httpx.HTTPStatusError as exc:
        st.session_state["api.last_status"] = exc.response.status_code
        message = error_detail(exc.response)
        if exc.response.status_code == 401:
            message = "Enter a valid admin token in the sidebar for this action."
        request_error(f"Request failed ({exc.response.status_code}): {message}")
    except httpx.TimeoutException:
        request_error(
            "The backend request timed out. For a deployment or rollback, refresh its status and history before retrying; the operation may still be running."
        )
    except httpx.RequestError:
        request_error(f"Cannot reach the NEXORA backend at {BASE}. Check the local runtime and retry.")
    except ValueError:
        request_error("The backend returned an unreadable response. Check the API URL and server logs.")
    return None


def snapshot(key, path, refresh=False):
    key = "snapshot:" + fingerprint(st.session_state.get("admin_token", "")) + ":" + key
    previous = st.session_state.get(key)
    if previous is None or refresh:
        value = api("GET", path)
        if value is not None:
            previous = {
                "value": value,
                "time": datetime.now(ZoneInfo(os.getenv("DISPLAY_TIMEZONE", "Asia/Kolkata"))).strftime("%d %b %Y, %H:%M:%S %Z"),
                "failed": False,
            }
        else:
            previous = {**(previous or {"value": None, "time": None}), "failed": True}
        st.session_state[key] = previous
    return previous


CACHE_SECONDS = float(os.getenv("NEXORA_UI_CACHE_SECONDS", "30"))


def cached_get(key, path, ttl=CACHE_SECONDS):
    """Short-lived GET cache in this browser session only; failures are never cached."""
    import time

    key = fingerprint(st.session_state.get("admin_token", "")) + ":" + key
    entry = st.session_state.get("cache:" + key)
    if entry and time.monotonic() - entry["at"] < ttl:
        return entry["value"]
    value = api("GET", path)
    if value is not None:
        st.session_state["cache:" + key] = {"value": value, "at": time.monotonic()}
    return value


def invalidate(*keys):
    for key in keys:
        key = fingerprint(st.session_state.get("admin_token", "")) + ":" + key
        st.session_state.pop("cache:" + key, None)
        st.session_state.pop("snapshot:" + key, None)


def snapshot_note(record):
    if record.get("time"):
        st.caption("Last successful retrieval: " + record["time"])
    if record["failed"]:
        st.warning("The latest refresh failed. Any previously retrieved data below is stale.")


def need_admin():
    if not authorized():
        st.info("Open Workspace access in the sidebar to unlock this action with your workspace token.")


def steps(active=0):
    labels = ["01  Create", "02  Review", "03  Release", "04  Monitor"]
    st.markdown(
        '<div class="steps">'
        + "".join(
            f'<span class="step {"active" if i == active else ""}">{label}</span>' for i, label in enumerate(labels)
        )
        + "</div>",
        unsafe_allow_html=True,
    )


def apply_theme():
    from pathlib import Path
    st.markdown("<style>" + (Path(__file__).parent / "style.css").read_text() + "</style>", unsafe_allow_html=True)


def setup(title):
    titles = {"Development command center": "Dashboard", "Overview": "Projects",
              "AI application generator": "Create app", "AST code review": "Code review",
              "CI/CD pipelines": "Releases", "Kubernetes deployments": "Deployments",
              "AI failure diagnostics": "Troubleshoot", "Recovery and rollback history": "Recovery",
              "Workspace operations": "Workspace tools", "Incident memory": "Incidents", "Operations": "Watchdog"}
    heading = titles.get(title, title)
    st.set_page_config(page_title="NEXORA STUDIO | " + heading, page_icon=":material/terminal:", layout="wide")
    st.markdown(f'<span class="nx-eyebrow">{eyebrow(heading)}</span>', unsafe_allow_html=True)
    st.title(heading)


def eyebrow(heading):
    """The uppercase label above a page title: the page's menu group, from the one navigation registry."""
    import html
    from navigation import entries

    group = next((group for group, _, title, _ in entries() if title == heading), None)
    return html.escape((group or "NEXORA Studio").upper())


def apply_pending_token():
    """The Account page signs in, registers and signs out by handing the token over here: the sidebar widget owns
    the "admin_token" key, so it may only be changed before the widget is drawn in a run."""
    pending = st.session_state.pop("account.pending_token", None)
    if pending is not None:
        st.session_state["admin_token"] = pending
        st.session_state.pop("workspace.access", None)


def platform_view():
    """True unless the signed-in token belongs to a registered workspace account. Visitors without a token, and
    tokens that cannot be checked, keep the full menu (pages enforce access themselves)."""
    token = st.session_state.get("admin_token", "").strip()
    if not token:
        return True
    access = st.session_state.get("workspace.access")
    if not access or access.get("token_hash") != fingerprint(token):
        try:
            response = httpx.request("GET", BASE + "/api/access", headers={"Authorization": "Bearer " + token}, timeout=10)
            response.raise_for_status()
            access = {**response.json(), "token_hash": fingerprint(token)}
            st.session_state["workspace.access"] = access
        except (httpx.HTTPError, ValueError):
            return True
    return access.get("platform", True)


def workspace_access():
    apply_pending_token()
    with st.expander("Workspace Access", expanded=False):
        st.text_input(
            "Workspace token",
            type="password",
            key="admin_token",
            persist_state="session",
            help="Your workspace token unlocks approvals and deployment actions.",
        )
        if st.button("Check workspace access"):
            access = api("GET", "/api/access")
            if access:
                st.session_state["workspace.access"] = {
                    **access,
                    "token_hash": fingerprint(st.session_state.get("admin_token", "").strip()),
                }
        access = st.session_state.get("workspace.access")
        if access and access.get("token_hash") == fingerprint(st.session_state.get("admin_token", "").strip()):
            st.caption(access["actor"] + " · " + access["role"])
        else:
            st.caption("Token entered · check access" if authorized() else "Browsing mode · approvals are locked")
        st.caption("Workspace tokens unlock NEXORA. GitHub tokens belong in GitHub workspace, not this field.")
        github = st.session_state.get("github.account") or {}
        st.page_link(
            "views/11_GitHub_Workspace.py",
            label="GitHub: @" + github["login"] if github.get("connected") else "Connect GitHub",
            icon=":material/link:",
        )
        st.caption("Backend: " + BASE)

def activate_project(project_id):
    st.session_state["active.project"] = int(project_id)
    st.query_params["project_id"] = str(project_id)


SIGN_IN_HINT = ("Sign in to see your projects: open Account to sign in with your token or create your own account. "
                "Projects are private to their workspace.")


def signed_out_hint():
    """For visitors without a token, project lists are empty by design (projects belong to a workspace): say so
    instead of 'No projects yet'. Returns True when it showed the hint."""
    if st.session_state.get("admin_token", "").strip():
        return False
    st.info(SIGN_IN_HINT)
    st.page_link("views/30_Account.py", label="Open Account")
    return True


def project_flow(stage):
    """One project identity shared by Create, Review, Release and Monitor URLs."""
    projects = api("GET", "/api/projects") or []
    choices = {p["id"]: p for p in projects if p.get("files")}
    requested = st.query_params.get("project_id", st.session_state.get("active.project"))
    try:
        requested = int(requested)
    except (TypeError, ValueError):
        requested = None
    if not choices:
        steps(stage)
        if not signed_out_hint():
            st.caption("Create an app to start a connected project journey.")
        return None
    current = requested if requested in choices else next(iter(choices))
    # A URL explicitly selecting a project wins over a previous page widget value.
    if st.session_state.get(f"workflow.url.{stage}") != requested and requested in choices:
        st.session_state[f"workflow.project.{stage}"] = requested
        st.session_state[f"workflow.url.{stage}"] = requested
    if st.session_state.get(f"workflow.project.{stage}") not in choices:
        st.session_state.pop(f"workflow.project.{stage}", None)
    selected = st.selectbox(
        "Active project",
        list(choices),
        index=list(choices).index(current),
        format_func=lambda pid: f"{choices[pid]['name']} · {pid}",
        key=f"workflow.project.{stage}",
    )
    activate_project(selected)
    project = choices[selected]
    st.caption(f"{project['name']} · source {project['content_hash'][:12]} · project selection follows each step")
    links = [
        ("Plan", "2_AI_Generator"), ("Generate", "2_AI_Generator"), ("Review", "3_AST_Review"),
        ("Validate", "3_AST_Review"), ("Secure", "20_Security"), ("Build", "16_Pipelines"),
        ("Test", "16_Pipelines"), ("Release", "4_CI_CD"), ("Deploy", "5_Kubernetes"), ("Monitor", "6_Monitoring")]
    with st.expander("Application lifecycle", expanded=False):
        for offset in (0, 5):
            for col, (label, name) in zip(st.columns(5), links[offset:offset + 5]):
                col.page_link(f"views/{name}.py", label=label, query_params={"project_id": selected}, width="stretch")
        key = f"journey.{selected}.{project['content_hash']}"
        if st.button("Retrieve lifecycle evidence", key="refresh." + key):
            st.session_state[key] = api("GET", f"/api/projects/{selected}/journey")
        evidence = st.session_state.get(key)
        if evidence:
            st.dataframe([{"stage": label, "observed state": evidence.get(field, "Not recorded")}
                          for label, field in [("Generation", "generation"), ("Review", "review"), ("CI build / test / secure", "ci"),
                                               ("Release / deploy", "release"), ("Monitoring", "monitoring")]], hide_index=True)
            if evidence.get("commit_sha"):
                st.caption("Commit " + evidence["commit_sha"])
            for error in evidence.get("errors", []):
                st.warning(error)
        else:
            st.caption("Lifecycle evidence has not been retrieved for this source version. Opening a page does not mark a stage complete.")
    return project


def professional_text(text):
    """Presentation for platform narrative only; never apply to raw evidence or user input."""
    return re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0E\uFE0F\u200D]", "", str(text))
