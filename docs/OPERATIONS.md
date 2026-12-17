# Historical operations notes

For the active Kubernetes installation, use [Run and troubleshooting guide](RUN_AND_TROUBLESHOOTING.md). The notes below describe earlier setups and are retained as historical observations. Their native-runtime and host-database commands are not current startup or PVC restore instructions.

## Initial service targets

Use API P95 <= 500ms for ordinary API reads/queued job submissions, generation P95 <= 120s, application HTTP P95 <= 500ms, and sustained 5xx ratio <= 5%. These are initial targets, not measured guarantees. Deployment approval, preflight and rollback can take longer. Generation inference remains bounded by the Ollama timeout. Tune targets after measuring your machine/model. Grafana and Prometheus rule thresholds must be changed together with runtime target settings.

## Jobs

The UI submits `/api/generation-jobs`, stores the job ID in its URL, and polls status every three seconds. Keep that URL to recover after refresh. Completed source and its job receipt commit in one SQLite transaction. Cancellation wins before the save transaction claims the result; it discards output rather than interrupting an Ollama inference already running. Queued jobs resume after restart; running/validating jobs become recoverable (see "Job lifecycle and recovery" in NEXORA_TECHNICAL_GUIDE.md). There is one local worker selected using a process file lock. The legacy synchronous `POST /api/generate` is retired and answers 410 with a pointer to the job API. No SSE token streaming is claimed: the UI shows durable stages, not fabricated percentage/token progress.

## Deployments

1. Inspect a prepared SHA and successful CI link in Releases. Run Check release readiness.
2. The backend checks trusted CI, registry manifest access, API connectivity, namespace permissions, pull-secret references, current health and requested-resource headroom for a surge pod. Capacity is conservative and the Kubernetes scheduler remains authoritative; image manifest access does not prove a node's pull credential works.
3. Explicit approval performs a second preflight before changing the image. Readiness and an application `/health` smoke check must both succeed. A smoke failure enters recovery; failure details are collected before restoration.
4. After a client disconnect, refresh history. Use Reconcile actual cluster result on the delivery. This verifies the exact requested image is healthy and synchronizes GitHub without changing the cluster or replaying a release. A failed GitHub status write can be retried through the same action.
5. If the server crashed holding a Lease, use Recovery → Interrupted operation recovery. Inspect the UID and exact image. Lock recovery requires a healthy expected image, the same installation identity, no active local operation, and matching Kubernetes UID/resourceVersion. A lock from another controller is rejected. For an unhealthy cluster, investigate events and use the normal authorized rollback after operator-led recovery; never blindly delete a Lease.
6. Read-only repeatable smoke check: `.venv/bin/python -m scripts.smoke_release`.

`kubernetes/deployment.yaml` now declares a rolling strategy and a startup probe. `kubernetes/high-availability.yaml` provides a minimum-two-replica CPU HPA and a disruption budget. Install it only after checking capacity for two replicas PLUS a surge pod, confirming metrics-server is ready, and externalizing mutable application state. The current Task Manager demonstration stores tasks in process memory: enabling two replicas would make data inconsistent, so the HPA is prepared but not activated. A single-node cluster still has a node-level single point of failure. No live scale-up is implied by the presence of this file.

## Monitoring installation

Upgrade the existing pinned kube-prometheus-stack release with `monitoring/prometheus/values.yaml`; Alertmanager is enabled but no external notification recipient is configured. Install `kubernetes/monitoring/alerts.yaml` and the updated dashboard ConfigMap. Configure receiver credentials outside Git and perform an alert delivery check before relying on notifications.

The backend exposes `/metrics` with route/method/status counters and histograms, model duration, GitHub/deployment/rollback duration and release/recovery outcomes. For this loopback-only workspace, `kubernetes/monitoring/local-metrics-bridge.yaml` installs a pinned Pushgateway and ServiceMonitor inside monitoring. The runtime manager forwards it only on `127.0.0.1:19191`; setting `METRICS_PUSHGATEWAY_URL=http://127.0.0.1:19191` enables a 15-second backend metrics push. The bridge does not expose the backend or its administrator credentials. A dedicated freshness alert checks push age/absence because retained samples do not prove the backend is alive. The existing sample ServiceMonitor continues to scrape application metrics. A future in-cluster backend should be scraped directly instead of using this local bridge. Missing platform series are not evidence of zero latency or zero failures.

The summary/history APIs normally combine metric expressions into one Prometheus request; a failed batch falls back to concurrent independent requests with per-metric failures. History covers 30 minutes. Named low-disk/low-memory/restart/unavailable/error/latency alert rules and Grafana threshold panels are shipped. Model token counts, native OpenTelemetry export, Loki/Tempo deployment and external notifications are not automatically installed. Configure `GRAFANA_LOGS_URL` and `GRAFANA_TRACES_URL` only once those destinations exist. Built-in local span records and filtered runtime logs are accessible by request ID in Workspace tools. The Grafana investigation link preserves the selected time window; load its slow operations to open a specific request trace. W3C-shaped traceparent headers propagate to outbound HTTP/Kubernetes clients, but this is local span storage rather than a full OpenTelemetry collector integration.

## Local access and audit

