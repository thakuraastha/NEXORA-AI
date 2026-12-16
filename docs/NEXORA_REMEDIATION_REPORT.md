# NEXORA AI — Remediation Report

Branch `fix/kubernetes-verified-workflow`, working tree on 28 Nov 2026 (base commit `f429f90`). Nothing in this report has been committed, pushed or deployed.

## A. Executive summary

The audit found problems in seven areas:
- authentication gaps on write routes;
- secret redaction that damaged source code;
- a 4,096-token model context with silent truncation;
- schema management with `create_all()` only, plus reusable project IDs;
- a side-effecting `GET /api/pipelines`;
- brittle rollout verification and Kubernetes locks with no expiry;
- dead-code, job-queue and UI reliability defects, CI permission and scanning gaps, and stale documentation.

The work was done in two passes:

1. **Earlier pass, uncommitted, author not recorded.** It was present when this session started; its files were modified between 15:29 and 16:36 IST, after commit `f429f90`. It covered most of phases 1, 2, 4, 7, 8, 9, 10, 11 and 14. Every one of its changes was re-checked here, not assumed.
2. **This session.** It verified those changes, filled the remaining gaps and fixed six new issues found during verification (N1–N6 below).

Current status:
- 257 unit tests pass and 12 are deselected as integration tests.
- Ruff is clean.
- Bandit reports the same 7 medium-severity findings as `HEAD`, none new, and the two checked are false positives.
- 10 integration tests passed against the live K3s cluster; 2 were skipped because they need Docker or GitHub opt-in.
- The schema migration was run on a copy of the real `data/nexora.db` without data loss.
- Retrieval quality was measured.
- Ollama truncation detection and the context cap were checked live.

Still requiring live validation or manual action (section J):
- the running platform images, which still contain the old code;
- non-root Ollama inference;
- a real CI run;
- revoking a credential, if the value that was once in `.env.example` was real.

## B. Issue resolution matrix

Statuses: **Fixed and verified** · **Fixed but requires live validation** · **Partially resolved** · **Deferred with justification** · **Requires manual action**. Pass: E = earlier pass, S = this session.

