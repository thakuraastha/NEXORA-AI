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


def authorized():
    return bool(st.session_state.get("admin_token", "").strip())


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
        st.info("Enter your admin token in the sidebar to enable sensitive actions.")


def setup(title):
    st.set_page_config(page_title="NEXORA AI · " + title, page_icon="◈", layout="wide")
    st.markdown(
        '<style>.stApp{background:#080f20}h1,h2,h3{color:#dbeafe}div[data-testid="stMetric"]{background:#14213a;padding:18px;border-radius:12px}</style>',
        unsafe_allow_html=True,
    )
    st.title(title)
    st.caption("NEXORA AI · Build Smarter. Deploy Faster. Recover Intelligently.")
    with st.sidebar:
        st.markdown("## ◈ NEXORA AI")
        st.text_input(
            "Admin token",
            type="password",
            key="admin_token",
            persist_state="session",
            help="Paste only the ADMIN_TOKEN value from your private .env file. Read-only pages do not require it.",
        )
        st.caption("Admin token entered" if authorized() else "Read-only access · no admin token")
        st.caption("Backend: " + BASE)
