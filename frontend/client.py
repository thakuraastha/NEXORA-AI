import os
import httpx
import streamlit as st

BASE = os.getenv("BACKEND_URL", "http://127.0.0.1:8000")


def api(method, path, **kwargs):
    try:
        with st.spinner("Contacting NEXORA AI…"):
            token = st.session_state.get("admin_token", "").strip()
            headers = {"Authorization": "Bearer " + token} if token else {}
            response = httpx.request(
                method,
                BASE + path,
                headers=headers,
                timeout=240,
                **kwargs,
            )
            response.raise_for_status()
            return response.json() if response.content else {"status": "completed"}
    except (httpx.HTTPError, ValueError) as exc:
        detail = exc.response.text if isinstance(exc, httpx.HTTPStatusError) else str(exc)
        st.error("Backend request failed: " + detail)
        return None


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
        st.text_input("Admin token", type="password", key="admin_token")
        st.caption("Single-user local prototype")
