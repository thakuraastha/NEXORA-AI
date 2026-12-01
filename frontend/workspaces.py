"""Compact evidence workspaces backed by existing APIs; no simulated operations."""
import streamlit as st
from client import setup, api, authorized, project_flow, cached_get
import status


def operator():
    if not authorized("operator"):
        st.info("Operator access is required to retrieve this workspace. Check Workspace Access in the sidebar.")
        return False
    return True


def evidence(path, key, label="Refresh evidence"):
    if st.button(label, key="refresh." + key):
        from client import invalidate
        invalidate(key)
    return cached_get(key, path)


def pipelines():
    setup("Pipelines")
    st.caption("CI builds, tests and scans code. Delivery prepares an exact image for approval. Production rollout is a separate action in Releases.")
    active = project_flow(2)
    rows = evidence("/api/pipelines", "pipelines.list")
    if rows is None:
        return
    if not rows:
        st.info("No workflow runs returned.")
    for row in rows[:20]:
        state = row.get('conclusion') or row['status']
        with st.expander(f"{row['workflow']} · {row['run_id']} · {status.label(state)}", icon=status.icon(state)):
            status.show(state)
            st.caption(f"Commit {row['commit_sha']} · branch {row.get('branch', 'Unavailable')}")
            st.link_button("Open workflow, logs and artifacts", row['url'])
            if st.button("Load job evidence", key=f"pipeline.jobs.{row['run_id']}"):
                st.session_state[f"pipeline.detail.{row['run_id']}"] = api("GET", f"/api/pipelines/{row['run_id']}")
            detail = st.session_state.get(f"pipeline.detail.{row['run_id']}")
            if detail:
                st.json(detail)
    if st.button("Dispatch CI", disabled=not authorized()):
        result = api("POST", "/api/pipelines/trigger", json={"project_id": active['id']} if active else {})
        if result:
            st.success("Workflow dispatch accepted. Inspect its eventual job results.")
    st.page_link("views/4_CI_CD.py", label="Review delivery approvals and release history")
    st.page_link("views/7_AI_Diagnostics.py", label="Diagnose a failed build using its actual log")


def security(vulnerabilities=False):
    """Two pages, two jobs: Security scans = code findings and CI scan evidence; Vulnerabilities = image CVEs."""
    setup("Vulnerabilities" if vulnerabilities else "Security scans")
    if vulnerabilities:
        st.caption("Container image CVEs from Trivy scans, per image digest. Code findings and CI scan runs are on Security scans.")
        scan_history()
        st.caption("CVE severity, fixed versions and image digests are in the actual Trivy JSON artifacts and CycloneDX SBOMs of each build. Unretrieved findings are not shown as zero vulnerabilities.")
        st.page_link("views/20_Security.py", label="Code findings and CI security runs")
        return
    st.caption("Findings apply to a source hash or a scanned image. A green startup check does not prove a clean security scan.")
    active = project_flow(1)
    if active:
        record = api("GET", f"/api/projects/{active['id']}/review")
        if record:
            severity = st.multiselect("Finding severity", ['error', 'warning', 'info'], default=['error', 'warning', 'info'])
            latest = {}
            for review in record.get('reviews', []):
                latest.setdefault(review['path'], review['report'])
            findings = [{"file": path, **issue} for path, report in latest.items() for issue in report.get('issues', []) if issue.get('severity') in severity]
            if findings:
                st.dataframe(findings, hide_index=True, width="stretch")
            else:
                st.info("No saved static findings match this filter. This does not establish the absence of image CVEs or secrets.")
            st.caption("Source " + record['project']['content_hash'])
    st.subheader("CI security evidence")
    rows = cached_get("security.runs", "/api/pipelines")
    if rows:
        by_id = {r['run_id']: r for r in rows[:30]}
        rid = st.selectbox("Workflow run", list(by_id), format_func=lambda r: f"{r} · {status.label(by_id[r].get('conclusion') or by_id[r]['status'])}")
        st.link_button("Open actual Gitleaks, Bandit and Trivy results / artifacts", by_id[rid]['url'])
        if st.button("Retrieve security job results"):
            st.session_state['security.jobs'] = {'run': rid, 'data': api("GET", f"/api/pipelines/{rid}")}
        saved = st.session_state.get('security.jobs')
        if saved and saved['run'] == rid and saved['data']:
            st.json(saved['data'])
    elif rows == []:
        st.info("No CI security runs are recorded.")
    st.page_link("views/21_Vulnerabilities.py", label="Image CVE history and trend")