| ID | Sev. | Problem | Verified root cause | Files | Solution | Validation | Status |
|---|---|---|---|---|---|---|---|
| 1.1 | Critical | Token-shaped GitHub value and repository binding in `.env.example` | Local example edited with real-looking values | `.env.example`, `.gitignore`, `.pre-commit-config.yaml`, `.gitleaksignore`, `scripts/setup.sh`, `ci.yml` | Empty placeholders; Gitleaks pre-commit hook and a CI history scan (`--redact`); `umask 077` in setup; `.DS_Store` and LaTeX artefacts ignored (E). Settings documented (S). | Full `git log --all -p` search for `gh*_`, `github_pat_`, `sk-`, AWS keys and private keys: **no matches**. The Gitleaks image digest pinned in CI was confirmed to exist on GHCR. Test `test_example_environment_contains_no_credentials`. | Fixed and verified · **Requires manual action** if the earlier value was real (J1) |
| 1.2 | Critical | Writes accepted without auth when `ACCESS_USERS_JSON` is empty | `workspace_write()` skipped `admin()` for the single-admin setup | `backend/core/security.py`, `config.py`, UI and tests | `workspace_write` always authenticates; byte-wise `hmac.compare_digest` (safe for non-ASCII); startup validation of `ACCESS_USERS_JSON` (E). JSON errors give a readable message and validation errors never echo token values (S, N3). | Test enumerates **all 43 write operations from OpenAPI**: every one returns 401 without a token. An unconfigured workspace denies writes. Malformed users fail startup without leaking tokens. | Fixed and verified |
| 1.3 | Critical | Redaction corrupted source and missed dict values | Regex applied to `json.dumps()` output | `security.py`, `llm_service.py` | `redact_tree()` runs on structures before serialization; AST-based `redact_python()` masks only literal secrets; type annotations, decorators and expressions are preserved (E). | `test_redaction_preserves_python_and_redacts_structured_secrets`, plus a payload test on the LLM path. | Fixed and verified |
| 2.1 | High | 4,096-token context; truncation surfaced as a JSON error | Fixed `num_ctx` and `num_predict` values; `done_reason` ignored | `config.py`, `llm_service.py`, `generator_service.py`, `workflow.py`, `repositories.py`, `rag_service.py` | 16,384 context and configurable 8,192 output (E). `OutputTruncated` is raised on `done_reason == "length"` and never retried with the same budget (E). Per-task budgets: plan 4,096, chat 2,048, diagnosis 2,048, explain 1,536 (S). Output is capped at half the context so the prompt keeps room (S). | Unit tests; **live**: Code Llama with an 8-token budget raised `OutputTruncated` in 3.6 s. | Fixed and verified |
| 2.2 | Medium | Forced single inference thread | `ollama_num_thread: int = 1` | `config.py`, `deploy_kubernetes_platform.py` | `int \| None = None`; the light Kubernetes profile sets `OLLAMA_NUM_THREAD=1` explicitly (E). | `langchain_ollama` source checked: it drops `None` options, so no null reaches Ollama. | Fixed and verified |
| 2.3 | Medium | Code Llama default; capability check by model-name prefix | Legacy defaults | `config.py`, `.env.example`, `model_catalog.py`, README | Default `qwen2.5-coder:7b`; the light profile keeps `qwen2.5-coder:3b` (E). Capabilities come from Ollama `/api/show`; a failed lookup is not cached (S). | Tests; live `/api/show` read. | Fixed and verified |
| 2.4 | High (N4) | 16k context unsafe for Code Llama 7B on 16 GB | Code Llama has no grouped-query attention: about 0.5 MB of KV cache per token, so roughly 8 GB at 16k | `llm_service.py`, `config.py` | `context_window()` uses `/api/show` metadata and `OLLAMA_KV_CACHE_MB` (default 2048): Qwen keeps 16,384, Code Llama gets 4,096 (S). | Unit tests; live metadata reports 524,288 bytes per token for Code Llama. RAM was **not** measured. | Fixed and verified (RAM measurement outstanding) |
| 3.1 | High | Whole-log embedding loses the error | MiniLM truncates at 256 word pieces | `rag_service.py` | First pass: tail and error lines (E). Second: signal blocks (Kubernetes/CI/Python terms, whole tracebacks), latest failure first, dedupe, a 1,000-character limit, a short tail when signals exist, and at most 400 numbered evidence lines sent to the LLM with original line numbers (S). | Measured on the existing index, 5 representative failure logs buried in noise. Top-1 hits: whole log 0/5, first pass 3/5, final 4/5; top-4: 0/5 → 5/5. The remaining miss is ImagePullBackOff, where "Pending pods" ranks first. | Fixed and verified |
| 3.2 | Medium | Embedding model evaluation (`bge-small-en-v1.5`) | — | `rag/retriever.py` | The collection name is now derived from the embedding model, so vectors never mix; the MiniLM collection keeps its existing name (S). | Unit test. | **Deferred**: comparing BGE requires downloading the model, which needs your approval. Migration: set `EMBEDDING_MODEL`, run `python -m rag.ingest`; the old collection is untouched. |
| 4.1 | Critical | New projects could inherit a deleted project's binding or checks | No AUTOINCREMENT, no FK enforcement or cascade | `tables.py`, `database.py`, `projects.py`, migration | AUTOINCREMENT; `PRAGMA foreign_keys=ON`; CASCADE for bindings and artifact checks; SET NULL for history; explicit cleanup on delete (E). | Migration on a copy of the real DB: 14 project IDs preserved, AUTOINCREMENT present, CASCADE FK present, `foreign_key_check` empty. | Fixed and verified |
| 4.2 | High | `create_all()` only | — | `backend/core/migrations.py`, `migrations/` | Alembic revision `0001_workspace_integrity` with a 0600 SQLite backup before the first upgrade, batch mode, orphan reconciliation and duplicate-run cleanup (E). | Real-DB copy: 23 tables, **zero row-count changes**, `integrity_check` ok, second run is a no-op with no extra backup. | Fixed and verified |
| 4.3 | High | `GET /api/pipelines` wrote rows | Sync inside a GET | `pipelines.py`, `4_CI_CD.py`, `tables.py` | GET is read-only (E). New authenticated `POST /api/pipelines/sync`, idempotent, retries once on a concurrent-insert `IntegrityError`. Unique partial index on `github_run_id` (E). The UI syncs on refresh when authorized (S). | Tests: GET writes nothing; second sync updates instead of inserting; a simulated concurrent insert ends with one row. | Fixed and verified |
| 4.4 | Medium | Naive timestamps, hard-coded IST | — | `database.py`, `client.py` | `UTCDateTime` type for all `datetime` columns; `DISPLAY_TIMEZONE` for display only (E). | Existing suite. | Fixed and verified |
| 4.5 | Medium | Health probes traced; client-supplied trace IDs; blocking writes on the event loop; unbounded growth | — | `telemetry.py`, `tables.py` | `/health` and `/metrics` excluded; server-generated IDs; writes in the threadpool; `created_at` index; hourly cleanup of spans older than 7 days. Audit events are untouched (E). | Existing suite; no dedicated retention test. | Fixed (retention not separately tested) |
| 5.1 | High | Healthy rollouts judged failed | Exact equality against Kubernetes-defaulted specs | `rollback_service.py` | `contains_expected()` checks the approved fields only; missing annotations handled safely (E). | `test_rollout_defaults_allowed_but_approved_probe_changes_rejected`. | Fixed but requires live validation (live rollout not exercised) |
| 5.2 | High | Duplicate namespace without Pod Security labels; workloads not hardened | `ollama.yaml` redeclared the namespace | `ollama.yaml`, `platform.yaml` | Namespace removed from `ollama.yaml`; `runAsNonRoot`, `seccompProfile: RuntimeDefault`, `allowPrivilegeEscalation: false`, all capabilities dropped; Ollama runs as 10001 with `OLLAMA_MODELS=/models/models` (E). | Server-side dry run on the `restricted` namespace: all accepted. Live backend and frontend already match (empty `kubectl diff`); Ollama is "unchanged", i.e. already applied. | Fixed but requires live validation (Ollama non-root inference with models running, J3) |
| 5.3 | High | A stale lease could block deploys forever | No `leaseDurationSeconds`; unconditional delete in `release.py` | `kubernetes_service.py`, `scripts/release.py` | Lease records its duration (≥600 s, 3×rollout+120) and acquire/renew times. An expired lease (or a legacy one without a duration) is taken over only by deleting that exact object (uid and resourceVersion preconditions). Release tolerates loss of ownership, and `release.py` deletes only a lease whose uid it created (S). No RBAC change needed. | Five tests, including a fake-`kubectl` subprocess test of `release.py`. | Fixed but requires live validation |
| 5.4 | Medium | Scripts could use the current kube context; hard-coded preview IDs; two replicas for in-memory apps | — | `release.py`, `bootstrap_release_target.py`, `kubernetes_runtime.py`, `kubeconfigs.sh`, `create_project_preview.py` | Explicit `--kubeconfig` with a clear error if missing; bounded, configurable timeouts; one replica for bootstrap (E) and previews (S); preview services discovered dynamically (E); `kubeconfigs.sh` requires `NEXORA_ADMIN_KUBECONFIG` and creates kubeconfigs 0600 (S/E). | Subprocess tests for `release.py`. | Fixed and verified (existing live previews still run 2 replicas until recreated) |
| 6.1 | High | Chained calls such as `_client().x()` missed | `visit_Call` never visited `node.func` | `analyzer.py` | Visit `node.func` and nested attribute values; analyzer version bumped (E). | `test_factory_call_is_reachable`. | Fixed and verified |
| 6.2 | Medium | No safe classification | — | `analyzer.py`, `scans.py`, `10_Dead_Code.py` | `classification`: `confirmed_unused_candidate` / `potentially_unused` / `dynamic_or_uncertain`; framework and test entry points listed in `entry_points` and never flagged (S). Removal still requires a human `confirmed_unused` review. | New test; manual check that a dynamic `getattr` reference makes a finding uncertain. | Fixed and verified |
| 6.3 | High | Scans stuck in "running" | Setup exceptions escaped the worker | `scans.py` | `run_scan` wrapper marks a terminal `failed` status with a reason (E). | `test_scan_setup_exception_is_persisted_as_failed`. | Fixed and verified |
| 7 | High | A malformed queued job blocked the queue; a dead worker was never restarted; generator cache not thread-safe | — | `job_service.py`, `generator_service.py` | Per-job parse failure is marked failed; the supervisor resets `_started`; cache lock (E). | `test_corrupt_queued_job_does_not_starve_following_request`; existing cancellation tests. | Fixed and verified |
| 8.1 | Medium | "Review files" opened the wrong page and project | No `activate_project` | `1_Overview.py` | Activate the project, then switch to Code review (E). | New UI test; **confirmed it fails on the old page**. | Fixed and verified |
| 8.2 | Medium | Generation polling never stopped | `run_every` was unconditional | `2_AI_Generator.py` | Stops at terminal states; a 404 clears the job URL parameter (E). | Not covered by AppTest (fragment timer). | Fixed but requires live validation |
| 8.3 | Low | `st.rerun()` hid API errors | Unconditional rerun | `3_AST_Review.py`, `client.py` | Rerun only on success; `api.last_status` recorded (E). | Existing UI suite. | Fixed and verified |
| 8.4 | Low | Model catalog fetched on every rerun | — | `client.py`, views | `cached_get()` with a 30 s TTL (`NEXORA_UI_CACHE_SECONDS`), per browser session; failures not cached; invalidated after model start/pause (S). | UI suite. | Fixed and verified |
| 8.5 | Low | Streamlit telemetry | — | `.streamlit/config.toml`, `frontend/Dockerfile`, `platform.yaml` | `gatherUsageStats=false` locally, in the frontend image (E) and in Kubernetes. | Config inspection. | Fixed and verified |
| 9.1 | High | Non-JSON or network GitHub failures crashed; clients never closed | — | `github_service.py` | Non-JSON responses and `httpx.HTTPError` return 502 without credentials; per-request client closed; null `head_repository` handled (E). | Existing tests. | Fixed and verified |
| 9.2 | High | CI dispatch could target the wrong repository or `main` | Global service and hard-coded ref; the UI sent no project | `pipelines.py`, `4_CI_CD.py` | Uses the project's bound repository and its actual default branch (E); the UI sends the active project (S). | New test: a bound project dispatches to `trunk` and the global repository is never used. | Fixed and verified |
| 9.3 | Medium | Renaming a published project broke release identity | — | `projects.py` | Rename blocked (409) once a project has a repository URL (E). | New test (S). | Fixed and verified |
| 10 | High | `packages: write` on PR jobs; platform images not scanned; no secret scan | — | `.github/workflows/ci.yml` | Verify job is read-only; publishing is a separate push-to-main job that needs verify, platform-security and secrets, and loads the exact tested images; Trivy scan of all four platform recipes; Gitleaks history scan; pip cache (E). Pin comments added (S). | YAML parsed; Gitleaks tag and digest confirmed on GHCR. | Fixed but requires live validation (no CI run, J4) |
| 11.1–11.2 | Medium | Large build context; late `COPY` | — | `.dockerignore`, `Dockerfile`, `frontend/Dockerfile`, `Containerfile` | Caches, tests (except fixtures), docs (except the two runtime guides) and images excluded (E). `COPY migrations/docs` moved before `USER` (S). | Every `COPY` source cross-checked against `.dockerignore`. | Fixed but requires live validation (images not rebuilt) |
| 11.3 | Medium (N2) | Two dashboard copies had **drifted** (one PromQL exclusion list differed) | Hand-maintained duplicate | `scripts/render_dashboard.py`, `kubernetes/monitoring/dashboard.yaml` | The JSON is authoritative and the ConfigMap is generated from it. `cloud-dashboard.json` is a separate dashboard and kept (S). | Drift test; server-side dry run. | Fixed and verified |
| 12.1 | Low | Possibly unused definitions | — | various | `STATUSES` was unreferenced and removed (E). `/api/generation-capabilities` is now shown in Create app (E). `/api/generate` was kept and marked `deprecated` (E); it now returns 410 and points to the job API. The `code_reviews` table is kept: still written by analyze and dead-code, while the generator no longer duplicates its per-file reports, which are in `artifact_checks` (E). `Diagnosis.error_type`, the `HEALTHY_REVISION` annotation (written for operator audit) and audit columns are retained; removing them would need a migration for no functional gain. | grep audit. | Fixed and verified |
| 12.2 | Low | Unused scripts | — | `scripts/` | All are kept. `benchmark_models`, `bootstrap_release_target`, `create_project_preview` and `deploy_kubernetes_platform` are documented manual entry points (README); `deploy.sh` and `forward.sh` are documented legacy alternatives; `verify_rollout.sh` and `release.py` are copied into standalone app repositories by `github_service.py`. No file was confirmed obsolete. | grep audit. | Fixed and verified (no removal) |
| 12.3 | Low | Duplicated helpers | — | — | Not refactored: it would touch many modules for no behaviour change while two uncommitted passes overlap. | — | Deferred with justification |
| N1 | **High** | **Every Kubernetes runtime validation reported `failed`** although the app's tests, smoke and examples passed | `server.terminate()` gets `PermissionError` (EPERM) in the restricted validation pod, and the cleanup traceback set a non-zero exit | `backend/services/artifact_validation.py` | Cleanup errors are tolerated and noted; assertion failures still fail the Job (S). | **Live**: 4 template Jobs and the independent-example check went from failing to passing. Unit guard test. | Fixed and verified (in-cluster backend still runs old code, J2) |
| N5 | Medium | Local `.env` points `KUBE_READ_CONFIG`/`KUBE_WRITE_CONFIG` at `data/kubeconfigs/*.json`, minted for the old Minikube endpoint (port 32771, refused) | Stale local configuration | your `.env` (not edited) | — | Integration runs used environment overrides. | Requires manual action (J5) |

