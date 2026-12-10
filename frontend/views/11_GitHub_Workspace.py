"""Private repository access and human-approved exact-base pull requests."""

import streamlit as st
from client import api, setup, authorized, need_admin, fingerprint, project_flow, cached_get


TOKEN_PAGE = "https://github.com/settings/personal-access-tokens/new"


def load_account(refresh=False):
    if refresh or "github.account" not in st.session_state:
        account = api("GET", "/api/github/account")
        if account is None:
            return None
        st.session_state["github.account"] = account
        st.session_state.pop("github.my_repositories", None)
    return st.session_state["github.account"]


def account_section():
    """Link a personal GitHub account once, then pick or create repositories from it."""
    st.subheader("Your GitHub account")
    account = load_account()
    if account is None:
        return
    if not account.get("connected"):
        st.caption(
            "Link your own GitHub account so NEXORA can list your repositories, create new ones and open pull "
            "requests as you. The token is verified with GitHub and stays on the backend; it is never shown again."
        )
        st.link_button("Create a GitHub token", TOKEN_PAGE)
        st.caption(account.get("help", ""))
        with st.form("github.account.link", clear_on_submit=True):
            token = st.text_input("GitHub personal access token", type="password", key="github.account.token")
            submitted = st.form_submit_button("Connect GitHub account", type="primary")
        if submitted:
            if not token.strip():
                st.error("Paste a GitHub personal access token first.")
                return
            result = api("POST", "/api/github/account", json={"token": token})
            if result:
                st.session_state["github.account"] = result
                st.session_state["github.flash"] = "Connected as @" + result["login"]
                st.rerun()
        return
    if st.session_state.get("github.flash"):
        st.success(st.session_state.pop("github.flash"))
    profile, actions = st.columns([3, 1])
    name = f" · {account['name']}" if account.get("name") else ""
    profile.markdown(f"Connected as **[@{account['login']}]({account['html_url']})**{name}")
    profile.link_button("Open my GitHub profile", account["html_url"])
    for warning in account.get("warnings", []):
        st.warning(warning)
    if actions.button("Disconnect GitHub account"):
        if api("DELETE", "/api/github/account") is not None:
            # Drop snapshots and file reads fetched with the removed token.
            for key in [
                k for k in st.session_state if k.startswith(("github.tree.", "github.source.", "github.edit."))
            ]:
                del st.session_state[key]
            load_account(refresh=True)
            st.rerun()
    if st.button("Refresh my repositories", icon=":material/refresh:") or st.session_state.get("github.my_repositories") is None:
        repositories = api("GET", "/api/github/account/repositories")
        if repositories is not None:
            st.session_state["github.my_repositories"] = repositories
    repositories = st.session_state.get("github.my_repositories")
    if repositories:
        by_name = {item["full_name"]: item for item in repositories}
        chosen = st.selectbox(
            "Your repositories",
            list(by_name),
            format_func=lambda name: (
                name
                + (" · private" if by_name[name]["private"] else "")
                + (" · connected" if by_name[name]["connection_id"] else "")
            ),
            key="github.my_repository",
        )
        item = by_name[chosen]
        if not item["can_push"]:
            st.caption("You can read this repository but not push to it; pull requests may need a fork.")
        if st.button("Connect this repository", disabled=bool(item["connection_id"])):
            result = api("POST", "/api/github/account/repositories/connect", json={"repository": chosen})
            if result:
                item["connection_id"] = result["id"]
                st.success("Connected " + result["repository"] + ". Select it under Connected repository below.")
    elif repositories == []:
        st.info("This account has no repositories yet. Create one below.")
    with st.expander("Create a new GitHub repository"):
        with st.form("github.account.create", clear_on_submit=True):
            name = st.text_input("Repository name", placeholder="my-nexora-app")
            description = st.text_input("Description (optional)")
            private = st.checkbox("Private repository", value=True)
            create = st.form_submit_button("Create repository on GitHub")
        if create:
            result = api(
                "POST",
                "/api/github/account/repositories",
                json={"name": name, "private": private, "description": description},
            )
            if result:
                st.session_state.pop("github.my_repositories", None)
                st.success("Created and connected " + result["repository"])
                if result.get("html_url"):
                    st.link_button("Open new repository", result["html_url"])


TEXT_SUFFIXES = (
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".vue",
    ".svelte",
    ".html",
    ".css",
    ".scss",
    ".json",
    ".md",
    ".txt",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".cs",
    ".c",
    ".h",
    ".cpp",
    ".hpp",
    ".swift",
    ".rb",
    ".php",
    ".sh",
    ".sql",
    ".yaml",
    ".yml",
    ".toml",
)