def scan_history():
    """The CVE trend; hidden until scan summaries are recorded (builds do not post them yet)."""
    if not authorized():
        st.caption("Sign in to read recorded vulnerability scan summaries.")
        return
    scans = cached_get("security.scans", "/api/security/scans?limit=200")
    if not scans:
        st.caption("Each build's Trivy report and CycloneDX SBOM are kept in its Cloud Build log. No scan summaries "
                   "are recorded yet, so no CVE trend is shown.")
        return
    st.subheader("CVE history")
    severities = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"]
    image = st.selectbox("Scanned image", sorted({s['image'] for s in scans}), key="security.scan_image")
    rows = [s for s in scans if s['image'] == image]
    import pandas as pd
    trend = pd.DataFrame([{"scanned_at": pd.to_datetime(s['scanned_at']), **{k: s['counts'].get(k, 0) for k in severities}} for s in rows])
    st.line_chart(trend.sort_values("scanned_at").set_index("scanned_at"))
    st.dataframe([{"scanned_at": s['scanned_at'], "image_digest": s['image_digest'], "source": s['source'],
                   **{k: s['counts'].get(k, 0) for k in severities},
                   "top_findings": ", ".join(f['id'] for f in s['top_findings'])} for s in rows], hide_index=True, width="stretch")
    st.caption(f"{len(scans)} recorded scans shown, newest first. Only the latest 200 scan summaries are kept; counts follow each scan's own severity threshold and unfixed-vulnerability filter.")


def integrations(name, title):
    setup(title)
    if not operator():
        return
    value = evidence('/api/studio/integrations/' + name, 'integration.' + name)
    if value:
        status.show(value['status'], "integration")
        st.caption(value.get('detail', ''))
        if value.get('items'):
            for item in value['items']:
                phase = (item.get('status') or {}).get('phase')
                title = item['name'] + (" · " + status.label(phase) if name == 'rollouts' else "")
                with st.expander(title, expanded=True):
                    if name == 'rollouts':
                        status.show(phase, "controller phase")
                        st.caption((item.get('status') or {}).get('message') or "No controller message recorded.")
                    st.json(item)
        else:
            st.info("No live resources were returned." if value['status'] == 'Connected' else value.get('detail', 'Unavailable'))
        if value.get('files'):
            st.dataframe([{'configuration': p} for p in value['files']], hide_index=True)
        for file in value.get('configuration', []):
            with st.expander(file['path']):
                st.code(file['source'], language='hcl', height=300)
        if value.get('http_status'):
            st.caption('Kubernetes HTTP status: ' + str(value['http_status']))
        reports = value.get('reports')
        if reports:
            st.subheader('Policy results for existing resources')
            if reports.get('totals') is None:
                st.warning('Policy reports unavailable: ' + reports.get('error_type', 'unknown error'))
            else:
                cols = st.columns(4)
                for col, key in zip(cols, ['pass', 'fail', 'warn', 'error']):
                    col.metric(key.capitalize(), reports['totals'].get(key, 0))
                st.caption(f"{reports.get('reports', 0)} reports from Kyverno background scanning.")
                if reports.get('violations'):
                    st.dataframe(reports['violations'], hide_index=True)
                else:
                    st.success('No failing, warning or error results.')
    if name == 'rollouts':
        st.caption("The existing Argo Rollouts controller owns its canary resources. NEXORA's application release controller retains ownership of application Deployments; this page does not transfer ownership or promote a canary.")
    if name == 'policies':
        st.caption("Policy availability is read from Kubernetes. Existing AST, Bandit, Gitleaks and Trivy gates remain active independently of Kyverno availability.")


def gitops():
    setup("GitOps")
    if not operator():
        return
    data = evidence('/api/gitops/status', 'gitops.status')
    if data:
        cols = st.columns(3)
        for col, label, key in zip(cols, ['Sync', 'Health', 'Git revision'], ['sync_status', 'health', 'git_revision']):
            col.metric(label, data.get(key) or 'Unavailable')
        st.caption('Compared at: ' + (data.get('compared_at') or 'Unavailable'))
        if data.get('drifted_resources'):
            st.dataframe(data['drifted_resources'], hide_index=True)
        for message in data.get('conditions', []):
            st.text(message)
        st.caption("Argo CD compares its configured application. Sync is controlled by the existing reviewed deployment configuration; no parallel resource owner is introduced here.")


