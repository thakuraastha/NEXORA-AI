"""Account: sign in with an existing token, create a developer account, manage personal tokens, link your own
GitHub account and switch workspace. Every action calls /api/auth/* or /api/github/account*; nothing here reads
another user's data."""
import streamlit as st

from client import api, setup

TOKEN_ONCE = "Copy it now: NEXORA stores only its hash and cannot show it again."


def signed_in():
    return bool(st.session_state.get("admin_token", "").strip())


def remember(token):
    """Hand the token to the sidebar's Workspace token field on the next run (see client.workspace_access)."""
    st.session_state["account.pending_token"] = token
    st.rerun()


def sign_in_or_register():
    login, register = st.tabs(["Sign in with a token", "Create a developer account"])
    with login:
        st.caption("Works from any laptop or browser: the owner's token, or a personal token from `nexora token create`.")
        with st.form("account.login"):
            token = st.text_input("NEXORA token", type="password")
            if st.form_submit_button("Sign in", type="primary") and token.strip():
                remember(token.strip())
    with register:
        st.caption("Creates your own account and workspace, which you administer, plus your first personal token. "
                   "You can link your own GitHub account afterwards.")
        with st.form("account.register"):
            username = st.text_input("Username", max_chars=30, help="3-30 lowercase letters, digits and hyphens")
            if st.form_submit_button("Create account", type="primary") and username.strip():
                created = api("POST", "/api/auth/register", json={"username": username.strip()})
                if created:
                    st.session_state["account.new_token"] = created["token"]
                    remember(created["token"])


def profile(me):
    st.subheader("Profile")
    cols = st.columns(4)
    cols[0].metric("Account", me["actor"])
    cols[1].metric("Workspace", next((w["slug"] for w in me["workspaces"] if w["id"] == me["workspace_id"]),
                                     str(me["workspace_id"])))
    cols[2].metric("Workspace role", me["workspace_role"])
    cols[3].metric("Platform owner", "yes" if me["platform_owner"] else "no")
    if len(me["workspaces"]) > 1:
        ids = [w["id"] for w in me["workspaces"]]
        chosen = st.selectbox("Active workspace", ids, index=ids.index(me["workspace_id"]),
                              format_func=lambda i: next(f"{w['slug']} ({w['role']})" for w in me["workspaces"] if w["id"] == i))
        if chosen != me["workspace_id"]:
            st.session_state["workspace.id"] = chosen
            st.session_state.pop("account.me", None)
            st.rerun()


def tokens():
    st.subheader("Personal access tokens")
    new = st.session_state.pop("account.new_token", None)
    if new:
        st.success("Your new token. " + TOKEN_ONCE)
        st.code(new, language=None)
    with st.form("account.token"):
        cols = st.columns([3, 1, 1])
        name = cols[0].text_input("Name", value="laptop", max_chars=60)
        days = cols[1].number_input("Days", min_value=1, max_value=365, value=90)
        scope = cols[2].selectbox("Scope", ["full", "read"])
        if st.form_submit_button("Generate token"):
            created = api("POST", "/api/auth/tokens", json={"name": name, "days": int(days), "scope": scope})
            if created:
                st.session_state["account.new_token"] = created["token"]
                st.rerun()
    rows = api("GET", "/api/auth/tokens")
    if rows is None:
        return
    if not rows:
        st.info("This identity has no personal tokens. The owner's server token keeps working; generate personal "
                "tokens to sign in on other devices without sharing it.")
        return
    st.dataframe([{k: r[k] for k in ("id", "name", "prefix", "scope", "created_at", "expires_at", "last_used_at", "revoked")}
                  for r in rows], hide_index=True, width="stretch")
    active = [r["id"] for r in rows if not r["revoked"]]
    if active:
        cols = st.columns([2, 1, 1])
        chosen = cols[0].selectbox("Token", active, format_func=lambda i: next(f"{r['id']} · {r['name']} · {r['prefix']}…" for r in rows if r["id"] == i))
        if cols[1].button("Rotate"):
            rotated = api("POST", f"/api/auth/tokens/{chosen}/rotate")
            if rotated:
                st.session_state["account.new_token"] = rotated["token"]
                st.rerun()
        if cols[2].button("Revoke"):
            if api("DELETE", f"/api/auth/tokens/{chosen}"):
                st.rerun()


def github():
    st.subheader("Your GitHub account")
    account = api("GET", "/api/github/account")
    if account is None:
        return
    if account.get("connected"):
        st.success(f"Linked to GitHub as {account['login']}. NEXORA uses only this account for your repositories, "
                   "pull requests and Actions.")
        for warning in account.get("warnings", []):
            st.warning(warning)
        if st.button("Disconnect GitHub"):
            api("DELETE", "/api/github/account")
            st.rerun()
        return
    st.caption("Link your own GitHub account. NEXORA never uses the platform owner's GitHub credential for you.")
    device, pat = st.tabs(["Sign in with GitHub (device code)", "Personal access token"])
    with device:
        flow = st.session_state.get("account.device")
        if not flow:
            if st.button("Get a GitHub sign-in code", type="primary"):
                started = api("POST", "/api/github/account/device")
                if started:
                    st.session_state["account.device"] = started
                    st.rerun()
        else:
            st.info(f"Open {flow['verification_uri']} and enter **{flow['user_code']}**, signed in with your own GitHub "
                    "account, then approve NEXORA STUDIO.")
            st.link_button("Open GitHub", flow["verification_uri"])
            if st.button("I approved it — check now"):
                result = api("POST", "/api/github/account/device/poll", json={"flow": flow["flow"]})
                if result and result["status"] == "linked":
                    st.session_state.pop("account.device", None)
                    st.rerun()
                elif result and result["status"] == "pending":
                    st.warning("GitHub has not seen the approval yet; approve it there, then check again.")
                elif result:
                    st.session_state.pop("account.device", None)
                    st.error(f"GitHub sign-in {result['status']}: {result.get('detail', '')}")
    with pat:
        st.caption(account.get("help", ""))
        with st.form("account.pat"):
            value = st.text_input("GitHub token", type="password")
            if st.form_submit_button("Link token") and value.strip():
                if api("POST", "/api/github/account", json={"token": value.strip()}):
                    st.rerun()


def account():
    setup("Account")
    if not signed_in():
        sign_in_or_register()
        return
    me = api("GET", "/api/auth/whoami")
    if me is None:
        st.info("This token is not accepted. Sign in again or create an account.")
        if st.button("Clear this token"):
            remember("")
        return
    profile(me)
    tokens()
    github()
    st.divider()
    if st.button("Sign out"):
        api("POST", "/api/auth/logout")
        for key in ("workspace.id", "account.device"):
            st.session_state.pop(key, None)
        remember("")
    st.caption("Signing out revokes a personal token on the server; the owner's server token is only removed from "
               "this browser.")
