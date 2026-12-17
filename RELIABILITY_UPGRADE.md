# NEXORA reliability upgrade — 18 November 2026

## Delivered and verified

| Area | Implemented behavior | Evidence / limit |
|---|---|---|
| Latency | API route/method/status histograms and counters; initial API P95 500ms and generation P95 120s targets; model and operation timing | Targets are budgets, not guarantees; long deployment/preflight/legacy generation routes are excluded from the ordinary API latency query |
| Generation | Persistent queued jobs, URL-based resume, polling stages, cancellation, bounded admission, one process-locked local worker, atomic source/result save | A real job returned 202 in ~35ms, inference took ~23s, and its result reopened after refresh and backend restart; cancellation discards results and does not immediately stop active Ollama inference |
| Correlation | Request IDs, propagated traceparent headers, local span storage, correlated logs, request investigation and slow-operation search | Grafana's investigation link preserves time range; local span storage works without a remote collector |
| Monitoring | Twelve summary metrics; 30-minute trends; one batched Prometheus query normally, concurrent isolated fallback on failure | Missing series stay unavailable; failures identify their metric |
| Live platform telemetry | Internal pinned metrics bridge, localhost-only forward, 15s backend push, freshness alert | Prometheus bridge target is up; retained samples are explicitly checked for staleness |
| Alerts | Ten application/platform/headroom/freshness alert rules and running Alertmanager | Rules loaded on the live cluster; external receiver destination/credentials are not configured |
| Grafana | Thirteen panels including API P95/error ratio, generation by model, deployment/recovery timing/outcomes and target lines | Authenticated dashboard API returned 200 with 13 panels |
| Release checks | Registry manifest, trusted CI, API/RBAC, existing health, requested resource headroom, pull-secret references | Live existing image passed preflight; node credentials are ultimately validated by the actual pull |
| Release safety | Rolling strategy and startup probe applied on future approved releases; readiness plus application smoke verification; failure reasons captured before recovery | Existing image passed the read-only Kubernetes Service `/health` smoke check |
| Interrupted delivery | Durable receipts, status reconciliation without another deployment, UID/resourceVersion/installation/local-lock checks for stale-lock recovery | Regression tests reject duplicate attempts, failed preflight and unhealthy reconciliation |
| Access | Configurable named viewer/developer/operator tokens; existing local administrator compatibility; role check in Workspace access | Named-role enforcement tested; no accounts or identity-provider secrets were invented |
| Audit | Actor, role, operation, resource, result, request ID and time; operator audit view | Local SQL records, not tamper-evident storage |
| Backup | Operator-only online SQLite backup, integrity and SHA check, download, offline restore to a new destination | A live backup restored to a separate database with seven projects and `integrity_check=ok` |
| Project flow | Source/review/PR/merged SHA/CI/release/current-image lineage and next-step navigation | Missing or unavailable evidence remains explicitly unlinked/unknown; no invented success states |
| UI routing | Grouped navigation now initializes for fresh deep links; source moved from automatic `pages` discovery to `views` | Browser checks covered job recovery, source review, trend charts and correlated trace/log inspection |

## Verification

- Full suite with Docker/Kubernetes/GitHub integration flags: **108 passed**.
- After the final trace-view persistence refinement: **34 frontend interaction tests passed**.
- Ruff, AST checks, configured Bandit checks, dependency consistency and Git whitespace checks passed.
- The running sample application remains on its previously tested image. Generated reliability-demo source remains unapproved; no application release was silently promoted.

## Remaining activation and future work

1. **Two replicas:** HPA and disruption-budget manifests are prepared. The node has resource headroom, but the Task Manager uses process-local memory for its tasks. Externalize application state before enabling the minimum-two-replica configuration; capacity alone does not make it safe. The current app remains one replica.
2. **External notifications:** Alertmanager and local alert inspection work. Choose and configure a notification receiver, then verify actual delivery. No messages were sent to unspecified recipients.
3. **Distributed observability services:** Local spans/log correlation and working investigation links are implemented. Native OpenTelemetry export, Loki/Tempo ingestion and OIDC/managed secrets remain future integrations. They are not represented as already installed.
4. **Long-term operations:** Backups are local and manually initiated. Off-machine backup storage, automatic retention, scheduled restore drills, a migration framework and a validated PostgreSQL deployment remain future work.
   *Update, 17 December 2026:* off-machine backups, retention and a migration framework now exist. On the Google Cloud VM, `deploy/gcp/backup.sh` runs nightly (`nexora-backup.timer`), copies the SQLite snapshot and the Chroma store to Cloud Storage (objects deleted after 30 days, seven newest local snapshots kept) and restore-tests the uploaded SQLite copy into a scratch file. Schema changes are Alembic revisions in `migrations/`, applied at backend startup after a pre-migration copy (head `0013_job_lifecycle`). Still future work: a restore drill into the cluster (the documented procedure has never been run live) and a validated PostgreSQL deployment.
5. **Advanced rollout architecture:** A rolling release with health/smoke verification and recovery is implemented. Canary traffic routing, GitOps and multi-language generation from the larger pasted roadmap are separate additions.

See `docs/OPERATIONS.md` for exact setup, role configuration, smoke checks and recovery/restore procedures. No paid infrastructure was introduced and the repository remains private.