def logs():
    setup("Logs & alerts")
    alerts, traces = st.tabs(['Alertmanager alerts', 'Request traces and logs'])
    with alerts:
        if st.button('Retrieve current alerts'):
            st.session_state['logs.alerts'] = api('GET', '/api/monitoring/alerts')
        data = st.session_state.get('logs.alerts')
        if data is not None:
            if data:
                st.dataframe(data, hide_index=True)
            else:
                st.info('No active alerts returned. This does not verify external notification delivery.')
    with traces:
        st.caption("Request IDs connect UI actions to backend operations. Evidence may include sensitive operational details.")
        if st.button('Load recent slow operations'):
            st.session_state['logs.traces'] = api('GET', '/api/traces')
        rows = st.session_state.get('logs.traces')
        if rows is not None:
            st.dataframe(rows, hide_index=True)
        trace = st.text_input('Request ID', max_chars=32)
        import re
        if st.button('Read correlated evidence', disabled=not re.fullmatch('[a-f0-9]{32}', trace)):
            st.session_state['logs.selected'] = {'id': trace, 'data': api('GET', f'/api/traces/{trace}/logs')}
        selected = st.session_state.get('logs.selected')
        if selected and selected['id'] == trace and selected['data']:
            st.caption(selected['data']['message'])
            st.code('\n'.join(selected['data']['lines']) or 'No matching lines in the available log window', language='text')
        targets = cached_get('logs.targets', '/api/operations/targets')
        if targets and targets.get('logs_url'):
            st.link_button('Explore logs (Cloud Logging)', targets['logs_url'])


def knowledge():
    setup('Knowledge base')
    if not operator():
        return
    data = evidence('/api/studio/knowledge', 'knowledge.files')
    if data:
        st.caption(data['retrieval'])
        st.info(data['index_status'])
        query = st.text_input('Filter runbook files').lower()
        files = [r for r in data['runbooks'] if query in r['name'].lower() or query in r['text'].lower()]
        st.caption(f'{len(files)} matching runbooks')
        for row in files:
            with st.expander(row['name']):
                st.code(row['text'], language='markdown', height=300)
        st.page_link('views/7_AI_Diagnostics.py', label='Retrieve cited runbooks for a failure')
        st.page_link('views/12_Incident_Memory.py', label='Search historical incident memory')


def research_results():
    """Recorded chaos and research-baseline results, as measured (docs/research/results.json)."""
    import json
    import statistics

    data = cached_get('benchmarks.research', '/api/research/results')
    if not data or data.get('status') != 'recorded' or not data.get('reports'):
        st.info('No chaos or research results are recorded in this release.')
        return
    st.subheader('Chaos experiments and research baselines')
    st.caption(data['environment'])
    rows = {}
    for report in data['reports']:
        rows.setdefault(report['baseline'], []).extend(report['results'])
    table = []
    for baseline in sorted(rows):
        runs = rows[baseline]
        detect = [r['time_to_detect_s'] for r in runs if r.get('time_to_detect_s') is not None]
        recover = [r['time_to_recover_s'] for r in runs if r.get('time_to_recover_s') is not None]
        table.append({'baseline': baseline, 'meaning': data['baselines'].get(baseline, ''), 'experiments': len(runs),
                      'recovered': sum(bool(r.get('recovered')) for r in runs),
                      'correct remediation': sum(bool(r.get('remediation_correct')) for r in runs),
                      'detect median (s)': statistics.median(detect) if detect else None,
                      'recover median (s)': statistics.median(recover) if recover else None})
    table.append({'baseline': 'A', 'meaning': data['baselines']['A'], 'experiments': 0})
    st.dataframe(table, hide_index=True, width='stretch')
    for caveat in data['caveats']:
        st.caption(caveat)
    for report in data['reports']:
        summary = report.get('summary') or {}
        with st.expander(f"{report['report']} · baseline {report['baseline']} · {len(report['results'])} runs · "
                         f"recovered {summary.get('recovered', 0)}"):
            st.caption(f"{report.get('started_at', '')} to {report.get('finished_at', '')} · faults {', '.join(report.get('faults') or [])}")
            st.dataframe(report['results'], hide_index=True, width='stretch')
    st.download_button('Download recorded results', json.dumps(data, indent=1), file_name='nexora-research-results.json',
                       mime='application/json')