## C. Changed files

**Created:**
- `backend/core/migrations.py`, `migrations/env.py`, `migrations/versions/0001_workspace_integrity.py` (E)
- `tests/test_audit_regressions.py` (E), `tests/test_remediation.py` (S)
- `scripts/render_dashboard.py` (S)
- `.pre-commit-config.yaml`, `.gitleaksignore` (E)
- `docs/NEXORA_REMEDIATION_REPORT.md` (S)

**Moved or renamed:**
- `IMPLEMENTATION.md`, `UI_AUDIT.md`, `VERIFICATION.md`, `STUDIO_UPDATE.md` and the legacy README moved to `docs/history/` (E).
- The untracked flowchart SVGs became `diagrams/system-architecture.svg` and `diagrams/guarded-release-workflow.svg` (E).
- `FLOWCHART-3.png` became `diagrams/lease-guarded-deploy-rollback.png`, named after its content (S).

**Modified, backend:**
- `api/{generator,operations,pipelines,projects,repositories,workflow}.py`
- `core/{config,database,security,telemetry}.py`, `main.py`, `models/tables.py`, `schemas/deadcode.py`
- `services/{artifact_validation,generator_service,github_service,job_service,kubernetes_service,llm_service,model_catalog,rag_service,rollback_service}.py`
- `services/deadcode/{analyzer,scans}.py`, `rag/retriever.py`

