"""Compact evidence workspaces backed by existing APIs; no simulated operations."""
import streamlit as st
from client import setup, api, authorized, project_flow, cached_get
import status
import insights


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
    import insights
    builds = insights.fetch("pipelines.cloud_builds", "/api/pipelines/cloud-builds")["value"]
    if builds:
        st.subheader("Cloud Build CI/CD on main")
        st.caption("Tests, lint, AST, Bandit, Gitleaks, image build and scans, then deploy: one result per main commit.")
        st.dataframe([{"result": status.label(b["conclusion"]), "commit": b["commit_sha"][:12], "change": b["message"],
                       "completed": b.get("completed_at"), "build": b.get("url")} for b in builds],
                     hide_index=True, width="stretch",
                     column_config={"build": st.column_config.LinkColumn("build", display_text="Open build")})
    rows = evidence("/api/pipelines", "pipelines.list")
    if rows is None:
        return
    st.subheader("GitHub Actions runs")
    if not rows:
        st.info("No executed GitHub Actions runs in the recent history.")
    for row in rows[:20]:
        state = row.get('conclusion') or row['status']
        with st.expander(f"{row['workflow']} · {row['run_id']} · {status.label(state)}", icon=status.icon(state)):
            status.show(state)
            st.caption(f"Commit {row['commit_sha']} · branch {row.get('branch', 'Unavailable')}")
            if row.get('detail'):
                st.caption(row['detail'])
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
    import insights
    builds = insights.fetch("security.cloud_builds", "/api/pipelines/cloud-builds")["value"]
    if builds:
        st.caption("Every main build runs Gitleaks (secrets), Bandit (Python security), Ruff, AST rules and Trivy (image "
                   "CVEs) before it may deploy; a finding above the policy threshold stops the build.")
        passed = sum(b["conclusion"] == "success" for b in builds)
        cols = st.columns(2)
        cols[0].metric("Security gates passed", f"{passed} of {len(builds)} builds",
                       delta="All clean" if passed == len(builds) else f"{len(builds) - passed} stopped",
                       delta_color="green" if passed == len(builds) else "red", delta_arrow="off")
        cols[1].metric("Latest gated build", builds[0]["commit_sha"][:7], delta=status.label(builds[0]["conclusion"]),
                       delta_color="green" if builds[0]["conclusion"] == "success" else "red", delta_arrow="off")
        st.dataframe([{"result": status.label(b["conclusion"]), "commit": b["commit_sha"][:12], "change": b["message"],
                       "completed": b.get("completed_at"), "scan log": b.get("url")} for b in builds],
                     hide_index=True, width="stretch",
                     column_config={"scan log": st.column_config.LinkColumn("scan log", display_text="Open build log")})
    rows = cached_get("security.runs", "/api/pipelines")
    if rows:
        st.markdown("**GitHub Actions security runs**")
        by_id = {r['run_id']: r for r in rows[:30]}
        rid = st.selectbox("Workflow run", list(by_id), format_func=lambda r: f"{r} · {status.label(by_id[r].get('conclusion') or by_id[r]['status'])}")
        st.link_button("Open actual Gitleaks, Bandit and Trivy results / artifacts", by_id[rid]['url'])
        if st.button("Retrieve security job results"):
            st.session_state['security.jobs'] = {'run': rid, 'data': api("GET", f"/api/pipelines/{rid}")}
        saved = st.session_state.get('security.jobs')
        if saved and saved['run'] == rid and saved['data']:
            st.json(saved['data'])
    elif rows == [] and not builds:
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
    import insights
    if st.button('Refresh alerts and traces', icon=':material/refresh:'):
        from client import invalidate
        invalidate('logs.alerts', 'logs.traces')
    alerts, traces = st.tabs(['Alertmanager alerts', 'Request traces and logs'])
    with alerts:
        fetched = insights.fetch('logs.alerts', '/api/monitoring/alerts')
        data = fetched['value']
        if data is None:
            st.caption('Alerts unavailable: ' + (fetched['error'] or 'no response'))
        else:
            real, heartbeats = insights.split_alerts(data)
            if heartbeats:
                st.caption("Alerting pipeline heartbeat: OK (Prometheus's always-on Watchdog alert is being delivered).")
            if real:
                st.dataframe(real, hide_index=True)
            elif data:
                st.success("No alert is firing or pending.")
            else:
                st.info('No active alerts returned. This does not verify external notification delivery.')
    with traces:
        st.caption("Request IDs connect UI actions to backend operations. Evidence may include sensitive operational details.")
        st.markdown('**Slowest recent operations**')
        rows = insights.fetch('logs.traces', '/api/traces')['value']
        if rows:
            st.dataframe(rows, hide_index=True)
        elif rows == []:
            st.caption('No operations recorded in the recent window.')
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
    """Recorded chaos and research-baseline results, as measured (docs/research/results.json).

    Every figure is computed here from the recorded runs; failures and weak results are stated plainly.
    """
    import json

    import pandas as pd

    from evaluation import by_baseline, by_fault, experiments, findings, median, pct, seconds, share

    data = cached_get('benchmarks.research', '/api/research/results')
    if not data or data.get('status') != 'recorded' or not data.get('reports'):
        st.info('No chaos or research results are recorded in this release.')
        return
    runs = experiments(data)
    if not runs:
        st.info('The recorded reports contain no experiment runs, so nothing is computed.')
        return
    meaning = data.get('baselines') or {}
    groups = by_baseline(data)
    st.subheader('Chaos experiments and research baselines')
    st.caption(data.get('environment', ''))

    total = len(runs)
    complete = groups.get('E')
    # The headline is complete NEXORA (baseline E). The other baselines are ablations and a control
    # (B: Kubernetes only, self-healing off), compared in the table below; mixing a control into
    # NEXORA's own recovery rate would measure the control, not NEXORA.
    head = complete or {'runs': 0, 'recovered': 0, 'remediation_correct': 0}
    cols = st.columns(5)
    cols[0].metric('Experiments recorded', total, help='All runs in every recorded report, baselines ' +
                   ', '.join(map(str, groups)) + f"; complete NEXORA (E): {head['runs']}.")
    cols[1].metric('Recovered (complete NEXORA)', share(head['recovered'], head['runs']),
                   help='Baseline E runs whose workload recovered within the window. Baselines are compared below.')
    cols[2].metric('Correct remediation (complete NEXORA)', pct(head['remediation_correct'], head['runs']),
                   help=share(head['remediation_correct'], head['runs']) + ' baseline E runs; a run that recorded '
                   'no remediation counts as not correct.')
    cols[3].metric('Median time to detect (complete NEXORA)',
                   seconds(median(complete['detect'])) if complete else 'not measured',
                   help=f"Baseline E, n={len(complete['detect'])} runs with a detection time." if complete else None)
    cols[4].metric('Median time to recover (complete NEXORA)',
                   seconds(median(complete['recover'])) if complete else 'not measured',
                   help=f"Baseline E, n={len(complete['recover'])} runs with a recovery time." if complete else None)
    st.caption('Percentages are exact counts truncated to one decimal (never rounded up); medians are exact.')

    st.markdown('#### Key findings')
    st.markdown('\n'.join('- ' + sentence for sentence in findings(data)))
    st.caption('Generated from the recorded runs each time this page loads; no sentence carries a fixed number.')

    st.markdown('#### Recovery by configuration')
    label = {b: f"{b} · {meaning.get(b, '')} (n={t['runs']})" for b, t in groups.items()}
    st.bar_chart(pd.DataFrame({'configuration': [label[b] for b in groups],
                               'recovered (% of runs)': [100 * t['recovered'] / t['runs'] for t in groups.values()]}),
                 x='configuration', y='recovered (% of runs)', horizontal=True, sort=False)
    table = [{'baseline': b, 'meaning': meaning.get(b, ''), 'experiments': t['runs'], 'detected': t['detected'],
              'recovered': t['recovered'], 'recovery rate': share(t['recovered'], t['runs']),
              'correct remediation': t['remediation_correct']} for b, t in groups.items()]
    for b in sorted(set(meaning) - set(groups)):
        table.append({'baseline': b, 'meaning': meaning[b], 'experiments': 0, 'detected': None, 'recovered': None,
                      'recovery rate': 'not measured', 'correct remediation': None})
    st.dataframe(table, hide_index=True, width='stretch')

    st.markdown('#### Time to detect and recover')
    timing = pd.DataFrame({
        'configuration': [f"{b} (detect n={len(t['detect'])}, recover n={len(t['recover'])})" for b, t in groups.items()],
        'median time to detect (s)': [median(t['detect']) for t in groups.values()],
        'median time to recover (s)': [median(t['recover']) for t in groups.values()]})
    st.bar_chart(timing, x='configuration', y=['median time to detect (s)', 'median time to recover (s)'],
                 stack=False, sort=False, y_label='seconds')
    missing = [b for b, t in groups.items() if not t['recover']]
    if missing:
        st.caption(f"No recovery time is recorded for baseline {', '.join(missing)}: no run recovered, so there is "
                   'no bar rather than a zero.')
    faults = by_fault(data, 'E')
    if faults:
        st.markdown('**Complete NEXORA (baseline E) by fault type**')
        st.bar_chart(pd.DataFrame({'fault': list(faults),
                                   'median time to detect (s)': [median(t['detect']) for t in faults.values()],
                                   'median time to recover (s)': [median(t['recover']) for t in faults.values()]}),
                     x='fault', y=['median time to detect (s)', 'median time to recover (s)'], stack=False,
                     y_label='seconds')
        st.dataframe([{'fault': f, 'runs': t['runs'], 'recovered': share(t['recovered'], t['runs']),
                       'detect min (s)': min(t['detect'], default=None), 'detect median (s)': median(t['detect']),
                       'detect max (s)': max(t['detect'], default=None),
                       'recover min (s)': min(t['recover'], default=None), 'recover median (s)': median(t['recover']),
                       'recover max (s)': max(t['recover'], default=None),
                       'diagnosis named cause': share(t['named_cause'], t['runs'])} for f, t in faults.items()],
                     hide_index=True, width='stretch')

    st.markdown('#### Diagnosis quality')
    st.bar_chart(pd.DataFrame({'configuration': [label[b] for b in groups],
                               'diagnosis named the cause (% of runs)': [100 * t['named_cause'] / t['runs']
                                                                          for t in groups.values()],
                               'graded confirmed (% of runs)': [100 * t['confirmed'] / t['runs']
                                                                for t in groups.values()]}),
                 x='configuration', y=['diagnosis named the cause (% of runs)', 'graded confirmed (% of runs)'],
                 stack=False, horizontal=True, sort=False)
    sources = sorted({s for t in groups.values() for s in t['sources']})
    st.dataframe([{'baseline': b, 'runs': t['runs'], 'diagnosis recorded': t['diagnosed'],
                   'named the cause': share(t['named_cause'], t['runs']),
                   'graded confirmed': share(t['confirmed'], t['runs']),
                   **{'headline source: ' + s: t['sources'].get(s, 0) for s in sources}} for b, t in groups.items()],
                 hide_index=True, width='stretch')
    st.caption('Headline source records whether the diagnosis headline came from the model or from a measurement; '
               'older reports did not record it ("not recorded"). Runs with no recorded diagnosis count as not '
               'naming the cause.')

    st.markdown('#### Caveats')
    for caveat in data.get('caveats') or []:
        st.caption(caveat)
    for report in data['reports']:
        results = report.get('results') or []
        done = sum(r.get('recovered') is True for r in results)
        with st.expander(f"{report['report']} · baseline {report['baseline']} · {len(results)} runs · "
                         f"recovered {done} of {len(results)}"):
            st.caption(f"{report.get('started_at', '')} to {report.get('finished_at', '')} · faults "
                       f"{', '.join(report.get('faults') or [])}")
            st.dataframe(results, hide_index=True, width='stretch')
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