def benchmarks():
    setup('Benchmarks')
    research_results()
    st.subheader('Controller ablation')
    data = evidence('/api/experiments/latest', 'benchmarks.latest', 'Load observed experiment evidence')
    if data:
        if data.get('status') == 'observed':
            st.caption(f"Run {data['run_id']} · isolated namespace {data['namespace']}")
            st.dataframe(data['table'], hide_index=True)
            st.json(data.get('definitions', {}))
            import json
            st.download_button('Download observed results', json.dumps(data, indent=2), file_name='nexora-observed-results.json', mime='application/json')
        else:
            st.caption('No controller ablation run is recorded; scripts/run_ablations.py produces one in the '
                       'dedicated nexora-ablation namespace.')
    st.caption('Model coding benchmarks (scripts/benchmark_models.py) and controller rollout trials '
               '(scripts/measure_rollout_trials.py) are recorded only as local files; no API serves them, so they are '
               'not shown here rather than shown as estimates.')
    st.caption('No draft or estimated research values are presented as measured outcomes. Recovery timings from live operational events remain in Watchdog.')
    st.page_link('views/14_Operations.py', label='Inspect observed MTTD and MTTR')


def models():
    setup('AI models')
    data = evidence('/api/models', 'models', 'Refresh model availability')
    if data:
        st.metric('Ollama', 'Connected' if data.get('connected') else 'Unavailable')
        for model in data.get('models', []):
            with st.expander(model['name'], expanded=True):
                st.caption(model.get('reason', 'No catalog rationale available for this installed model.'))
                st.json(model)
        if not data.get('models'):
            st.info(data.get('message', 'No installed models returned.'))
        st.page_link('views/2_AI_Generator.py', label='Select a model or manage runtime power in Create app')


def audit():
    setup('Audit logs')
    if operator():
        data = evidence('/api/audit', 'audit.history', 'Retrieve audit history')
        if data is not None:
            st.dataframe(data, hide_index=True)
            if not data:
                st.info('No audit events returned.')


def configuration():
    setup('Configuration')
    if operator():
        data = evidence('/api/studio/configuration', 'configuration.safe')
        if data:
            st.dataframe([{'setting': k, 'value': str(v)} for k, v in data['settings'].items()], hide_index=True)
            st.caption(data['editing'])
            st.caption('Credentials are never returned. Workspace tokens and GitHub tokens remain separate.')
        st.page_link('views/11_GitHub_Workspace.py', label='Manage GitHub connection')
        st.page_link('views/9_Workspace_Operations.py', label='Backups, traces and access guides')


def chaos():
    setup('Chaos engineering')
    st.caption('Controlled faults are limited to the existing isolated chaos lab. This page never injects a fault into a production workload.')
    if operator():
        data = evidence('/api/healing/runs', 'chaos.runs', 'Retrieve lab recovery runs')
        if data is not None:
            st.dataframe([{'id': r.get('id'), 'state': status.label(r.get('status')),
                           **{k: r.get(k) for k in ('namespace', 'deployment', 'detected_at', 'resolved_at')}} for r in data], hide_index=True)
            if not data:
                st.info('No lab recovery runs returned.')
        overview = cached_get('chaos.reliability', '/api/operations/overview')
        figures = (overview or {}).get('reliability') or {}
        if overview is not None:
            st.subheader(f"Recovery outcomes ({figures.get('window_days', 7)} days, recorded)")
            mttr, rate = figures.get('healing_mttr_seconds'), figures.get('healing_success_rate')
            cols = st.columns(3)
            cols[0].metric('Self-healing runs', figures.get('healing_runs', 0))
            cols[1].metric('Healed', 'not measured yet' if rate is None else f"{figures.get('healed', 0)} ({rate:.0%})")
            cols[2].metric('Detection to verified heal', 'not measured yet' if mttr is None else f"{mttr} s")
            if rate is None or mttr is None:
                st.caption('Not measured yet: these figures appear once a lab fault is injected with scripts/chaos_lab.py '
                           'and a self-healing run reaches a verified heal in this window. Nothing is estimated.')
        st.caption('Fault injection remains an explicit operator CLI action using scripts/chaos_lab.py. No unrestricted fault-injection API is exposed.')
        st.page_link('views/13_Self_Healing.py', label='Review exact remediation, validation and approval')