**Modified, frontend:** `client.py`; views `1, 2, 3, 4, 5, 9, 10, 11`.

**Modified, infrastructure:**
- `Dockerfile`, `frontend/Dockerfile`, `kubernetes/platform/{Containerfile,ollama.yaml,platform.yaml}`, `kubernetes/monitoring/dashboard.yaml` (regenerated)
- `.dockerignore`, `.gitignore`, `.streamlit/config.toml`, `.github/workflows/ci.yml`
- `pyproject.toml` (pytest excludes `integration` by default), `requirements-ci.txt`, `requirements.lock` (Alembic)

**Modified, scripts:** `bootstrap_release_target`, `create_project_preview`, `deploy_kubernetes_platform`, `kubeconfigs.sh`, `kubernetes_runtime`, `release`, `restore_backup`, `setup.sh`.

**Modified, docs:**
- `README.md`.
- `docs/RUN_AND_TROUBLESHOOTING.md`: restore command fixed to `python -m scripts.restore_backup`, machine paths removed, KV-cap note. It also contains your own earlier, uncommitted Code Llama section, which is kept.

**Modified, tests:** `test_{api,frontend,github,kubernetes_workflow,models,rag,reliability,repository_developer_flow,repository_workspace,workflow}.py` (authentication headers, new labels, model doubles).

## D. Database migration report

- **Schema changes:**
  - AUTOINCREMENT on `projects`.
  - Named FKs: SET NULL for `code_reviews`, `pipeline_runs`, `deployments` and `diagnoses`; CASCADE for `artifact_checks` and `project_github_bindings`.
  - Unique partial index `uq_pipeline_github_run` (non-empty `github_run_id`).
  - Index `ix_trace_spans_created_at`.
  - UTC-aware datetime type.
  - Missing additive columns backfilled from their defaults.
- **When it runs:** automatically in `initialize()` before requests or workers, unless already at `0001_workspace_integrity`.
- **Backup:** before the first upgrade, a 0600 online SQLite backup is written to `data/backups/schema-<UTC>.sqlite`. Orphan references are nulled or removed and duplicate GitHub runs reduced to the latest row; the originals stay in that backup.
- **Verified** on a copy of `data/nexora.db`: 23 tables, no row-count change, IDs preserved, `foreign_key_check` empty, `integrity_check` ok, idempotent. The live `data/nexora.db` was **not** migrated, and the in-cluster database is migrated when the new platform image first starts.
- **Rollback:** `downgrade()` refuses on purpose. Stop the backend, then restore with `python -m scripts.restore_backup <backup> <new-path>`, which refuses an existing destination and checks SHA-256 and integrity. Then point `DATABASE_URL` at the restored file, or follow `docs/OPERATIONS.md`.

## E. Testing report

