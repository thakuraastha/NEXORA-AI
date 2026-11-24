"""Private repository access and human-approved exact-base pull requests."""

import streamlit as st
from client import api, setup, authorized, need_admin, fingerprint, project_flow


def render(project_id=None):
    if not authorized():
        need_admin()
        st.info("Connect workspace access to read private repositories. GitHub credentials stay on the backend.")
        return
    st.subheader("Your GitHub workspace")
    st.caption(
        "Connect a private repository, inspect source, propose a change and approve the exact diff into a new branch and pull request."
    )
    with st.expander("Connect a private GitHub repository"):
        with st.form("github.connect", clear_on_submit=True):
            repository = st.text_input(
                "GitHub repository URL", placeholder="https://github.com/owner/private-repository"
            )
            reuse = st.checkbox("Use the GitHub credential already configured in this workspace", value=True)
            token = st.text_input(
                "GitHub personal access token",
                type="password",
                help="Required only when not reusing the workspace credential. Never enter your workspace token here.",
            )
            submit = st.form_submit_button("Verify and connect repository")
        if submit:
            payload = {"repository": repository, "use_workspace_credential": reuse}
            if not reuse:
                payload["token"] = token
            elif token:
                st.error("Clear the token field when reusing the workspace credential.")
                return
            result = api("POST", "/api/repositories/connections", json=payload)
            if result:
                st.success("Verified repository access. " + result["repository"])
    connections = api("GET", "/api/repositories/connections") or []
    if not connections:
        st.info("No named repositories connected yet. Open the connection form above.")
        return
    by_id = {item["id"]: item for item in connections}
    selected = st.selectbox(
        "Connected repository", list(by_id), format_func=lambda key: by_id[key]["repository"], key="github.connection"
    )
    row = by_id[selected]
    st.caption("Credential storage: " + row["credential"] + " · repository owner: " + row["account"])
    st.link_button("Open private repository on GitHub", "https://github.com/" + row["repository"])
    if project_id and st.button("Use this repository for this generated project's source PR"):
        result = api("PUT", f"/api/repositories/projects/{project_id}/connection", json={"connection_id": selected})
        if result:
            st.success("Project source publication now targets " + result["repository"])
    branch = st.text_input("Repository branch", row["default_branch"], key="github.branch." + selected)
    tree_key = "github.tree." + selected
    if st.button("Load repository snapshot"):
        result = api("GET", f"/api/repositories/connections/{selected}/tree", params={"branch": branch})
        if result:
            st.session_state[tree_key] = result
    tree = st.session_state.get(tree_key)
    if not tree or tree["branch"] != branch:
        st.info("Load a branch snapshot before reading or editing its files.")
        return
    st.caption("Exact base commit: " + tree["commit"])
    if tree.get("truncated"):
        st.warning("The repository tree is too large to list completely. This is a partial file listing.")
    allowed = [
        f["path"]
        for f in tree["files"]
        if f.get("size", 0) <= 200000
        and not any(p.startswith(".env") for p in f["path"].split("/"))
        and f["path"].endswith(
            (
                ".py",
                ".js",
                ".ts",
                ".tsx",
                ".jsx",
                ".html",
                ".css",
                ".json",
                ".md",
                ".txt",
                ".go",
                ".rs",
                ".java",
                ".yaml",
                ".yml",
            )
        )
    ]
    if not allowed:
        st.info("No bounded text-source files in this snapshot.")
        return
    path = st.selectbox("Repository file", allowed, key="github.file." + selected)
    context = fingerprint([selected, branch, tree["commit"], path])
    source_key = "github.source." + context
    edit_key = "github.edit." + context
    if st.button("Read selected file"):
        result = api(
            "GET", f"/api/repositories/connections/{selected}/file", params={"path": path, "commit": tree["commit"]}
        )
        if result:
            st.session_state[source_key] = result["source"]
            st.session_state[edit_key] = result["source"]
    source = st.session_state.get(source_key)
    if source is None:
        return
    with st.expander("Original source at this commit"):
        st.code(source, language=path.rsplit(".", 1)[-1])
    with st.expander("Ask local AI to suggest a change"):
        instruction = st.text_area("Requested source change", key="github.instruction." + context)
        catalog = api("GET", "/api/models") or {}
        models = [item["name"] for item in catalog.get("models", [])]
        model = st.selectbox("Repository change model", models, disabled=not models)
        if st.button("Prepare AI suggestion", disabled=not models or len(instruction.strip()) < 10):
            suggested = api(
                "POST",
                f"/api/repositories/connections/{selected}/suggest",
                json={"path": path, "commit": tree["commit"], "instruction": instruction, "model": model},
                timeout=300,
            )
            if suggested:
                st.session_state[edit_key] = suggested["source"]
                st.session_state["github.explanation." + context] = suggested["explanation"]
        if st.session_state.get("github.explanation." + context):
            st.write(st.session_state["github.explanation." + context])
            st.caption("Draft suggestion only. It has not changed GitHub or passed project tests.")
    replacement = st.text_area("Proposed complete file", height=340, key=edit_key)
    title = st.text_input("Pull request title", "Review source update", key="github.title." + context)
    proposal_key = "github.proposal." + context
    if st.button("Prepare exact diff for human review", disabled=replacement == source or len(title.strip()) < 5):
        result = api(
            "POST",
            f"/api/repositories/connections/{selected}/changes",
            json={
                "title": title,
                "base_branch": branch,
                "expected_commit": tree["commit"],
                "files": {path: replacement},
            },
        )
        if result:
            st.session_state[proposal_key] = {"value": result, "editor_hash": fingerprint([replacement, title])}
    saved = st.session_state.get(proposal_key)
    if saved:
        proposal = saved["value"]
        st.code(proposal["diff"], language="diff")
        st.caption(proposal["validation"])
        current = saved["editor_hash"] == fingerprint([replacement, title])
        if not current:
            st.warning("The editor changed. Prepare a new diff before approval.")
        confirmed = st.checkbox(
            "I reviewed this exact diff and approve a new GitHub branch and pull request",
            key="github.approve." + proposal["id"],
        )
        if st.button(
            "Approve and create pull request",
            type="primary",
            disabled=not (current and confirmed) or proposal["status"] == "published",
        ):
            result = api(
                "POST",
                f"/api/repositories/changes/{proposal['id']}/approve",
                json={"approval_hash": proposal["approval_hash"], "approved": True},
                timeout=120,
            )
            if result:
                st.session_state[proposal_key]["value"] = result
                proposal = result
        if proposal.get("pull_request_url"):
            st.success("Approved proposal published. Review project CI and merge on GitHub when ready.")
            st.link_button("Open source-change pull request", proposal["pull_request_url"])
        elif proposal["status"] in {"publishing", "needs_reconciliation"}:
            st.warning(
                "Publication needs reconciliation. Reusing approval checks the recorded branch; no second branch is created."
            )


if globals().get("EMBEDDED_PROJECT"):
    render(globals()["EMBEDDED_PROJECT"])
else:
    setup("GitHub workspace")
    active = project_flow(1)
    render(active["id"] if active else None)