def render(project_id=None, embedded=False):
    if not authorized():
        need_admin()
        st.info("Connect workspace access to read private repositories. GitHub credentials stay on the backend.")
        return
    account_section()
    st.divider()
    st.subheader("Your GitHub workspace")
    st.caption(
        "Connect a private repository, inspect source, propose a change and approve the exact diff into a new branch and pull request."
    )
    with st.expander("Connect a repository by URL (workspace credential or a repository token)"):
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
    if not row.get("available", True):
        st.warning(
            "This repository was connected through your GitHub account, which is now disconnected. "
            "Reconnect your GitHub account above to read files or open pull requests here."
        )
        return
    st.link_button("Open repository on GitHub", "https://github.com/" + row["repository"])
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
    if tree and tree["branch"] == branch:
        st.caption(f"Exact base commit: {tree['commit']} · {tree.get('total_files', len(tree['files']))} files")
        if tree.get("truncated"):
            st.warning(
                f"Large repository: only the first {len(tree['files'])} files are listed here. "
                "Dead-code scans still read the whole branch."
            )
    else:
        tree = None
    if embedded:
        understand_tab, change_tab = st.tabs(["Understand code", "Make changes"])
        dead_tab = None
    else:
        understand_tab, change_tab, dead_tab = st.tabs(["Understand code", "Make changes", "Dead code"])
    with understand_tab:
        understand(selected, tree)
    with change_tab:
        changes(selected, branch, tree)
    if dead_tab is not None:
        with dead_tab:
            dead_code(selected)


def text_files(tree):
    return [
        f["path"]
        for f in tree["files"]
        if f.get("size", 0) <= 200000
        and not any(p.startswith(".env") for p in f["path"].split("/"))
        and f["path"].endswith(TEXT_SUFFIXES)
    ]


def read_file(selected, tree, path):
    key = "github.source." + fingerprint([selected, tree["commit"], path])
    if key not in st.session_state:
        result = api(
            "GET", f"/api/repositories/connections/{selected}/file", params={"path": path, "commit": tree["commit"]}
        )
        if result is None:
            return None
        st.session_state[key] = result["source"]
    return st.session_state[key]


def local_models():
    catalog = cached_get("models", "/api/models") or {}
    return [item["name"] for item in catalog.get("models", [])]


def understand(selected, tree):
    if not tree:
        st.info("Load a branch snapshot to browse and understand its files.")
        return
    files = text_files(tree)
    if not files:
        st.info("No bounded text-source files in this snapshot.")
        return
    path = st.selectbox("File to understand", files, key="github.understand.file." + selected)
    context = fingerprint([selected, tree["commit"], path])
    if st.button("Show file outline", key="github.outline.button"):
        result = api(
            "GET", f"/api/repositories/connections/{selected}/outline", params={"path": path, "commit": tree["commit"]}
        )
        if result:
            st.session_state["github.outline." + context] = result
    outline = st.session_state.get("github.outline." + context)
    if outline:
        facts = f"{outline['lines']} lines · {outline['language']}"
        if outline.get("imports"):
            facts += " · imports: " + ", ".join(outline["imports"][:12])
        st.caption(facts)
        if outline.get("doc"):
            st.write(outline["doc"])
        if outline.get("error"):
            st.warning(outline["error"])
        if outline.get("note"):
            st.caption(outline["note"])
        if outline["symbols"]:
            st.dataframe(
                [
                    {
                        "kind": item["kind"],
                        "name": item["name"],
                        "lines": f"L{item['line']}-{item['end_line']}",
                        "signature": item["signature"],
                        "routes": ", ".join(item.get("endpoints", [])),
                        "summary": item.get("doc", ""),
                    }
                    for item in outline["symbols"]
                ],
                hide_index=True,
            )
        else:
            st.caption("No functions or classes found in this file.")
        source = read_file(selected, tree, path)
        if source is not None:
            with st.expander("Source at this commit"):
                st.code(source, language=path.rsplit(".", 1)[-1], line_numbers=True)
    with st.expander("Ask local AI about this file"):
        question = st.text_area(
            "Your question",
            "Explain what this file does and how its parts fit together.",
            key="github.question." + context,
        )
        models = local_models()
        model = st.selectbox("Explanation model", models, disabled=not models, key="github.explain.model")
        if not models:
            st.caption("No local model is available. The outline above still works without one.")
        if st.button("Explain with local AI", disabled=not models or len(question.strip()) < 5):
            result = api(
                "POST",
                f"/api/repositories/connections/{selected}/explain",
                json={"path": path, "commit": tree["commit"], "question": question, "model": model},
                timeout=300,
            )
            if result:
                st.session_state["github.explain." + context] = result
        explained = st.session_state.get("github.explain." + context)
        if explained:
            st.markdown("**" + explained["summary"] + "**")
            st.write(explained["answer"])
            for point in explained["key_points"]:
                st.markdown("- " + point)
            if explained.get("source_truncated"):
                st.caption("Only the start of this long file was sent to the model.")
            st.caption(explained["note"])