| Command | Result |
|---|---|
| `.venv/bin/pytest -q` (baseline at session start) | 225 passed, 12 deselected |
| `.venv/bin/pytest -q` (final) | **257 passed, 12 deselected** |
| `.venv/bin/ruff check .` | All checks passed |
| `.venv/bin/bandit -q -r backend scripts rag -ll` | 7 medium / 0 high, identical to `HEAD`. Two inspected (`preflight_service` "requests" is a variable; the `/tmp` mount is pod-scoped) are false positives |
| `pytest -m integration` with `KUBE_READ_CONFIG`/`VALIDATION_KUBECONFIG=data/k3s-kubeconfig`, the cluster `VALIDATION_IMAGE` and `NEXORA_KUBE_TEST=1` | First run: 9 failed (stale `.env` endpoint), then 4–5 failed (N1). **After the N1 fix: 10 passed, 2 skipped** (Docker daemon test, GitHub runs test) |
| `kubectl apply --dry-run=server` on `ollama.yaml`, `platform.yaml`, `namespace.yaml`, `dashboard.yaml` | All accepted under `pod-security.kubernetes.io/enforce: restricted` |
| Live Ollama (host, `codellama:latest`) | Metadata read; context capped; truncation detected; model unloaded (`keep_alive=0`) |

New regression coverage:
- all write routes require authentication;
- lease duration, takeover, legacy and ownership cases;
- `release.py` lock ownership and missing kubeconfig;
- pipeline listing is read-only, sync is idempotent and survives a concurrent insert;
- project-scoped dispatch;
- RAG query composition and collection identity;
- dashboard drift;
- `.env.example` hygiene;
- capability cache, context window and `/api/show` parsing;
- settings errors do not leak tokens;
- runner cleanup;
- rename block;
- dead-code classification;
- Overview navigation, confirmed to fail on the old page.

Not exercised: a live rollout and rollback, a GitHub Actions run, platform image builds, a full UI end-to-end session against Kubernetes, and Ollama inside the cluster.

## F. Security report

- **Authentication:** no unauthenticated write route remains (all 43 checked). Roles are unchanged. Token comparison is constant-time on bytes. With no admin token and no users configured, writes are denied.
- **Secrets:**
  - no credential pattern anywhere in history;
  - Gitleaks runs in CI and as a pre-commit hook;
  - settings validation never echoes values;
  - kubeconfigs, backups and restored DBs are created 0600 from the moment they exist;
  - `setup.sh` uses `umask 077`.
- **Redaction:** structural, before serialization, and source-preserving.
- **Containers and Kubernetes:** non-root, seccomp `RuntimeDefault`, no privilege escalation, all capabilities dropped, pinned base image digest, pip removed from images; the namespace stays `restricted` and nothing was weakened to start a workload.
- **CI:** least-privilege jobs; publishing only from main, after all gates, of the exact tested images; Trivy on generated and platform images; Gitleaks.
- **Remaining risks:**
  - the in-cluster images predate these fixes (J2);
  - non-root Ollama is untested with models running;
  - `data/kubeconfigs/*.json` and the GitHub test token in the scratchpad (J6) are local secrets to manage;
  - `access_users_json` tokens are still plain text in `.env` by design.

## G. Performance report

Measured:
- **Retrieval:** top-1 on 5 failure logs went from 0/5 (whole log) to 4/5; top-4 from 0/5 to 5/5.
- **Ollama:** `/api/show` metadata for Code Llama is 32 layers, 32 KV heads, 128 head dim, so 524,288 KV bytes per token. A 16,384 context would need 8 GiB of KV cache; the default budget caps Code Llama at 4,096 (2 GiB). Qwen2.5-Coder 7B needs about 57 KB per token (~0.9 GiB at 16k).
- **Truncation:** detected in 3.6 s including model load.
- **Tests:** the unit suite runs in about 20 s.

Not measured (no fabricated numbers): RSS and CPU during generation, Docker image sizes after the changes, end-to-end generation latency with Qwen 7B (it is not installed on the host Ollama, which only has `codellama:latest` and `nomic-embed-text`).

Model profiles:

| Profile | Model | Context | Threads |
|---|---|---|---|
| Recommended | `qwen2.5-coder:7b` | 16,384 | Ollama default |
| Light (Kubernetes) | `qwen2.5-coder:3b` | 16,384 | `OLLAMA_NUM_THREAD=1` |

Both profiles use one loaded model (`OLLAMA_MAX_LOADED_MODELS=1`) with a 60 s keep-alive.

Remaining bottlenecks: CPU-only inference in a 2-CPU/6 GiB VM, and a single generation worker by design (SQLite single writer).

## H. Updated architecture

```mermaid
flowchart LR
  UI[Streamlit Studio\n11 views] -->|Bearer token| API[FastAPI backend\nauth on all writes]
  API --> DB[(SQLite\nAlembic 0001, FK, UTC)]
  API --> Q[Generation worker\nsupervised queue]
  Q --> LLM[Ollama\n/api/show-aware context]
  API --> RAG[RAG: error-focused query\nMiniLM + Chroma per-model collection]
  RAG --> LLM
  API --> AST[AST / Ruff / Bandit\ndead-code graph + review classes]
  API --> VAL[Validation Jobs\nrestricted namespace]
  API -->|read-only GET, explicit POST sync| GH[GitHub API\nproject-bound repo]
  GH --> CI[GitHub Actions\nverify → scan → publish on main]
  API -->|lease with expiry| K8S[K3s in Lima\nrestricted PSA]
  K8S --> PROM[Prometheus] --> GRAF[Grafana\ngenerated ConfigMap]
  API -->|rollout verify, contains_expected| RB[Rollback to recorded template]
```

See also `diagrams/system-architecture.svg`, `diagrams/guarded-release-workflow.svg` and `diagrams/lease-guarded-deploy-rollback.png`.

## I. Deployment and recovery commands

Local setup and checks:

```sh
scripts/setup.sh                                   # venv + deps, umask 077
.venv/bin/pytest -q && .venv/bin/ruff check .      # unit + static
.venv/bin/python -m scripts.workspace_control start
.venv/bin/python -m scripts.workspace_control models-on   # models-off / stop when done
```

Platform image and K3s rollout (an operator action):

```sh
kubectl --kubeconfig=data/k3s-kubeconfig apply --dry-run=server -f kubernetes/platform/platform.yaml
.venv/bin/python -m scripts.render_dashboard                # after editing nexora.json
```

