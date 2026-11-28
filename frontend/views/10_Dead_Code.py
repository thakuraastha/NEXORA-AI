"""Evidence-first dead-code review with explicit approval for saved-project edits."""

import csv
import io
import json
import streamlit as st
from client import setup, api, authorized, need_admin


def render():
    embedded_project = st.session_state.get("review.embedded.project")
    # Set by the GitHub workspace page to review one connected repository.
    embedded_connection = st.session_state.get("review.embedded.connection")
    if not (embedded_project or embedded_connection):
        setup("Dead-code management")
    st.markdown(
        '<div class="hero"><span class="pill"><span class="dot"></span> STATIC ANALYSIS · PYTHON</span><h2>Code health.<br>With evidence.</h2><p>Explore potentially unused symbols, trace their relationships, and review a precise removal proposal. Every conclusion is bounded by the source we can see.</p></div>',
        unsafe_allow_html=True,
    )
    if not st.session_state.get("admin_token", "").strip():
        need_admin()
        st.info("Connect your workspace token in the sidebar to scan private source and browse shared review history.")
        return

    with st.expander("New source scan", expanded=True):
        left, right = st.columns([1.3, 1])
        with left:
            mode_label = st.selectbox(
                "Source",
                ["NEXORA directory", "Saved generated project", "Upload Python files", "Configured GitHub repository"],
                index=3 if embedded_connection else 1 if embedded_project else 0,
            )
            mode = {
                "NEXORA directory": "workspace",
                "Saved generated project": "project",
                "Upload Python files": "upload",
                "Configured GitHub repository": "github",
            }[mode_label]
            config = {"mode": mode}
            valid = True
            if mode == "workspace":
                config["directory"] = st.text_input("Directory inside NEXORA", "backend")
                st.caption(
                    "Workspace access stays inside NEXORA. Dependencies, build output, runtime data and version-control folders are excluded."
                )
            elif mode == "project":
                projects = api("GET", "/api/projects") or []
                choices = {p["id"]: p["name"] for p in projects if p.get("files")}
                config["project_id"] = st.selectbox(
                    "Saved project",
                    list(choices),
                    index=list(choices).index(embedded_project) if embedded_project in choices else 0,
                    format_func=lambda value: choices[value],
                    placeholder="No generated source",
                )
                valid = bool(choices)
            elif mode == "upload":
                config["label"] = st.text_input("Source collection name", "uploaded-source")
                uploads = st.file_uploader("Python source files", type=["py"], accept_multiple_files=True)
                config["files"] = {}
                try:
                    for file in uploads or []:
                        if file.name in config["files"]:
                            raise ValueError("Duplicate file names; upload a uniquely named collection")
                        config["files"][file.name] = file.getvalue().decode("utf-8")
                except (UnicodeError, ValueError) as exc:
                    st.error(str(exc))
                    valid = False
                valid = valid and bool(config["files"])
            else:
                repositories = api("GET", "/api/repositories/connections") or []
                names = {item["id"]: item for item in repositories}
                options = [None, *names]
                target = st.selectbox(
                    "Repository connection for scan",
                    options,
                    index=options.index(embedded_connection) if embedded_connection in options else 0,
                    format_func=lambda value: (
                        names[value]["repository"] if value else "Workspace-configured repository"
                    ),
                )
                config["connection_id"] = target
                config["branch"] = st.text_input(
                    "Configured repository branch", names[target]["default_branch"] if target else "main"
                )
                st.caption(
                    "The selected verified GitHub connection is used for this private source scan. Existing backend credentials are used privately; the temporary clone is removed after analysis."
                )
        with right:
            config["include_tests"] = st.checkbox("Include tests as entry points", value=False)
            config["public_api"] = st.checkbox("Protect public functions as external entry points", value=False)
            st.caption(
                "Enable public API protection for libraries. Without it, public symbols may appear as candidates with explicit external-use uncertainty."
            )
            roots = st.text_area(
                "Additional entry points",
                "",
                placeholder="backend.main.startup\npackage.api.public_function",
                height=90,
            )
            ignores = st.text_area("Ignore patterns", "", placeholder="**/generated/*\n**/migrations/*", height=75)
            config["entry_points"] = [v.strip() for v in roots.splitlines() if v.strip()]
            config["ignore"] = [v.strip() for v in ignores.splitlines() if v.strip()]
        if st.button("Start static scan", type="primary", disabled=not (valid and authorized())):
            response = api("POST", "/api/dead-code/scans", json=config)
            if response:
                st.query_params["scan_id"] = response["scan_id"]
                st.session_state["dc.scan"] = response["scan_id"]
                if embedded_project:
                    st.session_state[f"dc.scan.project.{embedded_project}"] = response["scan_id"]
                if embedded_connection:
                    st.session_state[f"dc.scan.connection.{embedded_connection}"] = response["scan_id"]
                st.session_state.pop("dc.loaded", None)
                st.rerun()

    st.subheader("Scan history")
    scans = api("GET", "/api/dead-code/scans")
    if not scans:
        st.info("No scans yet. Start a scan to build a source snapshot and its evidence graph.")
        return
    if embedded_project:
        scans = [scan for scan in scans if scan["configuration"].get("project_id") == embedded_project]
    if embedded_connection:
        scans = [scan for scan in scans if scan["configuration"].get("connection_id") == embedded_connection]
    if not scans:
        st.info(
            "No scan for this repository yet. Start a scan above."
            if embedded_connection
            else "No scan for this project yet. Start a saved-project scan above."
        )
        return
    by_id = {scan["id"]: scan for scan in scans}
    parameter = st.query_params.get("scan_id")
    selected = st.selectbox(
        "Source snapshot",
        list(by_id),
        index=list(by_id).index(parameter) if parameter in by_id else 0,
        format_func=lambda value: (
            f"{by_id[value]['created_at'][:19]} · {by_id[value]['configuration']['mode']} · {by_id[value]['status']} · {value[:8]}"
        ),
        key=f"dc.scan.connection.{embedded_connection}"
        if embedded_connection
        else f"dc.scan.project.{embedded_project}"
        if embedded_project
        else "dc.scan",
    )
    st.query_params["scan_id"] = selected
    scan = api("GET", f"/api/dead-code/scans/{selected}")
    if not scan:
        return
    st.caption("Analysis version: " + scan.get("analyzer_version", "not recorded") + " · " + scan["source_key"])
    if scan["status"] in {"queued", "running"}:

        @st.fragment(run_every="2s")
        def poll():
            current = api("GET", f"/api/dead-code/scans/{selected}")
            if current:
                st.info(current["status"].title() + " · " + json.dumps(current["progress"]))
                if current["status"] not in {"queued", "running"}:
                    st.rerun()
            if st.button("Cancel scan", disabled=not authorized()):
                api("POST", f"/api/dead-code/scans/{selected}/cancel")
                st.rerun()

        poll()
        return
    if scan["status"] in {"failed", "interrupted", "cancelled"}:
        st.warning(scan["status"].title() + ": " + (scan["error"] or "No complete conclusions are available."))
        return
    if scan["status"] == "partial":
        st.warning("Incomplete scan. Failed/skipped files may contain callers; absence is not proof of removal.")
    if scan.get("coverage"):
        coverage = scan["coverage"]
        st.caption(
            f"Verified scan coverage: {coverage['parsed_files']} Python files · {coverage['symbols']} symbols · {coverage['relationships']} relationships · {coverage['entry_points']} entry points · {coverage['unresolved']} unresolved references"
        )
    if embedded_project:
        current_project = api("GET", f"/api/projects/{embedded_project}")
        if current_project and scan["provenance"].get("content_hash") != current_project["content_hash"]:
            st.warning(
                "This snapshot is historical or predates full-version binding. Start a fresh project scan before acting on these findings."
            )
    metrics = st.columns(5)
    for col, (key, label) in zip(
        metrics,
        [
            ("detected_candidates", "Candidates"),
            ("confirmed_unused", "Confirmed unused"),
            ("suppressed", "Suppressed"),
            ("patches", "Proposals"),
            ("verified_resolutions", "Verified resolutions"),
        ],
    ):
        col.metric(label, scan["summary"][key])
    items = api("GET", f"/api/dead-code/scans/{selected}/findings") or []
    findings_tab, graph_tab, history_tab = st.tabs(["Candidates & review", "Graph & limitations", "Compare & export"])
    with findings_tab:
        f1, f2, f3 = st.columns(3)
        chosen_file = f1.selectbox("File", ["All", *sorted({f["symbol"]["file"] for f in items})])
        chosen_status = f2.selectbox(
            "Review status",
            [
                "All",
                "open",
                "under_review",
                "confirmed_unused",
                "false_positive",
                "suppressed",
                "removal_proposed",
                "resolved",
            ],
        )
        confidence = f3.selectbox("Confidence", ["All", "high", "medium", "low"])
        filtered = [
            f
            for f in items
            if (chosen_file == "All" or f["symbol"]["file"] == chosen_file)
            and (chosen_status == "All" or f["review_status"] == chosen_status)
            and (confidence == "All" or f["confidence"] == confidence)
        ]
        st.caption("Language: Python · confidence describes detection evidence; status records human review.")
        st.dataframe(
            [
                {
                    "symbol": f["symbol"]["qualified_name"],
                    "file": f["symbol"]["file"],
                    "line": f["symbol"]["start_line"],
                    "confidence": f["confidence"],
                    "class": f.get("classification")
                    or {"high": "confirmed_unused_candidate", "medium": "potentially_unused"}.get(
                        f["confidence"], "dynamic_or_uncertain"
                    ),
                    "status": f["review_status"],
                    "owner": f["owner"],
                }
                for f in filtered
            ],
            hide_index=True,
            width="stretch",
        )
        if filtered:
            selection = {f["id"]: f for f in filtered}
            identifier = st.selectbox(
                "Inspect candidate",
                list(selection),
                format_func=lambda key: selection[key]["symbol"]["qualified_name"],
                key=f"dc.finding.{selected}",
            )
            finding = selection[identifier]
            symbol = finding["symbol"]
            code, review_col = st.columns([1.3, 1])
            with code:
                snapshot = api("GET", f"/api/dead-code/scans/{selected}/source", params={"file": symbol["file"]})
                st.caption(
                    f"{symbol['file']} · lines {symbol['start_line']}–{symbol['end_line']} · {symbol['identity']}"
                )
                if snapshot:
                    st.code(snapshot["source"], language="python", line_numbers=True)
                with st.expander("Evidence and known callers", expanded=True):
                    st.write(finding["explanation"])
                    for evidence in finding["evidence"]:
                        st.write("• " + evidence)
                    st.write("Known callers/references:", finding["callers"])
                    if finding["recursive_group"]:
                        st.write("Unreachable recursive group:", finding["recursive_group"])
                    st.caption(finding["confidence"].upper() + ": " + finding["confidence_reason"])
                    for limitation in finding["limitations"]:
                        st.warning(limitation)
            with review_col:
                st.subheader("Review this candidate")
                statuses = [
                    "open",
                    "under_review",
                    "confirmed_unused",
                    "false_positive",
                    "suppressed",
                    "removal_proposed",
                    "resolved",
                ]
                status = st.selectbox(
                    "Set review status",
                    statuses,
                    index=statuses.index(finding["review_status"]),
                    key=f"dc.status.{identifier}",
                )
                note = st.text_area("Review note / suppression reason", key=f"dc.note.{identifier}", max_chars=4000)
                owner = st.text_input("Workspace owner (optional)", finding["owner"], key=f"dc.owner.{identifier}")
                st.caption(
                    "Suppression requires a reason. Reopen with Open. Resolved here is a manual declaration and does not edit source."
                )
                if st.button("Save review", disabled=not (authorized() and len(note.strip()) >= 5)):
                    response = api(
                        "POST",
                        f"/api/dead-code/findings/{identifier}/review",
                        json={"status": status, "reason": note, "owner": owner},
                    )
                    if response:
                        st.rerun()
                with st.expander("Review audit trail"):
                    events = api("GET", f"/api/dead-code/findings/{identifier}/history")
                    if events is not None:
                        st.dataframe(events, hide_index=True)
            st.divider()
            st.subheader("Removal proposals")
            eligible = {f["id"]: f for f in items if f["review_status"] in {"confirmed_unused", "removal_proposed"}}
            bundle = st.multiselect(
                "Confirmed candidates to include",
                list(eligible),
                format_func=lambda key: eligible[key]["symbol"]["qualified_name"],
            )
            st.caption(
                "Review the deterministic diff, then explicitly approve it into the saved project. Revalidate and publish the approved source through a GitHub pull request. Overlapping removals are rejected."
            )
            if st.button("Propose removal bundle", disabled=not (authorized() and bundle)):
                patch = api("POST", f"/api/dead-code/scans/{selected}/patches", json={"finding_ids": bundle})
                if patch:
                    st.session_state["dc.patch"] = patch["id"]
                    st.rerun()
        else:
            st.info(
                "No candidates match these filters. Check entry-point policy and scan limitations before drawing conclusions."
            )
        patch_id = st.session_state.get("dc.patch")
        if patch_id:
            patch = api("GET", f"/api/dead-code/patches/{patch_id}")
            if patch and patch["scan_id"] == selected:
                st.code(patch["diff"], language="diff")
                if st.button("Check source version and static validation", disabled=not authorized()):
                    response = api("POST", f"/api/dead-code/patches/{patch_id}/validate")
                    if response:
                        patch = response
                st.write("Proposal state:", patch["validation"]["state"])
                st.json(patch["validation"])
                st.warning(
                    "Applicability and parsing do not establish behavior. Targeted tests are recorded as unavailable until run in an approved isolated environment."
                )
                if scan["configuration"]["mode"] == "project":
                    from client import activate_project

                    current_project = api("GET", f"/api/projects/{scan['configuration']['project_id']}")
                    consent = st.checkbox(
                        "I approve applying this exact removal diff to the saved project", key="dc.approve." + patch_id
                    )
                    st.caption(
                        "Applying invalidates previous source approval and runtime checks. Review the new version, validate it, then explicitly publish to GitHub. The default branch is never modified automatically."
                    )
                    if st.button(
                        "Apply developer-approved removal", disabled=not (authorized() and consent and current_project)
                    ):
                        response = api(
                            "POST",
                            f"/api/dead-code/patches/{patch_id}/apply",
                            json={
                                "approved": True,
                                "content_hash": current_project["content_hash"],
                                "patch_hash": __import__("hashlib").sha256(patch["diff"].encode()).hexdigest(),
                            },
                        )
                        if response:
                            activate_project(response["project_id"])
                            st.session_state.pop("generated", None)
                            st.session_state.pop("dc.patch", None)
                            st.rerun()
                elif scan["configuration"]["mode"] == "github":
                    consent = st.checkbox(
                        "I approve publishing this exact removal diff to a new GitHub pull request; behavior still needs CI verification",
                        key="dc.remote.approve." + patch_id,
                    )
                    if st.button(
                        "Publish approved removal as a pull request",
                        disabled=not (authorized() and consent and scan["configuration"].get("connection_id")),
                    ):
                        result = api(
                            "POST",
                            f"/api/dead-code/patches/{patch_id}/publish",
                            json={
                                "approved": True,
                                "patch_hash": __import__("hashlib").sha256(patch["diff"].encode()).hexdigest(),
                            },
                            timeout=120,
                        )
                        if result:
                            st.session_state["dc.remote.result." + patch_id] = result
                    remote = st.session_state.get("dc.remote.result." + patch_id)
                    if remote and remote.get("pull_request_url"):
                        st.link_button("Review unused-code removal pull request", remote["pull_request_url"])
                    st.caption(
                        "A named repository connection is required. Publishing opens a PR; it never merges or deploys automatically."
                    )
                st.download_button(
                    "Download proposed patch",
                    patch["diff"],
                    file_name=f"nexora-removal-{patch_id[:8]}.patch",
                    mime="text/plain",
                )
    with graph_tab:
        graph_key = "dc.graph." + selected
        if graph_key not in st.session_state:
            value = api("GET", f"/api/dead-code/scans/{selected}/graph")
            if value is not None:
                st.session_state[graph_key] = value
        graph = st.session_state.get(graph_key)
        if graph:
            st.write(
                f"{len(graph['nodes'])} symbols · {len(graph['edges'])} confirmed relationships · {len(graph['unresolved'])} unresolved calls/registrations"
            )
            st.caption(
                "Containment and import edges do not make every contained function reachable. Public API protection, framework roots and configured entry points are explicit scan policies."
            )
            st.json(
                {
                    "timing": graph["timing"],
                    "entry_points": graph["roots"],
                    "limitations": graph["limitations"],
                    "failed_files": graph["failed_files"],
                }
            )
            with st.expander("Unresolved relationships"):
                st.dataframe(graph["unresolved"], hide_index=True)
            st.download_button(
                "Download full directed graph",
                json.dumps(graph, indent=2),
                file_name="nexora-code-graph.json",
                mime="application/json",
            )
    with history_tab:
        compatible = {
            key: value for key, value in by_id.items() if key != selected and value["source_key"] == scan["source_key"]
        }
        if compatible:
            before = st.selectbox(
                "Compare with earlier snapshot",
                list(compatible),
                format_func=lambda key: compatible[key]["created_at"][:19] + " · " + key[:8],
            )
            if st.button("Compare source scans"):
                response = api("GET", "/api/dead-code/compare", params={"before": before, "after": selected})
                if response:
                    st.json(response)
        st.caption("Scan history is stored in SQLite. Not redetected is separate from verified resolution.")
        st.json(scan)
        st.download_button(
            "Export findings JSON",
            json.dumps({"scan": scan, "findings": items}, indent=2, default=str),
            file_name=f"nexora-findings-{selected[:8]}.json",
            mime="application/json",
        )
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(["finding_id", "file", "symbol", "confidence", "status"])
        for finding in items:
            values = [
                finding["id"],
                finding["symbol"]["file"],
                finding["symbol"]["qualified_name"],
                finding["confidence"],
                finding["review_status"],
            ]
            writer.writerow(
                ["'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value for value in values]
            )
        st.download_button(
            "Export findings CSV", stream.getvalue(), file_name=f"nexora-findings-{selected[:8]}.csv", mime="text/csv"
        )


render()