def chaos_runs(runs):
    """Outcomes of recorded self-healing runs, computed from the API rows (status, plan, timestamps)."""
    from collections import Counter

    import pandas as pd

    from evaluation import heal_seconds, median, moment, share


    figures = insights.healing_figures(runs)
    durations = heal_seconds(runs)
    cols = st.columns(4)
    cols[0].metric('Self-healing runs', len(runs), help=f"{figures['decided']} reached a healing decision; "
                   f"{figures['not_decided']} were superseded, cleared on their own, research baselines or in progress.")
    cols[1].metric(f"Healed, last {figures['recent']} decided runs", share(figures['recent_healed'], figures['recent']),
                   help='The newest decided runs: how the current self-healing performs.')
    cols[2].metric('Healed, all decided runs', share(figures['healed'], figures['decided']),
                   help='Every decided run returned, including earlier failures: a run that did not heal counts as '
                        'not healed, whatever stage it stopped at.')
    cols[3].metric('Median detection to verified heal',
                   'not measured' if not durations else insights.duration(median(durations)),
                   help=f"From detected_at to resolved_at of the {len(durations)} healed runs that recorded both.")
    st.caption(f"Computed from the {len(runs)} most recent runs the API returned (it returns at most 100).")

    def outcome(run):
        return status.STATES[status.resolve(run.get('status'))][0]

    st.markdown('#### Outcomes')
    names = [name for name, *_ in status.STATES.values()]
    counts = {name: sum(outcome(r) == name for r in runs) for name in names}
    st.bar_chart(pd.DataFrame({'outcome': [n for n in names if counts[n]], 'runs': [c for c in counts.values() if c]}),
                 x='outcome', y='runs', sort=False)
    raw = Counter(status.label(r.get('status')) for r in runs)
    st.dataframe([{'state': k, 'runs': v} for k, v in raw.most_common()], hide_index=True)

    kinds = {}
    for r in runs:
        kinds.setdefault((r.get('plan') or {}).get('kind') or 'no plan recorded', []).append(r)
    st.markdown('#### Remediation kind')
    st.bar_chart(pd.DataFrame({'remediation kind': list(kinds), 'runs': [len(v) for v in kinds.values()]}),
                 x='remediation kind', y='runs')
    st.dataframe([{'remediation kind': k, 'runs': len(v),
                   'healed': share(sum(r.get('status') == 'healed' for r in v), len(v))} for k, v in kinds.items()],
                 hide_index=True)

    st.markdown('#### Runs per alert, by outcome')
    alerts = sorted({r.get('alert') or 'no alert name recorded' for r in runs})
    used = [n for n in names if counts[n]]
    st.bar_chart(pd.DataFrame([{'alert': a, **{n: sum((r.get('alert') or 'no alert name recorded') == a
                                                       and outcome(r) == n for r in runs) for n in used}}
                               for a in alerts]), x='alert', y=used, y_label='runs')

    days = [moment(r.get('detected_at')).date() for r in runs if r.get('detected_at')]
    if days:
        st.markdown('#### Runs per day (detected, UTC)')
        span = pd.date_range(min(days), max(days), freq='D').date
        st.line_chart(pd.DataFrame({'day': pd.to_datetime(span), 'self-healing runs': [days.count(d) for d in span]}),
                      x='day', y='self-healing runs')
        if len(days) < len(runs):
            st.caption(f"{len(runs) - len(days)} runs recorded no detection time and are not on the timeline.")

    st.markdown('#### Recorded runs')
    st.dataframe([{'id': r.get('id'), 'state': status.label(r.get('status')), 'alert': r.get('alert'),
                   'remediation kind': (r.get('plan') or {}).get('kind'), 'research baseline': r.get('research_baseline'),
                   **{k: r.get(k) for k in ('namespace', 'deployment', 'detected_at', 'resolved_at')}} for r in runs],
                 hide_index=True)