Database migration (runs automatically) and restore:

```sh
.venv/bin/python -c "from backend.core.database import initialize; initialize()"
.venv/bin/python -m scripts.restore_backup data/backups/<file>.sqlite data/restored.sqlite
```

Integration tests:

```sh
NEXORA_KUBE_TEST=1 KUBE_READ_CONFIG=data/k3s-kubeconfig VALIDATION_KUBECONFIG=data/k3s-kubeconfig VALIDATION_IMAGE=<digest> .venv/bin/pytest -m integration -q
```

Standalone release with verified recovery:

```sh
.venv/bin/python scripts/release.py nexora-app ghcr.io/<owner>/<repo>:<40-hex-sha> --kubeconfig data/k3s-kubeconfig
```

## J. Remaining manual actions

Done since the first version of this report: the platform image is rebuilt and running in the cluster (`f6b3bd4`), non-root Ollama is confirmed, and CI is green on the pull request. See section K.

1. **Credential rotation:** if the token-like `GITHUB_TOKEN` value that was once in the working-tree `.env.example` was a real token, revoke it on GitHub. It never reached git history.
2. **AppArmor:** fixed with the `nexora-workload` Localhost profile (see K). Monitoring components (Grafana plugins, config reloader) still log harmless `SIGURG` denials under the default profile; they are outside NEXORA's manifests.
3. **Project 15's stored "Runtime validation: failed"** dates from the old image's cleanup bug. Re-run **Validate runnable project** in Code review (needs the workspace token) to replace it.
4. **Optional cleanup** (blocked by the session's permission policy, harmless):
   - `kubectl --kubeconfig=data/k3s-kubeconfig -n monitoring delete pod nexora-monitoring-kube-state-metrics-698bbf7466-fvsjz`
   - delete old failed Jobs in `nexora-validation`.
5. **Local `.env`:** `KUBE_READ_CONFIG`/`KUBE_WRITE_CONFIG` point at kubeconfigs minted for the old Minikube endpoint. Regenerate them with `NEXORA_ADMIN_KUBECONFIG=data/k3s-kubeconfig scripts/kubeconfigs.sh`.
6. **Host Ollama** is v0.32.15 (cluster v0.40.18). NEXORA now falls back when the schema grammar is unsupported, but upgrading the host Ollama restores grammar-constrained output.
7. **Test servers from the GitHub-account session** (ports 8010 and 8511): disconnect the GitHub account in that UI before stopping them, and close test PRs #1 and #2 and delete `nexora-account-live-test` on GitHub.
8. **Optional:**
   - evaluate `BAAI/bge-small-en-v1.5` (needs a model download);
   - recreate `project-14/15-preview` to drop them to one replica;
   - `nexora-app` also runs 2 replicas of an in-memory starter.

## K. Live validation (28 Nov 2026)

**Rollout:**
- Image `localhost/nexora-platform:f6b3bd4` was built from the pushed commit, imported into K3s containerd and rolled out to `nexora-backend` and `nexora-frontend` with automatic undo on failure. The first attempt referenced an unregistered digest and was rolled back automatically, so the second used the commit tag.
- Before rolling out, the live database was backed up (`data/backups/pre-remediation-rollout-20261128T132024Z.sqlite`, 0600, SHA-256 matches the in-cluster copy, integrity ok).
- The database was already at migration `0001`; every table's row count is unchanged.

**Services** (all checked on the deployed build):

| Check | Result |
|---|---|
| Port-forwarded endpoints (backend, Studio, Prometheus, Grafana, Ollama, 2 previews) | 7/7 HTTP 200 |
| Backend parameter-free GET routes | 16 × 200, 8 × 401 (sign-in required), 0 other |
| Write routes without a token | all 401 |
| Prometheus targets | 18/18 up; Grafana NEXORA dashboard provisioned (13 panels) |
| Studio pages | 11/11 load with no exceptions |
| In-cluster runtime validation (`fastapi-hello`, `fastapi-web`, `fastapi-tasks`) | passed, about 5–7 s each (N1 fixed live) |
| Non-root Ollama (uid 10001, `restricted` namespace) | serves all 5 models from the existing volume |
| Release stage wording | "not started · publish a GitHub pull request to run CI" |
| CI on the pull request (`4bcae8d`) | verify, 4 platform image scans, secret scan: all success |

**Deploy and rollback:** run live on a disposable clone of `nexora-app` through `rollback_service`:

| Action | Result | Time |
|---|---|---|
| Deploy | healthy | 4.1 s |
| Operator rollback | recovered to the previous image | 4.1 s |
| Failing image | automatically restored and verified | 62.7 s |
| Expired lease | taken over | — |
| Live lease | second controller refused with 409 | — |

**Full workflow** on the new code (host `qwen2.5-coder:7b`, Kubernetes validation Jobs): 14 of 15 steps pass.
- **Generation and review:** AI plan 48 s, full-app generation 116 s, AST/Ruff/Bandit, approval.
- **AI help:** code chat 21 s, dead-code scan, RAG diagnosis 22 s (correct runbooks), AI fix 57 s, journey.
- **Validation:** runtime validation of the AI-generated app correctly **failed**. The app returned `{"id": 1, "title": "Example", "content": ""}` where its approved example required `done`, so the independent check caught a wrong candidate.

**Found and fixed during this validation:**

| Issue | Fix |
|---|---|
| Light profile set to a 16,384 context, OOMKilled in the 4 GiB container | `OLLAMA_NUM_CTX=4096`, `OLLAMA_NUM_PREDICT=2048`; 4,096 measured at 2.4 GiB peak, 8,192 OOMKilled |
| Older host Ollama rejects the planning schema grammar | single plain-JSON retry with the schema in the instructions |
| List response bodies rejected whole AI plans | keep the status check, drop the uncomparable body |
| Generation jobs stuck "queued" when two local backends share a checkout | worker lock per database, warning when it cannot start |
| `oauthlib` HIGH CVE; arm64-only Node digest; CUDA torch exhausting runner disk | `oauthlib` 4.0.1; multi-arch index digest; CPU-only torch |
| "Start local models" cached a stale "unavailable" | "starting" state; the UI waits up to 90 s for readiness |

**Measured performance:**
- **Qwen2.5-Coder 7B on the Mac host:** 4.78 GB RSS (5.18 GB physical footprint), 18.8 tokens/s, full valid app in 78 s.
- **Qwen2.5-Coder 3B in the cluster (1 CPU):** about 2.4 GiB peak, 2,050-token prompt in 106 s; planning took 308 s.
- **VM-wide OOMs:** observed when other allocations coincided with a loaded model (J2).

**Images:**

| Image | Uncompressed | Compressed in K3s |
|---|---|---|
| backend | 3.14 GB | — |
| platform | 3.14 GB | 638 MiB (old image: 658 MiB) |
| frontend | 875 MB | — |
| validation | 488 MB | — |

The backend image idles at 103 MiB; the in-cluster backend uses about 120 MiB.

### Resize to 6 vCPUs / 10 GiB (28 Nov 2026, later)

**What changed:**
- **VM:** `~/.lima/nexora-k8s/lima.yaml` went from 2 vCPUs / 6 GiB to **6 vCPUs / 10 GiB**; the disk was already 60 GiB. Stop, edit and start took about 30 s, and the previous files are kept in the session scratchpad.
- **Ollama:** limits are now **4 CPUs / 6 GiB** with `OLLAMA_NUM_THREAD=4`. The extra 2 GiB of memory was my addition, made after measuring a 4 GiB OOM.
- **Keep-alive:** `OLLAMA_KEEP_ALIVE=24h` for both the server and the backend.
- **Cluster build:** `localhost/nexora-platform:03a4cde`.

**Memory with the 3B model loaded:**

| VM size | Available | Under parallel validation Jobs |
|---|---|---|
| 6 GiB (before) | ~300 MB | VM-wide OOMs |
| 8 GiB | 2.7 GB | min 2.5 GB, no OOM |
| 10 GiB | 4.6 GB | min 4.4 GB, no OOM |

**Speed, qwen2.5-coder:3b in the cluster, 1 thread → 4 threads:**

| Step | 1 thread | 4 threads |
|---|---|---|
| Planning | 308 s | 52 s |
| RAG diagnosis | 131 s | 45 s |
| AI fix | 132 s | 44 s |

**Ollama runner leak:**
- **Leak:** with `0.40.18-rc0`, an expired or replaced runner stays resident while `/api/ps` reports nothing loaded. Observed: two orphans held 5.1 GB, and a single expiry left 2.36 GB, 130 s after a 10 s keep-alive.
- **Cause of the earlier OOMs:** a new runner starting on top of a leaked one.
- **Forced overlap:** under the 6 GiB limit it peaked at 5,371 MiB with no restart; it would have been killed under 4 GiB.
- **With the 24 h keep-alive:** three requests 70 s apart reused one runner (load times 29 s, 0 s, 0 s), with flat memory and no leak.

**Job failure messages:** these now name the real cause.
- A looping 3B model ("token repeat limit reached") is reported as a 422 model outcome, not an outage.
- Generation of a full app with `qwen2.5-coder:3b` failed this way several times in the cluster, which is a model-quality limit. The host `qwen2.5-coder:7b` generated valid apps.

**Host:**
- The Mac has 10 cores (4 performance, 6 efficiency) and 16 GiB.
- Docker Desktop's VM (7.8 GiB allowance) plus this 10 GiB VM exceeds physical memory. Quit Docker Desktop while NEXORA runs.

### Ollama 0.40.19 and the real cause of the runner leak

**Upgrade:**
- Ollama is pinned to stable **0.40.19**: multi-arch index `sha256:7e8c7ba3…46f4`, rolled out in 318 s including the pull.
- It runs as uid 10001 and serves all 5 models.

**Cause of the leak:** the same leak reproduced on 0.40.19, three `llama-server` processes at 2.49 + 2.49 + 1.28 GB, OOMKilled at 6 GiB. So it isn't Ollama.
- The VM kernel log shows 142 AppArmor `DENIED operation="signal"` entries: profile `cri-containerd.apparmor.d` sending to peer `cri-containerd.apparmor.d//&unconfined`.
- Ollama's `kill`/`term` to its own runners is denied, and so is the validation runner's `SIGTERM` (the N1 `PermissionError`).
- The children carry a stacked label under `no_new_privs`, which `allowPrivilegeEscalation: false` sets and the `restricted` policy requires.
- Go `SIGURG` preemption signals in Ollama, Grafana plugins and the config reloader are denied too.

**Cluster profile:** context **8,192 / 4,096 output** (peak 2,625 MiB of 6,144 MiB at 14.6 tokens/s), up from 4,096 / 2,048, which truncated full-app output.

**Final in-cluster run** (0.40.19, 4 threads, 8,192 context, 24 h keep-alive):
- **Passed:** planning 88 s, RAG diagnosis 50 s, AI fix 45 s; one reused runner and no new restarts.
- **Generation:** stopped by Ollama because `qwen2.5-coder:3b` looped. It's now reported as such, and the host `qwen2.5-coder:7b` generates valid apps.

### AppArmor profile `nexora-workload` (fix for the runner leak)

**Profile:**
- `kubernetes/platform/apparmor/nexora-workload` contains containerd's default container rules (mount, `/proc`, `/sys` and security-fs denials unchanged) plus `signal` and `ptrace` read rules for the stacked peer label `nexora-workload//&unconfined`.
- It's loaded in the VM from `/etc/apparmor.d` (survives reboots).
- `scripts/apparmor_profile.sh` installs it, and `workspace_control start` loads it if missing.
- Ollama and the backend use it, and validation Jobs opt in with `VALIDATION_APPARMOR_PROFILE=nexora-workload`. Pod Security stays `restricted`.

**Verified live, including after a VM reboot:**

| Check | Result |
|---|---|
| Ollama process label | `nexora-workload//&unconfined (enforce)` |
| Expired runner (keep-alive 10 s) | exits in about 10 s (previously never) |
| Runner replaced by different options | one runner left |
| `keep_alive 0` | unloads |
| Ollama keep-alive | back to 60 s |
| Validation Jobs (`fastapi-hello`, `fastapi-web`) | passed; the runner stopped its server cleanly with no cleanup note |
| Backend subprocess timeout kill | 1.0 s; `terminate()` on a child exits -15 |
| Signal denials since boot for Ollama, uvicorn and python | 0; the remaining ones are Grafana plugins, the config reloader and system pods |
| Final in-cluster run | planning 41 s, RAG diagnosis 46 s, AI fix 43 s; 0 Ollama restarts, one runner |

`qwen2.5-coder:3b` generation is still sometimes stopped for looping, and is reported as such.

## L. Generation pipeline and latency (29 Nov 2026)

**Runtime:** the default AI runtime is the Mac host's Ollama 0.40.19 (`qwen2.5-coder:7b`, 16,384 context) at `host.lima.internal:11434`. The in-cluster Ollama (0.40.19, 4 CPU / 6 GiB, `nexora-workload` AppArmor profile) stays available but paused. Studio shows the runtime in use, and start/pause is offered only for the in-cluster one.

**How apps are generated:**
- **One file per request**, in dependency order: `app/main.py`, then `web/index.html`, then `web/assets/app.js`. Packing every file into one JSON object broke string boundaries with a 7B model.
- **Tests come from the platform.** `tests/test_main.py` is written from the approved acceptance examples (run in order against one app), a route smoke test and the scaffolding checks. The model never writes tests.
- **Static checks before review.** Nothing is executed. The checks cover:
  - Python syntax, with line and offending code;
  - JavaScript via `node --check` (the backend images, `kubernetes/platform/Containerfile` and the compose `Dockerfile`, copy `node` in; where node is missing the result is an error finding, "JavaScript not checked: node missing", never a pass);
  - UI request targets (`fetch`, `XMLHttpRequest`, form actions) against the generated FastAPI routes;
  - `JSONResponse` without content;
  - `Query`/`Path`/`Body` defaults given twice;
  - request-model fields against the approved request bodies;
  - response fields against the approved responses;
  - the exact approved route set, naming any missing or unexpected routes.

  Every finding of the final attempt is persisted with the project and its content hash (`artifact_checks`, kind `generation_findings`), and approval is refused while error findings exist for the current hash. A job whose saved version has error findings ends `review_blocked`, not `completed`. Syntax and route errors trigger a repair. (Before December 2026 contract findings were only shown in the generation response and did not block approval.)
- **Bounded repair.** There are 3 attempts per app and 2 tries per file. Repairs use changed sampling, never a byte-identical retry. Output truncation is retried once.
- **Browser JavaScript.** It builds the page with `document.createElement` and `textContent`, never `innerHTML` strings. The model's habit of escaping backticks is repaired, and the repair is accepted only if the result then parses.

**Latency.** Planning, diagnosis and fix are measured against the targets. App generation has no target.

| Step | Target | Measured |
|---|---|---|
| Planning (compact plan schema) | 20–30 s | 25–29 s |
| Failure diagnosis (RAG, warmed at startup) | 20–35 s | 29.8 s in the backend pod, about 10 s warm |
| AI fix (bounded find/replace edits; reuses the diagnosis) | 25–35 s | 8.8–9.3 s |
| API app generation | — | 42–45 s |
| Browser app generation | — | 75–205 s; each repair attempt adds 60–80 s |
| Ollama restarts | 0 | 0 |
| Uncontrolled generation loops | 0 | 0 (stopped, then retried once with changed sampling) |

**Generated apps passing Kubernetes validation:**

| Run | Apps passing | Notes |
|---|---|---|
| Before platform tests | 0 of 4 | Mismatches between the model's own tests and the app |
| With platform tests | 2 of 4 | |
| Final live run in the backend pod | 3 of 3 | A task API, a notes web app and a counter web app |

The two browser apps in the final run needed 2 and 3 attempts. The samples are small. The 7B model's correctness remains the limit: it sometimes ignores contract feedback, for example by using uuid ids or returning a different body on a 422. The static contract check now reports these to the reviewer instead of passing them.

**Browser apps don't meet the 1-minute goal.** One generated in 75 s. A typical browser app takes about 2 minutes, because three files are generated in sequence at about 24 tokens/s. A larger or faster model, or GPU inference, is needed to make it consistent.

**Final platform check (commit cedc04c):**

| Check | Result |
|---|---|
| CI | green |
| Backend and frontend images | rolled out, with runtime image IDs verified |
| Backend GET routes | 16 return 200; 8 return 401 without a token |
| Write routes | all 43 reject requests without a token |
| Prometheus targets | 16 of 16 up |
| Grafana dashboard | 13 panels |
| AppArmor | 0 denials in the last hour |
| VM | 6.4 GB available, 0 OOM kills |
| Studio pages | load without exceptions |

`KubeJobFailed` alerts come from the measurement runs' validation Jobs whose generated apps failed, as intended. Those Jobs delete themselves after 30 minutes.