The service remains a local workspace. Existing ADMIN_TOKEN represents `local-admin` with operator rights. To enable named local roles set ignored `ACCESS_USERS_JSON` to an object mapping identity names to `{ "token": "a-unique-secret", "role": "viewer|developer|operator" }`. Never commit values. Named mode requires authentication for `/api` reads and developer rights for writes; cluster actions/backups/audit require operator rights. Operators also have developer capabilities. Enter the appropriate token in Workspace access. `/health` and `/metrics` remain accessible for probes/scrapers on the local interface.

Audit records capture identity, role, action, resource, HTTP outcome, trace ID and time; no request payloads or tokens are stored in audit records. Backups include sensitive project source/prompts and should be stored privately. Audit records and traces are local database records, not tamper-evident evidence. OIDC, tenant isolation and managed secret storage remain separate future work before public/multi-tenant hosting.

## Backup and restore

Workspace tools lets an operator create an online SQLite backup using SQLite's backup API, integrity-check it, display its SHA-256, and download it. It covers source/reviews/jobs/releases/recovery/audit stored in SQLite, not `.env`, Ollama weights, Chroma vectors, or Kubernetes state. Back those up separately under an appropriate private policy. Backups are kept under ignored `data/backups`; no automatic off-machine copy or retention schedule is claimed.

*Update, 17 December 2026:* on the Google Cloud VM a nightly verified off-VM backup (SQLite and Chroma, `deploy/gcp/backup.sh`) now runs, and its restore procedure is section 5.3 of [TERRAFORM_RECOVERY_RUNBOOK.md](TERRAFORM_RECOVERY_RUNBOOK.md); see [Reference deployment](REFERENCE_DEPLOYMENT.md). The restore steps below are for the historical local setup.

Restore procedure:
1. Stop the local backend/frontend with the owned runtime manager. Preserve the current database and WAL/SHM files together; do not overwrite them while services run.
2. Verify the recorded backup SHA and restore into a NEW path:
   `.venv/bin/python -m scripts.restore_backup data/backups/<id>.sqlite data/nexora-restored.db --sha256 <recorded-sha256>`
3. Point ignored `DATABASE_URL` at the restored file, restart the runtime, and check projects, release history, pending jobs and access configuration. Inspect any interrupted job/release; never auto-replay a cluster mutation.
4. Keep the old database until the restored workspace is confirmed usable.

Schema changes in this update add new tables using existing initialization and SQLite WAL/busy timeout. Existing tables are preserved. This was not an Alembic migration system or a verified PostgreSQL deployment. *Update, 17 December 2026:* schema changes are now Alembic revisions in `migrations/`, applied automatically at backend startup by `backend/core/migrations.py`, which first copies an existing SQLite database to `data/backups/schema-<UTC>.sqlite` (head `0013_job_lifecycle`). PostgreSQL is still not a verified deployment.


## Verified in this workspace — 18 November 2026

- Alertmanager and the metrics bridge are running; the bridge and sample scrape targets supply live Prometheus series. Alertmanager uses the pinned official Docker Hub mirror because the node could not resolve Quay's CDN.
- The existing deployment passed registry/API/RBAC/capacity preflight and the read-only `/health` service smoke check. The named service port must be `nexora-app:http` when using the Kubernetes proxy; the SDK smoke check reads raw HTTP JSON bytes to avoid its string decoder changing JSON into a Python representation.
- A real generation submission returned 202 in approximately 35ms; its local model inference took approximately 23 seconds. The persisted result reopened after browser refresh and backend restart. These are individual observations, not latency guarantees.
- A live database backup was created and checksum verified. The upgrade also preserved an earlier online backup before schema initialization.
- External alert notifications, remote OIDC, tamper-evident audit storage and a managed OpenTelemetry/Loki/Tempo backend are not configured. Local roles/audit/correlated logs/spans work independently of those services.
- Application image promotion remains behind explicit local approval. This upgrade did not approve generated source or publish/deploy a new application image.

## Generation gates

Every generation passes the same gates, in every `GENERATION_MODE`:

1. **Approved scope, used once.** A job needs an explicitly approved plan: a starter plan (`strategy: starter`, no model call), a model plan or a developer-authored plan (`/api/generation-plans/manual`). Submitting the job consumes the plan atomically (an `approval_records` row of subject `generation_plan` with a unique use key); submitting it again answers 409.
2. **Static findings of the saved version.** Python syntax, ruff and bandit, imports and execution primitives, literal route decorators and the approved route set, the acceptance contract, `/health` and `/metrics`, local browser assets, `node --check` of every script (node missing is an error), and UI request targets against the FastAPI routes (an unmatched call is an error, an unresolvable one a warning, a route the UI never calls is info). They are stored with the project and its content hash (`artifact_checks`, kind `generation_findings`) and shown on the review page.
3. **Job outcome.** `completed` means the saved version has no error findings; `review_blocked` means it has, and the message names them.
4. **Approval.** `POST /api/projects/{id}/approve` (operator) refuses while the current hash has error findings. Changing the source is the only way to resolve one: a new hash gets its own findings.
5. **Code fixes.** Applying a fix records the findings of the new hash and runs the existing runtime validation for it when the pre-fix source was approved and no error finding remains; otherwise the runtime check is recorded as `not_run` with the reason. The new hash still needs an operator's approval.