def chaos():
    from evaluation import share

    setup('Chaos engineering')
    st.caption('Controlled faults are limited to the existing isolated chaos lab. This page never injects a fault into a production workload.')
    if operator():
        data = evidence('/api/healing/runs', 'chaos.runs', 'Retrieve lab recovery runs')
        if data is not None:
            if data:
                chaos_runs(data)
            else:
                st.info('No lab recovery runs returned.')
        overview = cached_get('chaos.reliability', '/api/operations/overview')
        figures = (overview or {}).get('reliability') or {}
        if overview is not None:
            st.subheader(f"Recovery outcomes ({figures.get('window_days', 7)} days, recorded)")
            mttr, rate = figures.get('healing_mttr_seconds'), figures.get('healing_success_rate')
            cols = st.columns(3)
            cols[0].metric('Decided self-healing runs in window', figures.get('healing_runs', 0))
            cols[1].metric('Healed in window', 'not measured yet' if rate is None else
                           share(figures.get('healed', 0), figures.get('healing_runs', 0)))
            cols[2].metric('Mean detection to verified heal', 'not measured yet' if mttr is None else insights.duration(mttr),
                           help='The backend reports this mean in whole seconds.')
            if rate is None or mttr is None:
                st.caption('Not measured yet: these figures appear once a lab fault is injected with scripts/chaos_lab.py '
                           'and a self-healing run reaches a verified heal in this window. Nothing is estimated.')
        st.caption('Fault injection remains an explicit operator CLI action using scripts/chaos_lab.py. No unrestricted fault-injection API is exposed.')
        st.page_link('views/13_Self_Healing.py', label='Review exact remediation, validation and approval')
