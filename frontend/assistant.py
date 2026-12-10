import streamlit as st
from client import api, cached_get, fingerprint, professional_text, authorized, need_admin


def render_assistant(p):
    pid, version = p["id"], p["content_hash"]
    st.subheader("Understand this code")
    need_admin()
    st.caption(
        "Read-only Ollama assistant. Answers retrieve source from this project version; they cannot approve, edit, publish or deploy."
    )
    catalog = cached_get("models", "/api/models") or {}
    models = [item["name"] for item in catalog.get("models", [])]
    model = st.selectbox("Assistant model", models, disabled=not models)
    selected_model = next((item for item in catalog.get("models", []) if item["name"] == model), {})
    if selected_model.get("reason"):
        st.caption(selected_model["profile"] + " · " + selected_model["reason"])
    history_key = f"review.chat.{pid}.{version}"
    for message in st.session_state.get(history_key, []):
        with st.chat_message(message["role"]):
            st.write(professional_text(message["text"]) if message["role"] == "assistant" else message["text"])
            if message.get("interpretation"):
                with st.expander("Model interpretation — verify against source"):
                    st.write(professional_text(message["interpretation"]))
            if message.get("references"):
                with st.expander("Retrieved source citations"):
                    for ref in message["references"]:
                        st.caption(ref["id"])
                        st.code(ref["excerpt"], language="python" if ref["path"].endswith(".py") else "text")
    question = st.chat_input("Ask how a route, function, or file works…", disabled=not (models and authorized()), key=f"review.ask.{pid}")
    if question:
        response = api(
            "POST",
            f"/api/projects/{pid}/chat",
            json={"question": question, "model": model, "content_hash": version},
            timeout=200,
        )
        if response:
            st.session_state.setdefault(history_key, []).extend(
                [
                    {"role": "user", "text": question},
                    {
                        "role": "assistant",
                        "text": "\n\n".join(response.get("source_facts", []))
                        or "No matching symbol could be verified. Select a function or route from this project and ask about it.",
                        "interpretation": response["answer"] + "\n\nModel uncertainty: " + response["uncertainty"],
                        "references": response["references"],
                    },
                ]
            )
            st.rerun()
    with st.expander("Analyze a separate Python snippet", expanded=True):
        snippet_analyzer()


def snippet_analyzer():
    """Paste Python and analyze it without running it. A form sends exactly the pasted text with the click (a
    plain text box sends its value only when it loses focus, so a paste followed by a click was lost)."""
    with st.form("ast.snippet", border=False):
        source = st.text_area("Python source", key="ast.source", height=220, max_chars=200000,
                              placeholder='Paste Python code here, for example:\n\nimport os\n\ndef greet(name):\n    return "Hello " + name')
        submitted = st.form_submit_button("Analyze without execution", type="primary")
    if submitted:
        if not source.strip():
            st.warning("Paste some Python code into the box first.")
        elif not authorized():
            need_admin()
        else:
            report = api("POST", "/api/analyze", json={"source": source})
            if report:
                st.session_state["ast.review"] = {"source": fingerprint(source), "result": report,
                                                  "lines": len(source.splitlines())}
    snippet = st.session_state.get("ast.review")
    if snippet:
        st.caption(f"Results for the {snippet.get('lines', '?')}-line snippet last analyzed. Nothing was executed.")
        snippet_summary(snippet["result"])


def snippet_summary(result):
    """A readable verdict per checker. A linter's exit code 1 means it reported findings, not that it broke."""
    issues = result.get("issues", [])
    cols = st.columns(1 + len(result.get("tools", {})))
    errors = sum(i.get("severity") == "error" for i in issues)
    cols[0].metric("Syntax and AST rules", "Passed" if result.get("valid") else f"{errors} blocking",
                   help="Python parser and NEXORA's AST rules (for example eval/exec).")
    for col, (tool, report) in zip(cols[1:], result.get("tools", {}).items()):
        found = sum(i.get("category") == tool for i in issues)
        if report.get("status") != "completed":
            col.metric(tool.capitalize(), "Did not run")
        else:
            col.metric(tool.capitalize(), "No findings" if not found else f"{found} finding(s)")
    if issues:
        st.dataframe(issues, hide_index=True, width="stretch")
    else:
        st.success("No findings from the parser, AST rules, Ruff or Bandit.")
    with st.expander("Raw analysis result"):
        st.json(result)