def changes(selected, branch, tree):
    if not tree:
        st.info("Load a branch snapshot before adding, editing or deleting files.")
        return
    files = text_files(tree)
    every_path = {f["path"] for f in tree["files"]}
    staged_key = "github.staged." + fingerprint([selected, tree["commit"]])
    staged = st.session_state.setdefault(staged_key, {})
    edit, add, remove = st.tabs(["Edit a file", "Add a file", "Delete a file"])
    with edit:
        if files:
            path = st.selectbox("Repository file", files, key="github.file." + selected)
            context = fingerprint([selected, tree["commit"], path])
            source = (
                read_file(selected, tree, path)
                if st.button("Open in editor") or ("github.source." + context in st.session_state)
                else None
            )
            if source is not None:
                edit_key = "github.edit." + context
                st.session_state.setdefault(edit_key, staged.get(path) or source)
                with st.expander("Ask local AI to suggest a change"):
                    instruction = st.text_area("Requested source change", key="github.instruction." + context)
                    models = local_models()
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
                replacement = st.text_area("Edited file", height=340, key=edit_key)
                if st.button("Stage this edit", disabled=replacement == source):
                    staged[path] = replacement
                    st.success("Staged an edit to " + path)
        else:
            st.info("No editable text files in this snapshot.")
    with add:
        new_path = st.text_input("New file path", placeholder="app/routes/health.py", key="github.new.path." + selected)
        new_source = st.text_area("New file content", height=240, key="github.new.source." + selected)
        if st.button("Stage new file", disabled=not new_path.strip()):
            clean = new_path.strip().strip("/")
            if clean in every_path:
                st.error(clean + " already exists; edit it instead.")
            else:
                staged[clean] = new_source
                st.success("Staged new file " + clean)
    with remove:
        if files:
            doomed = st.selectbox("File to delete", files, key="github.delete.file." + selected)
            if st.button("Stage deletion"):
                staged[doomed] = None
                st.success("Staged deletion of " + doomed)
    st.markdown("**Staged changes**")
    if not staged:
        st.caption("Nothing staged yet. Edit, add or delete files above; they become one pull request.")
        return
    for path, value in list(staged.items()):
        label = "delete" if value is None else ("add" if path not in every_path else "edit")
        line, action = st.columns([4, 1])
        line.markdown(f"`{label}` {path}")
        if action.button("Unstage", key="github.unstage." + fingerprint([staged_key, path])):
            staged.pop(path)
            st.rerun()
    title = st.text_input("Pull request title", "Review source update", key="github.title." + staged_key)
    proposal_key = "github.proposal." + staged_key
    staged_hash = fingerprint([staged, title])
    if st.button("Prepare exact diff for review", type="primary", disabled=len(title.strip()) < 5):
        result = api(
            "POST",
            f"/api/repositories/connections/{selected}/changes",
            json={"title": title, "base_branch": branch, "expected_commit": tree["commit"], "files": staged},
        )
        if result:
            st.session_state[proposal_key] = {"value": result, "staged_hash": staged_hash}
    saved = st.session_state.get(proposal_key)
    if not saved:
        return
    proposal = saved["value"]
    summary = proposal.get("summary", {})
    st.caption(
        " · ".join(
            f"{len(summary.get(kind, []))} {kind}" for kind in ["added", "modified", "deleted"] if summary.get(kind)
        )
    )
    st.code(proposal["diff"], language="diff")
    st.caption(proposal["validation"])
    current = saved["staged_hash"] == staged_hash
    if not current:
        st.warning("The staged changes or title changed. Prepare a new diff before approval.")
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


def dead_code(selected):
    import runpy
    from pathlib import Path

    st.caption(
        "Scan this repository for possibly unused Python code, review the evidence, and publish an approved "
        "removal as a pull request. Nothing is removed without your approval."
    )
    st.session_state["review.embedded.connection"] = selected
    try:
        runpy.run_path(str(Path(__file__).with_name("10_Dead_Code.py")))
    finally:
        st.session_state.pop("review.embedded.connection", None)


if globals().get("EMBEDDED_PROJECT"):
    render(globals()["EMBEDDED_PROJECT"], embedded=True)
else:
    setup("GitHub workspace")
    active = project_flow(1)
    render(active["id"] if active else None)
