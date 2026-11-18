import hashlib
import json
import os
import re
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


def request_error(message):
    st.session_state["api.last_error"] = message
    st.error(message)


def api(method, path, **kwargs):
    st.session_state.pop("api.last_error", None)
    token = st.session_state.get("admin_token", "").strip()
    if any(ord(char) < 32 or ord(char) > 126 for char in token):
        request_error("The admin token must be a single-line token. Paste only the value from ADMIN_TOKEN.")
        return None
    headers = {"Authorization": "Bearer " + token} if token else {}
    timeout = kwargs.pop("timeout", 300 if method != "GET" else 30)
    try:
        with st.spinner("Contacting NEXORA AI…"):
            response = httpx.request(method, BASE + path, headers=headers, timeout=timeout, **kwargs)
            st.session_state["api.last_request_id"] = response.headers.get("X-Request-ID", "")
            response.raise_for_status()
            return response.json() if response.content else {"status": "completed"}
    except httpx.HTTPStatusError as exc:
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
    key = "snapshot:" + key
    previous = st.session_state.get(key)
    if previous is None or refresh:
        value = api("GET", path)
        if value is not None:
            previous = {
                "value": value,
                "time": datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %H:%M:%S IST"),
                "failed": False,
            }
        else:
            previous = {**(previous or {"value": None, "time": None}), "failed": True}
        st.session_state[key] = previous
    return previous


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


def setup(title):
    from pathlib import Path

    st.set_page_config(page_title="NEXORA · " + title, page_icon="✦", layout="wide")
    st.markdown("<style>" + (Path(__file__).parent / "style.css").read_text() + "</style>", unsafe_allow_html=True)
    titles = {
        "Development command center": (
            "Your ideas. Ready to build.",
            "A little inspiration. A clear path to your next app.",
        ),
        "Overview": ("Your workspace", "All your projects, with everything you need to move them forward."),
        "AI application generator": ("Create something new.", "Describe your idea. Choose your model. Make it yours."),
        "AST code review": (
            "A second look at your code",
            "Understand quality and security findings before you release.",
        ),
        "CI/CD pipelines": ("Ready for release", "Follow your builds and approve exactly what goes live."),
        "Kubernetes deployments": ("Your running apps", "A clear view of deployment health, pods, and releases."),
        "Monitoring": ("A pulse on your app", "Live performance, availability, and the signals that matter."),
        "AI failure diagnostics": (
            "Let's work through it",
            "Turn a failure log into an explanation and a reviewed next step.",
        ),
        "Recovery and rollback history": (
            "Back to a healthy release",
            "Review recovery history and restore a verified previous version.",
        ),
    }
    heading, description = titles.get(title, (title, "Build smarter. Deploy with confidence."))
    st.caption("WORKSPACE / " + title.upper())
    st.title(heading)
    st.caption(description)
    with st.sidebar:
        st.markdown(
            '<div class="side-note">Your local AI development studio.<br>Built around your ideas.</div>',
            unsafe_allow_html=True,
        )
        with st.expander("Workspace access", expanded=False):
            st.text_input(
                "Workspace token",
                type="password",
                key="admin_token",
                persist_state="session",
                help="Your local workspace token unlocks approvals and deployment actions.",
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
            st.caption("Backend: " + BASE)
