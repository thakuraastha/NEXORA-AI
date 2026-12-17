# NEXORA — Project Audit, Gap Analysis and Requirement Traceability

Audit date: 1 December 2026 (UTC); updated the same day with the live re-test after PRs #13–#16, the
18-experiment chaos run after PRs #17–#20, and the evening releases #21–#39 with their live checks. Updated 10 Dec with the code-only PRs #58–#66 (section 4d); all nine were merged on 10 Dec and are part of every
deploy since. Updated 17 Dec with the spec PRs #71–#77 (merged 16 Dec), the live findings and fixes #78–#82 and
the live verification of 16–17 Dec, including seven rollout trial runs (section 4e). Code audited:
`main` at `c22ffc8`, then `35b8342`, `85233a5`, `1b044cf` and, for section 4e, `51eb642`. Live evidence was collected on the deployed system (VM
`nexora-vm`, c3-standard-8, K3s, asia-south1-b).

Statuses follow the specification:

- **VERIFIED AND PASSING**: executed live or in CI, and the output was checked against the expected behaviour.
- **VERIFIED AND FAILING**: executed, and the output was wrong.
- **IMPLEMENTED BUT UNVERIFIED**: code and unit tests exist, but there is no live execution evidence yet.
- **PARTIALLY IMPLEMENTED**, **NOT IMPLEMENTED**, **BLOCKED** (needs an approval or a resource).

Unit tests with mocks count as automated tests, not as production evidence. Nothing below is estimated.

## 1. Method

1. Three independent read-only code audits checked every requirement against the code paths that actually run, not against the documentation:
   - CI/CD and DevSecOps;
   - self-healing, incident memory and observability;
   - GitOps, progressive delivery, Terraform, chaos, UI and research.
2. Live failure injection ran on the deployed cluster: `scripts/failure_matrix.py`, `scripts/chaos_lab.py`, `scripts/progressive_delivery.py`, a controlled CI failure, and an Argo CD drift test.
3. Resource measurements: `kubectl top`, `free`, `df`, `du` and `crictl` on the VM, and the size of the Artifact Registry repository.

## 2. Audit classification of existing features

| Classification | Features |
|---|---|
| Fully functional and verified | Gated CI (AST, Ruff, Bandit, Trivy, Gitleaks, Kyverno CLI); exact-SHA deploy gate and superseded-build protection; platform deploy with lease, flock, digest check, fence tokens and the last-verified rollback target (an automatic platform rollback itself has never run live: DEP-10); Argo CD drift detection; Argo Rollouts canary promote and abort; alert dedupe and correlation; watchdog heartbeat escalation; Ollama circuit breaker with deterministic diagnosis; CI-failure detection; OOM self-healing; Blackbox probes; nightly verified backup (restoring into the cluster never run: OPS-6) |
| Functional but needs improvement | Diagnosis wording: the cause was named in 15 of 18 chaos experiments, but rated "confirmed" in only 2, and slow responses were never named; incident deduplication depends on whether pod names appear in the evidence; canary steps (20/60 instead of 10/25/50/100) and replica-count traffic split; correlation IDs (not end-to-end); security dashboard (no CVE or SBOM view) |
| Partially implemented | Helm (third-party charts only); GitOps (detection only, no controlled sync, no Git rollback); release approval (app only, not the platform); release history (app only); Terraform (no plan in CI, no recovery runbook); research evaluation (no baselines A–E); dependency vulnerability scanning (image scan only) |
| Implemented but failing | None known after 2 Dec. Not demonstrable this month: a full staging → production release of a generated app needs a CI-built project image, and GitHub Actions cannot build images until 1 January (Cloud Build runs CI for the platform meanwhile) |
| Missing | Baseline A (needs a human operator); repeated trials for baselines B–D; automatic posting of scan summaries to the CVE history; multi-tenant Phase 2 (namespace per workspace, RAG and monitoring isolation, browser GitHub sign-in) |
| Redundant or conflicting | ~~`kubernetes/platform/cloudbuild.yaml`~~ (removed 1 Dec; the trigger uses `deploy/gcp/cloudbuild.yaml`); `21_Vulnerabilities` duplicates `20_Security`; one failure records two incidents (alert path and healing path); `docs/OPERATIONS.md` sections marked historical |

This classification was made on 1 Dec and corrected on 17 Dec only where it overstated live evidence; several
"partially implemented" items have been completed since. The current status of each item is in the matrix
(section 6).

## 3. Gap analysis and implementation order

The order follows the specification's priorities: correctness, stability, CI/CD, security, infrastructure, observability, recovery, research, efficiency.

| # | Gap | Why it matters | Plan | Needs your approval? |
|---|---|---|---|---|
| G1 | Self-healing could not verify a recovered app (RBAC) | Correct rollbacks were reported as failed | **Done**: PR #13 merged and deployed; HTTP 503 and wrong output now heal live | — |
| G2 | Cached images never removed on the node (55 GB) | Disk grew 7 GB in a day | **Done**: PR #13; the deploy removed 12 unreferenced images, and disk fell from 63,731 to 55,558 MiB | — |
| G3 | Healing evidence had no metrics, business-check answer or change history | Evidence-grounded RCA | **Done**: business check and change history (PR #15); metrics (PR #23, verified live 1 Dec 11:10: 5 of 5 values in 4 of 4 runs). Stricter confirmed grade (PR #19). Slow-response signature in PR #24 | Merge #24 |
| G4 | Incident record lacked the spec 11 fields, retention and metadata filtering | Spec 11 field list | **Done**: PR #20 merged and deployed; 17 of 17 self-healing records in the chaos run carry category, severity, commit or digest, recovery time and lessons | — |
| G5 | No SBOM; exceptions had no expiry; thresholds hardcoded; no CVE data | Spec 7 | **Done**: exceptions with expiry and one thresholds file (PR #17); CycloneDX SBOM from the pinned Trivy in CI and Cloud Build (PR #33, `bomFormat: CycloneDX` seen in build `a5f0407c`); CVE history table, API and Vulnerabilities page (PR #33, #34). Builds do not post to the history yet (needs a scoped token) | Token for automatic posting |
| G6 | Chaos lab: no report file, no SIGTERM cleanup, no overlap lock, missing CPU / env / latency / probe / drift faults | Spec 12 protocol and safety | **Done** except probe and drift faults: PR #19 merged; 6 fault types × 3 rounds ran live with a JSON report | Probe and drift faults: merge |
| G7 | Canary 20/60 → 10/25/50/100; blue-green; availability and resource analysis; promotion approval; abort → incident | Spec 9 | **Implemented** (PR #39): steps 10/25/50/100 on 8 replicas, approval pause before 100, availability and memory analyses, blue-green Rollout, `NexoraRolloutAborted` → incident. Live run: section 4b | — |
| G8 | Artifact Registry had no cleanup policy (11.9 GB and growing) | Spends free-trial credit | **Done**: Terraform applied 1 Dec (keep newest 10 per image, delete older after 7 days). The dry run showed 0 deletions today; trimming starts 5 Dec | Approved and applied |
| G9 | Platform deployed on every `main` push with no human gate; no staging | Spec 3.3 and 3.4 approval | **Done**: platform builds need approval (1 Dec). Staging for user applications (PR #38): `nexora-staging` namespace live with quota, LimitRange and no-egress policy; production releases refused unless the same digest passed staging. First staging release needs the `ghcr-pull` secret and a bootstrap | Secret for first use |
| G10 | Terraform plan not in CI | Spec 10 | **Done**: keyless WIF, read-only identity. The CI plan passes and reports 1 in-place update (VM log-rotation metadata) | Approved and applied |
| G11 | No NEXORA Helm chart; GitOps cannot sync or roll back through Git | Spec 8 | **Implemented, not switched over** (PR #35): `charts/nexora` renders identically to `platform.yaml` (test), staging values, a manual-sync Argo CD Application confined to `nexora-platform-staging`, and `scripts/gitops_rollback.py` (dry run by default). Production still deploys through `deploy_on_vm.sh`; the Application has not been synced live | Decide the switch-over |
| G12 | Baselines A–E not run; no median or percentiles | Spec 16 | **Partly done**: E with 18 runs (section 4a); B, C, D one round each on 3 faults (section 4c); A not measured (needs a human). Repeated trials for B–D still needed (about 2–3 VM hours each) | Run time on the VM |
| G13 | Correlation IDs not end-to-end; logs not JSON | Spec 15 | **Done** (PR #30): verified live 1 Dec 15:29, an incoming `X-Request-ID` is echoed with a valid `traceparent`, and backend logs are JSON lines. Uvicorn access logs are not JSON | — |
| G14 | Platform backend uses `Recreate`, so every deploy has downtime | Spec 3.4 rolling updates | Inherent to SQLite on a ReadWriteOnce volume; documented as a limitation unless the database moves | Design decision |
| G15 | Stale and duplicate items | Maintainability | **Done**: `kubernetes/platform/cloudbuild.yaml` removed (PR #29); Security scans and Vulnerabilities pages now have distinct jobs (PR #34) | — |

## 4. Live evidence log (deployed system)

| When (UTC) | Scenario | Measured result |
|---|---|---|
| 30 Nov | Argo CD drift (manual edit of a managed ResourceQuota) | OutOfSync immediately; `NexoraConfigDrift` fired at 351 s; revert Synced in 1 s |
| 30 Nov (f2e88e2) | Chaos: OOM | Detected 85 s, `increase_memory`, healed 297 s (correct) |
| 30 Nov (f2e88e2) | Chaos: crash, bad image | Not detected (orphan-run bug); fixed in PR #8; re-run pending after PR #13 |
| 30 Nov (25b86af) | Duplicate alerts | 1 created, 0 duplicates, 1 refreshed, 1 resolved |
| 30 Nov (25b86af) | Failed heartbeat | Escalated to an incident in 35 s; cleared 60 s after recovery |
| 30 Nov (25b86af) | Ollama unavailable (NetworkPolicy) | Detected 45 s; circuit open at 120 s; deterministic diagnosis "confirmed", correct, 0.1 s; cleared 180 s |
| 30 Nov (25b86af) | Stalled generation | Watchdog did not cancel within 180 s; the worker restart sweep marked the job interrupted. Watchdog path unit-tested only → **VERIFIED AND FAILING (live)** |
| 30 Nov | Real alert to incident | MTTD 233 s |
| 30 Nov | Deploy gate | Refused CI-failed SHA `143eb6c`; superseded-build skip observed 4 times |
| 30 Nov | Terraform | 42 resources imported; second plan "No changes" |
| 1 Dec 00:00 (c22ffc8) | HTTP 503 | Detected 200 s (`NexoraHealingUnavailable`); plan `rollback` (correct); isolated validation passed; after approval `redeploy_failed` because `functional_health` and `functional_output` were Forbidden (RBAC, G1) |
| 1 Dec 00:00 (c22ffc8) | Wrong output despite HTTP 200 | Detected 130 s (`NexoraLabAppIncorrect`); plan `rollback` (correct); same RBAC failure; AI diagnosis "readiness probe failures" was **incorrect** (G3) |
| 1 Dec 00:03–00:23 | Failed CI/CD execution (controlled failing test on a throwaway branch) | CI failed 00:08:38; NEXORA `ci_failed` incident ≤ 302 s after CI finished; fix pushed 00:15:44, CI green 00:21:44, incident cleared ≤ 99 s later (60 s probe granularity); branch deleted |
| 1 Dec 00:30 | Canary, healthy release | Promoted in 173 s; success rate 1.0, p95 9.5 ms at every analysis |
| 1 Dec 00:33 | Canary, 30% error release | Aborted in 46 s (success rate 0.686 < 0.99); stable kept serving. Traffic weights not recorded by the script |
| 30 Nov 20:00 | Nightly backup | `"backup":"verified"` (SQLite and Chroma to GCS, re-downloaded, SQLite restore-tested) |
| 1 Dec | Image retention (dry run) | 12 unreferenced NEXORA images found; all 12 rollback targets kept |
| 1 Dec 06:40 (e1773db) | Deploy of #13 and #15 | Success. Image cleanup kept 14 and removed 12; disk 63,731 → 55,558 MiB. Watchdog recorded `verified-revision=28` at 06:40:58 (never written before) |
| 1 Dec 06:45 | HTTP 503 (re-test) | Detected 180 s; rollback; isolated validation passed; approved; **healed at 434 s, all 6 functional checks true** |
| 1 Dec 06:52 | Wrong output despite HTTP 200 (re-test) | Detected 150 s; rollback; **healed at 332 s, all checks true**. The model headline ("repeated restarts") was wrong but graded confirmed; stricter grade in PR #19 |
| 1 Dec 06:59 | Chaos OOM (re-test) | Correct `increase_memory` (128 → 256 Mi), validated. Verification **falsely failed** (`all_ready`: leftover crash-looping pod of the old ReplicaSet), and the revert overwrote the operator-restored baseline. Both are NEXORA bugs, fixed with regression tests in PR #19. The client script also timed out (60 s); fixed in PR #19 |
| 1 Dec 06:40 | Terraform apply (targeted, approved scope) | 1 imported, 10 added, 2 changed, 0 destroyed; VM excluded |
| 1 Dec 06:50 | Terraform plan in CI (keyless) | Passes; reports exactly 1 in-place update: VM startup metadata (log rotation) |
| 1 Dec | Trivy `expired_at` (pinned 0.69.3, real repository) | Exit 0 with current expiries; exit 1 with an expired one (PR #17) |
| 1 Dec | Kubelet log rotation | **Correction**: 10 MiB × 3 is in Terraform but was never applied to the VM. Live is the kubelet default (10 MiB × 5); `/var/log/pods` 8 MB |
| 1 Dec 07:35–09:19 (85233a5) | Chaos lab, 6 faults × 3 rounds, with approval | 18 of 18 detected, 18 correct remediation plans, 18 validated in isolation, 18 healed with all 6 post-deploy checks true, 18 cleanups verified (business answer `total: 20`). Details in section 4a |
| 1 Dec 09:30 | Incident records from that run | 23 new records: 17 from self-healing, each with category, severity, commit or digest, recovery time and lessons; 5 from Alertmanager and 1 from the diagnosis path, with category `unknown`. One CPU-throttling failure was merged into an earlier record (`occurrences` 2) because its evidence held no pod name |
| 1 Dec 09:35 | Prometheus metrics in healing evidence | **VERIFIED AND FAILING**: all 5 metrics read `unavailable` in all 18 runs. Reproduced from the backend pod: the pod pattern `chaos\-shop-…` gets HTTP 400 `unknown escape sequence`. The fixed pattern gets HTTP 200 (PR #23) |
| 1 Dec | Exceptions check in CI (`main`, b32b8d9) | Runs in `verify`: 2 Trivy and 1 Gitleaks exception, 0 problems |
| 1 Dec 11:09 (f791561) | Deploy of #22 and #23 (build `ad72f67d`, approved) | Success; digest verified, HTTP and functional self-test passed. Image cleanup: kept 16, removed 0; one removal timed out (non-fatal, retried next deploy) |
| 1 Dec 11:10–11:33 (f791561) | Chaos re-run after PR #23: CPU throttling and OOM, 2 rounds | 4 of 4 detected, correct plan, healed, cleaned up. **5 of 5 metrics measured in all 4 runs** (were 0 in 18). CPU incidents filed as `cpu_throttled` (throttled ratio 0.81–0.87). "Confirmed" 2 of 4. Detect mean 139.5 s, recover mean 341.2 s (n = 4). Report `chaos-f791561.json` |
| 1 Dec 11:40 | Stalled generation (re-check) | **Correction of the 30 Nov result.** A stale `running` row is marked `interrupted` by the idle generation worker in **1.0 s**, before the 30 s watchdog cycle; that is why the watchdog never cancelled it. The stalled job is recovered; the watchdog cancel is the backstop for a dead worker thread and stays unit-tested only. The experiment now reports which mechanism recovered the job (PR #24) |
| 1 Dec 11:40 | Slow-response diagnosis (root cause) | The business check's read timeout is wrapped in urllib3 `MaxRetryError`, so the evidence said `error: MaxRetryError` and never mentioned time; the model guessed "restarts" (0 of 3). Fix and `slow_response` signature in PR #24 |
| 1 Dec 12:20 (0b02f1e) | Deploy of #24 (build `607a6840`, approved) | Success; digest verified, self-test passed. Image cleanup kept 17, removed 1 (763 MB) |
| 1 Dec 12:21–12:44 (0b02f1e) | Live check of PR #24: slow responses and OOM, 2 rounds | 4 of 4 healed with the correct plan, 5 of 5 metrics each. **Incidents: 4 failures → 3 records, 0 alert-only duplicates**; the second slow response counted as a recurrence (`occurrences` 2); all 8 alert events linked to the run's incident. Slow responses filed as `slow_response` with "no answer within 10 s" in the evidence, but **the model headline still said "repeated restarts"** (graded probable; the measured cause is in the uncertainty note). OOM confirmed 2 of 2 |
| 1 Dec 13:15 (3c0756a) | Deploy of #26 (build `fedb3acf`, approved) | Success; digest verified, self-test passed. Image cleanup removed 1 (763 MB) |
| 1 Dec 13:16–13:29 (3c0756a) | Live check of PR #26: slow responses, 2 rounds | 2 of 2 healed (rollback, correct). **Headline is the measured cause in 2 of 2**: "The application responds too slowly: … no answer within the time limit", `headline_source` = measurement, graded confirmed; the model's "repeated restarts" kept as "AI's reading". Detect 151 / 131 s, recover 411 / 367 s |
| 1 Dec 13:15 | Side finding | The watchdog's vector-store check recorded a critical `vector_store_unavailable` incident during the 11:09 deploy and again during the 13:15 deploy (`occurrences` 2): the backend restart (`Recreate`) is reported as an outage |
| 1 Dec 14:13 (0ce26ac) | Deploy of #28 (Chroma opened one at a time) | No `vector_store_unavailable` event after the backend restart (previous deploys raised one each) |
| 1 Dec 14:40 | Terraform apply (approved): kubelet log rotation | 1 in-place change to the VM startup metadata, 0 added, 0 destroyed; active from the next VM boot |
| 1 Dec 14:46 (c26a0be) | Deploy of #29–#33 (build `a5f0407c`) | Success; Cloud Build log contains the CycloneDX SBOM (`bomFormat: CycloneDX`) |
| 1 Dec 14:48–15:01 (c26a0be) | New chaos faults (PR #31), 1 round | **probe-failure**: detected 191 s (`NexoraHealingUnavailable`), rollback (correct), healed 445 s; headline missed the cause (the 404 probe events were older than the newest 12 events read; fix PR #40). **config-drift**: detected 151 s (`NexoraLabAppIncorrect`), rollback, healed 338 s, headline the measured cause, confirmed. Both cleanups verified |
| 1 Dec 15:25 (1b044cf) | Deploy of #34–#39 (build `027e2bfc`) | Success; `nexora-staging` namespace, quota, LimitRange and no-egress policy created; blue-green Rollout and Services created; migration head `0008_release_environment` |
| 1 Dec 15:29 | Correlation IDs and JSON logs (PR #30) | Incoming `X-Request-ID: live-check-0001` echoed with a valid `traceparent`; backend log lines are JSON |
| 1 Dec 15:29 | Correlation signals (PR #32) | 5 Kubernetes Warning signals and 1 Argo CD OutOfSync signal recorded. **Open finding:** `nexora-cluster-config` is OutOfSync on 10 resources (monitoring ConfigMaps, log-shipper DaemonSet, alert rules, validation namespace objects, two NetworkPolicies, the Kyverno policy) while Healthy; not yet explained |
| 1 Dec 15:27–15:38 | Progressive delivery (PR #39), section 4b | Canary held at the approval gate, promoted on approval, 30%-error release aborted at 1/8 pods with stable serving; blue-green preview held, active switched only on approval, bad release aborted with active untouched. **Abort alert never fired** (phase is `Abort`, rule matched `Degraded`); fix PR #41 |
| 1 Dec 15:27–16:12 | Research baselines D, C, B (PR #36), section 4c | One round each of OOM, crash after rollout, bad image; baseline restored to E afterwards |
| 1 Dec 16:22 (841d80b) | Deploy of #40 and #41 (build `63b4d153`, approved) and canary re-run | All canary checks true; **`abort_alert_fired: true`** (was false). Incident #71 opened for the persisting blue-green abort; the canary's own abort, restored by the script within seconds, was not delivered within Alertmanager's grouping window, so it opened no incident |
| 1 Dec 16:27 | GitHub Actions stopped | Every job "not started because recent account payments have failed or your spending limit needs to be increased" (GitHub Free, December allowance used, budget $0). The deploy gate refused all new commits. PR #44: the build now runs the same verify checks itself when GitHub started no job (verified in the pinned image: 711 passed) |
| 1 Dec 16:30 | Multi-tenant Phase 1 (PR #43), local | Developer self-registration, hashed personal tokens, workspace isolation in the data layer, GitHub device flow with the NEXORA STUDIO OAuth App, `nexora` CLI checked end to end against a real backend; 727 tests with #44. Not deployed yet |
| 1 Dec 17:18 (77a2bce) | First build with CI in Cloud Build (`4f8409d0`) | GitHub run classified `not_run`; security exceptions, AST, ruff, pytest and Bandit passed in the build; the new Gitleaks file scan then **failed closed** on two false positives (PromQL label, public OAuth client ID), so nothing deployed. Fixed in PR #46 (file-mode exceptions; a planted token is still caught) |
| 1 Dec 17:41 (7ecd148) | Deploy of Phase 1 (build `ac588de2`) | CI in the build passed, Gitleaks "no leaks found", backend rolled out, `nexora-account-api-node` created |
| 1 Dec 17:44 | Caddy: account routes published (approved) | Terraform: 1 in-place change to the startup script; live Caddyfile validated and reloaded. `/api/auth/whoami` → backend JSON 401; `/api/projects`, `/api/audit` still answer Studio, not the API |
| 1 Dec 17:45 | Argo CD `nexora-cluster-config` sync (requested) | `kubectl diff` of all six tracked files showed no content difference (only Argo's tracking metadata); one-time sync with prune off: Succeeded, Synced, Healthy, 0 resources out of sync; sync policy still manual. Log shipper 1/1, Kyverno policy ready, platform 1/1 afterwards |
| 1 Dec 17:45 | Phase 1 live test over the public URL with `nexora` | Owner signed in on a laptop profile (platform owner, workspace 1); a developer registered on their own (`live-dev-e85e63`, workspace 2, admin, not platform owner); token create/list/revoke; GitHub device flow issued a code (device code kept server-side); inside the VM: developer project in workspace 2, owner and developer each get 404 on the other's project, developer 403 on audit and backups, anonymous sees no projects; signed-out token answers 401. The test account remains with all tokens revoked |
| 2 Dec 00:50 IST | Read-only audit of every Studio read endpoint (owner) | 34 parameter-free GET endpoints answer 200 (one needs parameters); self-test passed; GitOps Synced. Found: no app release target (`nexora-app`) and no registry pull secret, so app releases could not work |
| 2 Dec (owner-approved) | Studio clean-up (PR #48, build `532bbfa9`) | Nagios tab and stub removed (endpoint 404); "Explore logs" opens Cloud Logging, traces link removed; sign-in hints for tokenless visitors; workspace accounts see only their pages (`/api/access` reports `platform`); uvicorn request logs are JSON (verified in pod logs) |
| 2 Dec | App release targets | Owner stored a read-only `ghcr-pull` secret; `nexora-app` created in `nexora-staging` and `nexora` pinned to the CI-built image digest; both 1/1 Ready, health 200, listed healthy |
| 2 Dec | Release preflight bug (PR #49) | `registry_access` read a non-existent `gh.client`, so every release was refused. After the fix, live preflight passes all 6 checks (trusted image, registry access, cluster, permissions, surge capacity, pull secret) |
| 2 Dec (PR #48, #50, build `d2d073f9`) | Benchmarks shows recorded results | `docs/research/results.json` (reports from the VM, unchanged) shipped in the image after a `.dockerignore` fix; live endpoint: 8 reports, baselines B, C, D, E |

## 4a. Chaos experiments: 18 runs on complete NEXORA

Run on `main` at `85233a5` (PRs #17, #19 and #20 deployed), 1 Dec 07:35–09:19 UTC, with
`scripts/chaos_lab.py --confirm --repeat 3 --approve`. Report on the VM:
`/var/lib/nexora/experiments/chaos-85233a5.json`. Times are seconds from injection. "Recovered" means
recovered with every post-deploy check true. A human approval sits inside every recovery time: the
script approves as soon as a run reaches `awaiting_approval`.

| Fault | Detected (3 rounds) | Remediation | Recovered (3 rounds) | Cause named in diagnosis | "Confirmed" |
|---|---|---|---|---|---|
| OOM | 105, 85, 85 | `increase_memory` ×3 (correct) | 312, 287, 292 | 3 of 3 | 2 of 3 |
| Crash after rollout | 181, 156, 115 | `rollback` ×3 (correct) | 387, 357, 322 | 3 of 3 | 0 |
| Bad image | 85, 95, 90 | `rollback` ×3 (correct) | 307, 322, 307 | 3 of 3 | 0 |
| Invalid environment variable | 105, 186, 111 | `rollback` ×3 (correct) | 307, 387, 302 | 3 of 3 | 0 |
| CPU throttling | 186, 186, 191 | `increase_cpu` ×3 (correct) | 372, 373, 383 | 3 of 3 | 0 |
| Slow responses | 150, 151, 151 | `rollback` ×3 (correct) | 377, 381, 384 | **0 of 3** | 0 |

| Statistic (n = 18) | Mean | Median | Std dev | p90 | Min | Max |
|---|---|---|---|---|---|---|
| Time to detect (s) | 134.1 | 132.5 | 40.7 | 186 | 85 | 191 |
| Time to recover (s) | 342.2 | 339.5 | 38.2 | 384 | 287 | 387 |

Findings, failures included:

- **Recovery is reliable on these faults.** Every plan was correct and every fix healed. Neither of the two NEXORA bugs found that morning (leftover-pod verification, revert overwriting a newer change) recurred.
- **Diagnosis wording is weaker than remediation.** The cause appears in the diagnosis in 15 of 18 runs. In all three slow-response runs the model said "repeated restarts", which is wrong. Only 2 diagnoses met the stricter "confirmed" grade.
- **Metrics were missing from every diagnosis** (G3, PR #23). The three CPU-throttling incidents were therefore filed as `recent_change` or `unavailable`, never `cpu_throttled`, whose signature needs the measured ratio. After PR #23 the re-run filed both CPU failures as `cpu_throttled` with 5 of 5 metrics measured (section 4).
- **Slow responses were never diagnosed** because the timeout reached the evidence as `MaxRetryError` (PR #24). The report's old `metrics: true` only meant the metrics line existed; PR #23 counts measured values instead.
- **Memory recall did not separate the rounds.** Each run recalled 3 earlier incidents, round 1 included, because the store already held incidents from earlier days. This run does not measure a learning effect.
- **Detection time is mostly the alert rules' `for:` windows**, not NEXORA's code: 30 s for CrashLoopBackOff and ImagePullBackOff, 2 m for unavailable replicas and for CPU throttling (over a 2 m rate). Add Prometheus scrape and evaluation intervals and the Alertmanager group wait.

## 4b. Progressive delivery (live, 1 Dec 15:27–15:38 UTC, main 1b044cf)

`scripts/progressive_delivery.py --mode all`. Traffic is split by pod count (no traffic router): 10/25/50/100
are 1/8, 2/8, 4/8 and 8/8 pods.

| Check | Canary | Blue-green |
|---|---|---|
| Good release waits for human approval | Held at the gate (50 %) for 215 s until promoted | Preview held after pre-promotion analysis until promoted |
| Promotion on approval | Healthy 71 s after approval | Active switched 5 s after approval |
| 30 %-error release | Aborted by `success-rate` analysis at 1/8 pods; stable kept serving | Aborted by pre-promotion analysis; active Service untouched |
| Abort → `NexoraRolloutAborted` → incident | **Failed**: alert never fired | **Failed**: alert never fired |

Cause of the failure: `rollout_info` reported phases Progressing, Paused, **Abort** and Completed; the rule
selected only `Degraded`. Fix in PR #41, live re-run pending.

## 4c. Research baselines (live, 1 Dec 15:27–16:12 UTC, main 1b044cf, 1 round per fault)

Same chaos lab, same faults (OOM, crash after rollout, bad image), switched at runtime with
`PUT /api/research/baseline` (PR #36). Baseline E figures are the same three faults from section 4a (3 rounds
each, main 85233a5, earlier the same day), so code version and time differ. **n = 3 per baseline (n = 9 for E):
indicative only, not statistically significant.**

| Baseline | Detected | Correct plan | Recovered | Detect mean / median (s) | Recover mean / median (s) | Headline names the cause |
|---|---|---|---|---|---|---|
| A — manual recovery | not measured: needs a human operator; not simulated | | | | | |
| B — Kubernetes only | 1 of 3 healing runs recorded (OOM at 79 s); NEXORA acted 0 times | n/a | **0 of 3** within 300 s (fault observed in all 3) | — | — | n/a |
| C — AI, no RAG | 3 of 3 | 3 of 3 | 3 of 3 | 102.7 / 96 | 278.7 / 277 | **3 of 3** (all graded confirmed) |
| D — AI + RAG | 3 of 3 | 3 of 3 | 3 of 3 | 102.7 / 101 | 299.0 / 298 | 1 of 3 (OOM and bad image headlined "CrashLoopBackOff"; graded probable) |
| E — complete NEXORA | 9 of 9 | 9 of 9 | 9 of 9 | 110.8 / 95 | 321.4 / 312 | see section 4a |

Observations, not conclusions:

- **Without NEXORA (B) nothing recovered**: Kubernetes restarts alone did not fix any of the three faults within
  300 s. In B only the OOM run was recorded as detected: alerts from the previous unrepaired fault were still
  open, so later alerts refreshed them instead of opening runs. B detection is therefore not comparable.
- **Recovery time is dominated by the fixed protocol** (alert `for:` windows, isolated validation, approval,
  30 s observation), so C, D and E differ by tens of seconds, within the variation seen in section 4a.
- **D's headlines were worse than C's.** D recalled 3 past incidents per run, whose headlines said "repeated
  restarts"; C recalled none. Plausible but unproven explanation: recalled history biased the model. Needs
  repeated trials before any claim.
- E ran before PR #26 (measured-cause headline) and with metrics missing (fixed in PR #23), so E's diagnosis
  row is not comparable to C and D either.

Reproduce: `scripts/chaos_lab.py --baseline {B,C,D,E} --faults oom,crash-after-rollout,bad-image --confirm`
(`--approve` for C/D/E, `--recovery-window 300` for B), on the VM with `NEXORA_API` and an operator
`NEXORA_TOKEN`. Reports: `/var/lib/nexora/experiments/chaos-baseline-{B,C,D}.json`.

## 4d. Code-only changes, 10 Dec (PRs #58–#66, merged 10 Dec)

Each PR is based on `main` at `4633ccf`; together they pass 876 tests (8 skipped) with Ruff clean. When this
section was written nothing here had run against the deployed system: the VM was not reachable (expired `gcloud`
sign-in) and GitHub Actions cannot run until 1 January. All nine PRs were merged on 10 Dec and deploy with every
release since. Rows they change stay IMPLEMENTED BUT UNVERIFIED until they run live; DEP-10, DEP-11 and CD-9 ran
live on 16–17 Dec (section 4e).

| PR | Requirement | Change | Evidence so far |
|---|---|---|---|
| #58 | Spec 15, F8 monitoring | Filtered remote write to Grafana Cloud when the `nexora-grafana-cloud-token` secret exists | `helm template` renders it; no token yet, so no sample has reached Grafana Cloud |
| #59 | SD-6 | Placeholder, stub and constant-response detection in the static check | 11 unit cases; all five starter templates clean |
| #60 | F2-2 | Trivy scan of Python requirements and lock files, same rule and exceptions as the image scan | Pinned Trivy run locally on 10 Dec: 0 findings at the rule; planted vulnerable package fails; exception passes until expiry. chromadb 1.5.9 has 2 critical and 2 high CVEs with no fix (below the gate) |
| #61 | CI-6, STB-6 | Integration tests in GitHub CI and Cloud Build; tests needing a cluster, credentials or the ML stack marked `live` | Selected test passed locally, also in a local copy of the Cloud Build step |
| #62 | F6-5 | Knowledge-base version and embedding model on every document; version-safe search; reindex; retrieval evaluation script | Fixture run (20 incidents, 12 queries, real MiniLM and ChromaDB): recall@5 0.86, MRR 0.875; no untrusted fix in trusted results. Not run on the live collection |
| #63 | F1-13 | Database connectivity, probe failure and CI failure diagnoses from evidence | Unit-tested only |
| #64 | F1-5, FC-3 | Severity from evidence with a stored reason; model loop and malformed-output watchdog events | Unit-tested only |
| #65 | DEP-10, DEP-11, CD-9 | Platform rollback to the last verified release; every platform deploy recorded and shown | Unit-tested; the deploy script path with a stand-in `kubectl` |
| #66 | F5-6 | Terraform recovery runbook | Checked against the repository by tests; no step ever run |

Merge order: #63, then #64, then #65 (each contains the previous one; migrations 0010 and 0011 chain). The rest are independent.

## 4e. Live verification, 16–17 Dec

### Deploys and live checks (16–17 Dec)

| Check | Result |
| --- | --- |
| Platform deploys | `665eb7d` (revision 35), `57bf0db` (revision 36) and `51eb642` deployed successfully through the approval-gated Cloud Build trigger |
| Fencing (PR #73) | Fence tokens claimed on the Deployments in those deploys |
| Rollback target (PR #65) | The last verified release was used as the rollback target. None of the deploys failed, so **no automatic platform rollback has happened live** |
| Release journal (PRs #65, #73) | `started` entries written before the first change; outcomes recorded |
| Database | Migrated to `0013_job_lifecycle` |
| New endpoints | `/api/platform-releases` and `/api/incidents/memory/version` exist and answer 401 without a token |
| Unauthenticated reads on the internal port | `GET /api/projects` and `GET /api/validation-runs/{id}` answer without a token on the backend's internal port. This is the existing design; the backend is not reachable from the internet (only Studio and Grafana are exposed) |

Evidence for these checks: the Cloud Build logs of the three deploy builds, the VM release journal
`/var/lib/nexora/platform-releases.jsonl` and `GET /api/platform-releases`. They are not copied into this
repository.

### Findings and fixes

| PR | Status | Found by | Finding | Fix |
| --- | --- | --- | --- | --- |
| #78 | merged | the deploy's CI on Cloud Build (deploy of `46b6777` stopped) | `keep_alive` compared `time.monotonic()` with a default of 0; on a freshly booted machine a due Lease renewal was skipped | "never renewed" is `None` and always renews; a test pins the just-booted case |
| #79 | merged | the deploy's image scan | `shadow` packages with CVE-2026-150246 (HIGH, fixed) in the 15 Dec Debian snapshot | snapshot moved to 16 Dec. Earlier moves for the same reason: #68 (11 Dec: glibc, OpenSSL) and #74 (15 Dec: Chromium) |
| #80 | merged | the first live trial attempt (16 Dec, before run 1) | `keep_alive` renewed a Lease nobody held; a leftover `ProgressDeadlineExceeded` condition rejected the next healthy wait; trial instructions used `kubectl run` (refused by Kyverno) and a fixture that was not in the repository | keep-alive only for a held Lease; the stale condition is ignored; trial fixture and runner manifests added |
| #81 | merged | the second live trial attempt (16 Dec, after #80 was deployed) | the rollout wait and the verifier stopped on Kubernetes' progress-deadline condition, which can outlive the rollout | the wait runs to health or its timeout; the condition is kept as classifier evidence only |
| #82 | merged 17 Dec (`7c72c7e`) | preparing and running the trial runs of 17 Dec | trial harness without a fence; `fencing.refused` with a missing token; readiness faults labelled `startup_timeout`; no reason recorded for a failed restore; restores judged with pods of the replaced release | harness claims a fence; `fencing.refused` handles a missing token; classifier rule for HTTP-error startup-probe answers; restore reasons recorded with evidence; stability window and readiness judged by the release's own pods (terminating or leaving pods of the replaced release ignored); harness post-restore check aligned with the verifier |
| #83 | merged 17 Dec (`f2c249e`) | the first live generation benchmark run (`20261217T092827Z`) | the benchmark runner waited for job status `completed`; since #77 a saved job ends `awaiting_approval` or `review_blocked`, so it recorded a timeout and cancelled a job that had succeeded | the runner recognises the new end states; tests for each |

### Rollout trial runs (17 Dec)

Seven runs on the VM (`nexora-ablation`, production phased deadlines 90/15/15 s, warm image, seed 42, availability
probe on, 5 trials per scenario), with the harness and backend code of PR #82 copied into the runner Pod. Runs 3
to 3d added `qwen2.5-coder:7b` inference load. Raw files, per-run READMEs and the full tables (per-class accuracy,
time-to-ready, recovery): [docs/research/rollout-trials/README.md](research/rollout-trials/README.md).

| Run | Run id | Harness commit | Healthy accepted / rejected | Faulty accepted / rejected | FRR (Wilson 95%) | FAR (Wilson 95%) | Classes correct | `rollback_failed` | Downtime |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `20261217T052929Z` | `dffda27` | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 17/20 | 3 | 0 s (20/20 probed) |
| 1b | `20261217T055603Z` | `3021992` | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 20/20 | 2 | 0 s (20/20) |
| 2 | `20261217T062340Z` | `9c24136` | 10 / 0 | 0 / 25 | 0/10 (0.0–0.2775) | 0/25 (0.0–0.1332) | 35/35 | 0 | 0 s (35/35) |
| 3 | `20261217T070640Z` | `9c24136` | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 20/20 | 5 | 0 s (20/20) |
| 3b | `20261217T074417Z` | `609ae46` | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 20/20 | 3 | 0 s (20/20) |
| 3c | `20261217T082345Z` | `741934e` | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 20/20 | 3 | 0 s (20/20) |
| 3d | `20261217T085716Z` | `f5a30a7` | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 20/20 | 0 | 0 s (20/20) |
| Pooled 1b + 2 + 3d | — | — | 20 / 0 | 0 / 55 | 0/20 (0.0–0.1611) | 0/55 (0.0–0.0653) | 75/75 | 2 | 0 s (75/75) |

- Every `rollback_failed` was a readiness-fault restore; each run's fix is listed in the index. In run 3d all 15
  restores were accepted by the verifier, but its recovery statistic covers 11 of 15: the harness's own
  post-restore check was stricter than the verifier (fixed afterwards in PR #82 commit `7a0a89b`).
- Recovery duration (patch to a restored, verified previous template; includes detection) is not downtime. Per-run
  means 65.8349 to 75.6069 s. Downtime was measured by polling the Service every 0.5 s: 0 failed samples in every
  run (one replica, `maxUnavailable: 0`, so the old replica kept serving).
- The 24 Nov run (`20261124T170837Z`, one 12 s deadline, 3 of 5 healthy candidates rejected) is unchanged.

### Spec work of 15 Dec (PRs #71–#77, merged 16 Dec)

The rows are in the matrix under [3.6](#36-spec-work-of-15-dec-prs-7177). Generation benchmark, run
[`20261217T095319Z`](research/generation-benchmark/20261217T095319Z/README.md): 22 specs, one attempt each, against
the deployed NEXORA with `qwen2.5-coder:7b` on CPU. **2/22 passed every stage (9.1%, 95% Wilson 2.5–27.8%)**;
16 failed the independent acceptance tests at runtime, 2 were blocked by NEXORA's static findings, 2 timed out in
generation, 0 were rejected at approval. Full-stack web 1/12, API-only 1/10. Median server generation time 292.5 s.
The first run (`20261217T092827Z`) was aborted by a runner bug (job states of PR #77), fixed in PR #83.

### Still not verified live

- An automatic rollback of the platform by `deploy_on_vm.sh`: it has never been triggered live.
- Restoring a backup into the cluster (runbook section 5.3); only the nightly scratch-file restore runs.
- The fencing drills in `docs/KUBERNETES_VERIFICATION.md` (concurrent releases, stale writer, superseded restore,
  SIGKILL takeover).
- An application release through `POST /api/deployments/{name}/release` with the phased verifier (the trials used a
  fixture Deployment) and any trial run with PR #82 merged.
- Grafana Cloud remote write (no `nexora-grafana-cloud-token` secret) and external alert notification.

## 5. Resource utilization and cost

Snapshots (`kubectl top`; single samples, not averages):

| Measure | Before Feature 8 (30 Nov 22:06) | After Feature 8 (1 Dec 00:21) |
|---|---|---|
| Node CPU | 288m (3%) | 276m (3%) |
| Node memory | 11820 Mi (36%) | 12308 Mi (38%) |
| VM memory used / total | 10734 / 32087 MiB | 11492 / 32087 MiB |
| Disk used / total | 56729 / 98122 MiB | 63731 / 98122 MiB (cached images, G2) |
| `monitoring` | 31m, 1439 Mi | 38m, 1416 Mi |
| `kyverno` | 11m, 453 Mi | 13m, 367 Mi |
| `argocd` | 7m, 224 Mi | 7m, 237 Mi |
| `argo-rollouts` | 2m, 25 Mi | 2m, 29 Mi |
| `nexora` (incl. Ollama) | 8m, 6094 Mi | 8m, 6352 Mi |
| `nexora-delivery` | 42m, 185 Mi | 45m, 184 Mi |
| `nexora-chaos` | 2m, 32 Mi | 2m, 33 Mi |
| `kube-system` | 10m, 210 Mi | 12m, 152 Mi |
| journald | — | 60.7 MB (cap 500 MB) |

The chaos lab was running during the "before" sample. Memory differences inside a few hundred MiB are within the variation of Ollama's model cache.

**Cost impact:**
- Features 1–8 added no billable cloud resources. Every controller runs on the existing VM, and Terraform shows no new paid resource.
- Two items consume free-trial credit and grow with use:
  - Artifact Registry storage: 11.9 GB, about 0.9 GB per release, no cleanup policy (G8);
  - the backup bucket (30-day lifecycle rule).
- Logs ship to Cloud Logging with 30-day retention.
- A budget alert resource exists in Terraform (`nexora-credit-burn`).

## 6. Requirement traceability matrix

Columns:
- **Status**: the status from the legend at the top of this document.
- **Implementation**: source files and API endpoints.
- **Tests**: automated tests.
- **Evidence**: observed output, where something was observed.

Expected output is the requirement itself.

### 3.1 Software development

| ID | Requirement | Status | Implementation | Tests | Evidence / limitation |
|---|---|---|---|---|---|
| SD-1 | AI writes functional app code | IMPLEMENTED BUT UNVERIFIED (this audit) | `backend/services/generator_service.py`, `POST /api/generation-jobs` (the synchronous `POST /api/generate` is retired: 410) | `test_generator.py`, `test_workflow.py` | Earlier sessions generated apps and ran them; not re-run in this audit |
| SD-2 | Validate generated code before accepting | IMPLEMENTED BUT UNVERIFIED | `api/projects.py:44-60` (AST, Ruff, Bandit), `artifact_validation.py` (isolated K8s Job: pytest, HTTP, examples) | `test_ast.py`, `test_workflow.py` | Integration-marked runtime tests are never run in CI |
| SD-3 | Updates and feature modifications | PARTIALLY IMPLEMENTED | `diagnostics.py:73-93`, `repositories.py:411-456` | `test_repository_developer_flow.py` | No "add a feature to an existing project"; repo suggestions only get `compile()` |
| SD-4 | Version-controlled source | IMPLEMENTED BUT UNVERIFIED | `github_service.py:148-209` (branch, commit, PR on the exact approved hash) | `test_github.py` | — |
| SD-5 | Generate unit and integration tests | IMPLEMENTED BUT UNVERIFIED | `generator_service.py:85-152` (deterministic tests from acceptance checks) | `test_web_generation.py` | Template-based, not AI-authored |
| SD-6 | Detect placeholder / hardcoded / incomplete output | IMPLEMENTED BUT UNVERIFIED (PR #59) | `ast_service.placeholder_findings` in the static check; blocks approval and drives generation repair | `test_placeholder_check.py` | Heuristic: a handler that reads its input but computes the wrong answer is not caught |
| SD-7 | Output satisfies the user's requirements | IMPLEMENTED BUT UNVERIFIED | Route scope, static contract, runtime examples | `test_ci_smoke.py` | — |

### 3.2 Continuous integration

| ID | Requirement | Status | Implementation | Tests | Evidence / limitation |
|---|---|---|---|---|---|
| CI-1 | Trigger on every push and PR | VERIFIED AND PASSING | `.github/workflows/ci.yml` | `test_ci_runs_on_every_commit…` | Throwaway branch push triggered run 46542017054 |
| CI-2 | Syntax and AST structural analysis | VERIFIED AND PASSING | `scripts/ast_check.py` | `test_ast_gate_still_rejects_dynamic_execution` | Runs on every CI run |
| CI-3 | Lint and static analysis | VERIFIED AND PASSING | `ruff check .`, Bandit | CI | Bandit blocks HIGH only |
| CI-4 | Security checks | VERIFIED AND PASSING | Trivy config and image, Gitleaks, Kyverno CLI | `test_cloud_build_and_publish_require_all_security_gates` | — |
| CI-5 | Reproducible pinned dependencies | VERIFIED AND PASSING | `--require-hashes`; images and actions pinned by digest | `test_ci_audit.py` | — |
| CI-6 | Unit and integration tests | IMPLEMENTED BUT UNVERIFIED (PR #61) | `pytest -m 'not integration'`, then `-m 'integration and not live'` in ci.yml and Cloud Build | `test_ci_audit.py` | Cluster, credential and ML-stack tests (`live`) still run only by hand |
| CI-7 | Build application and container images | VERIFIED AND PASSING (demo app) / PARTIALLY IMPLEMENTED (platform) | `ci.yml:87-107`, `verify_containers.sh` | `test_ci_smoke.py` | Platform images are built and scanned but not health-tested in CI |
| CI-8 | Structured test and build reports | PARTIALLY IMPLEMENTED | JUnit, `events.jsonl`, scan JSON as `ci-evidence-*` artifacts | `test_failed_command_is_not_retried…` | No reporter or annotations; 7-day retention |
| CI-9 | Failed or insecure builds blocked | VERIFIED AND PASSING | `publish` needs all jobs; `github_gate.py` | `test_ci_audit.py` | Gate refused `143eb6c` |
| CI-10 | Build tied to exact commit SHA | VERIFIED AND PASSING | `github_gate.py`, SHA tags | `test_cloud_ci_gate_rejects_wrong_provenance` | — |
| CI-11 | Immutable traceable artifacts | PARTIALLY IMPLEMENTED | Artifact Registry digest at push | — | GHCR referenced by tag; the platform image is a Cloud Build rebuild, not the CI bytes |

### 3.3 Continuous delivery

| ID | Requirement | Status | Implementation | Tests | Evidence / limitation |
|---|---|---|---|---|---|
| CD-1 | Package and build production images | VERIFIED AND PASSING | `deploy/gcp/cloudbuild.yaml` | `test_ci_audit.py` | Deploy of c22ffc8 succeeded |
| CD-2 | Scan images for vulnerabilities | VERIFIED AND PASSING | Trivy HIGH, CRITICAL, `--ignore-unfixed`, before push | same | Unfixed CVEs never block |
| CD-3 | Immutable digests | VERIFIED AND PASSING (platform) / PARTIALLY IMPLEMENTED (app) | `deploy_on_vm.sh:10-12`, `verify_rollout.py` | `test_live_digest_and_http_are_both_required` | App delivery uses the SHA tag |
| CD-4 | SBOM | VERIFIED AND PASSING (Cloud Build) | Trivy `convert --format cyclonedx` in `ci.yml` and `deploy/gcp/cloudbuild.yaml` | `test_scan_history.py` | CycloneDX output in build `a5f0407c`; builds keep it in the log, no bucket |
| CD-5 | Publish to the existing registry | VERIFIED AND PASSING | Artifact Registry and GHCR | `test_publish_retries_only_the_registry_read_after_write` | No signing |
| CD-6 | Generate and validate manifests | VERIFIED AND PASSING | Kyverno CLI with negative fixtures, `trivy config`, strict kubeconform schemas (`scripts/ci/kubeconform.sh`, K3s 1.37.2 and CRD schemas pinned by commit); the Cloud Build fallback runs all three (`scripts/ci/cloud_ci.sh`) | `test_admission_policies_cover_every_workload_kind…`, `test_fallback_gates_match_ci_yml` | kubeconform passed locally (112 resources in `kubernetes/`, 125 with the rendered chart); since PR #75 it is part of the Cloud Build CI (row S15-7); not yet run on GitHub |
| CD-7 | Staging and production configurations | IMPLEMENTED BUT UNVERIFIED (release path) / VERIFIED AND PASSING (namespace) | `backend/services/environments.py`, `kubernetes/staging.yaml` | `test_staging_environment.py` | Namespace, quota and policy live; no staging release run yet |
| CD-8 | Release approval gate | VERIFIED AND PASSING | App: `deployments.py:111-189`; platform: Cloud Build trigger `approval_config` | `test_registry_retention_and_release_approval_are_declared` | Builds observed PENDING until approved |
| CD-9 | Release history and traceability | VERIFIED AND PASSING (platform, live 16–17 Dec) | App: `Deployment`, `RollbackEvent` tables, `/api/deployment-history`; platform: `/api/platform-releases` and the VM journal | `test_delivery.py`, `test_platform_release_history.py` | Section 4e: the deploys of `665eb7d`, `57bf0db` and `51eb642` wrote journal entries (`/var/lib/nexora/platform-releases.jsonl` on the VM, `GET /api/platform-releases`); evidence stays on the VM and in Cloud Build logs |

### 3.4 Continuous deployment and release management

| ID | Requirement | Status | Implementation | Tests | Evidence / limitation |
|---|---|---|---|---|---|
| DEP-1 | Deploy after required approvals | VERIFIED AND PASSING | App and platform both approval-gated | `test_delivery.py`, `test_terraform_plan_ci.py` | Platform gate added 1 Dec |
| DEP-2 | Deploy immutable digests | VERIFIED AND PASSING (platform) | `deploy_on_vm.sh` | `test_ci_audit.py` | — |
| DEP-3 | Infrastructure, permission and resource preflight | IMPLEMENTED BUT UNVERIFIED (app) / PARTIALLY IMPLEMENTED (platform) | `preflight_service.py`; VM RUNNING check | `test_failed_preflight_never_starts_release` | — |
| DEP-4 | Prevent concurrent deployments | VERIFIED AND PASSING (Lease, flock, fence claim) / IMPLEMENTED BUT UNVERIFIED (refusing a stale or concurrent writer) | Lease `platform_lease.py` plus flock; fence tokens (PR #73) | `test_live_lease_refuses_before_any_cluster_change`, `test_platform_fencing.py`, `test_fenced_recovery.py` | Lease acquired and released in the c22ffc8 deploy; fence tokens claimed in the 16–17 Dec deploys (section 4e). The fencing drills (concurrent releases, stale writer, superseded restore) have not been run |
| DEP-5 | Readiness and liveness checks | VERIFIED AND PASSING | `platform.yaml` probes | `test_platform_ops.py` | Frontend has readiness only |
| DEP-6 | Health and functional correctness after deploy | VERIFIED AND PASSING | `verify_rollout.py` → `/api/selftest` (4 checks) | `test_live_digest_and_http_are_both_required` | Self-test is shallow |
| DEP-7 | Rolling updates | PARTIALLY IMPLEMENTED | App RollingUpdate; platform backend `Recreate` | — | G14 |
| DEP-8 | Progressive deployment | VERIFIED AND PASSING (lab app) | Argo Rollouts canary | `test_progressive_delivery_promotes_only_on_healthy_metrics` | Not used for the platform |
| DEP-9 | Detect unsuccessful deployments | VERIFIED AND PASSING | `deploy_on_vm.sh` `on_exit`; application releases: phased verifier and classifier (PR #71) | `test_failed_rollout_restores_templates…`, `test_rollout_verification.py` | Application verifier on a fixture: 155 live trials, every accept/reject correct (`docs/research/rollout-trials/README.md`), run with the PR #82 code |
| DEP-10 | Restore the last verified healthy release | VERIFIED AND PASSING (platform: target selection, live 16–17 Dec) / IMPLEMENTED BUT UNVERIFIED (platform: the automatic rollback itself) | Platform restores the `nexora.ai/verified-revision` release, else the previous template (logged); lab healing restores the verified revision (recorded live, revision 28) | `test_rollback_targets_the_last_verified_release…`, `test_platform_release_history.py` | Section 4e: the deploys of `665eb7d`, `57bf0db` and `51eb642` chose the last verified release as their rollback target, under a fence, with a `started` journal entry. None of them failed, so **a live automatic rollback of the platform has still not happened** |
| DEP-11 | Record deployment outcomes | VERIFIED AND PASSING (platform, live 16–17 Dec) | App DB; platform deploys recorded with commit, digest, times, result and rollback target | `test_platform_release_history.py` | Section 4e: outcomes of the 16–17 Dec deploys recorded (`/var/lib/nexora/platform-releases.jsonl`, `GET /api/platform-releases`). Only success outcomes have been recorded live. Runs refused by the lease or lock stay in Cloud Build logs only |

### 3.5 Operations and SRE

| ID | Requirement | Status | Implementation | Tests | Evidence / limitation |
|---|---|---|---|---|---|
| OPS-1 | Monitor CPU, memory, storage, network | VERIFIED AND PASSING | node-exporter, cAdvisor, operations dashboard | `test_operations_dashboard_*` | No CPU or network alerts |
| OPS-2 | Response time and error rate | VERIFIED AND PASSING | `nexora_http_*`, alerts HighLatency and HighErrorRate | `test_monitoring_*` | — |
| OPS-3 | Collect and analyze application logs | VERIFIED AND PASSING | Fluent Bit → Cloud Logging (30 d); diagnosis reads pod logs | `test_platform_ops.py` | `nexora-chaos` logs not shipped |
| OPS-4 | Collect Kubernetes events | VERIFIED AND PASSING | Healing evidence; since PR #32 a watchdog check records Warning events as correlation signals (live) | `test_incident_correlation.py` | — |
| OPS-5 | Meaningful alerts | VERIFIED AND PASSING | `operations-alerts.yaml`, lab rules, Alertmanager global route | `test_platform_ops.py` | — |
| OPS-6 | Backups and restoration | VERIFIED AND PASSING (nightly off-VM backup with a scratch-file restore test) / IMPLEMENTED BUT UNVERIFIED (restoring into the cluster) | `backup.sh`, systemd timer, `scripts/restore_backup.py`, `docs/TERRAFORM_RECOVERY_RUNBOOK.md` section 5.3 | `test_backup_is_copied_off_vm_and_restore_tested` | `"backup":"verified"` observed 30 Nov (section 4). The in-cluster restore of runbook 5.3 has never been run live. Chroma restore checked with `tar tzf` only |
| OPS-7 | Failure detection and diagnosis | VERIFIED AND PASSING (detection) / PARTIALLY IMPLEMENTED (diagnosis wording) | Alerts, watchdog, `rag_service` | `test_self_healing.py`, `test_healing_evidence.py` | Metrics, business answer and rollout change are in evidence (#15); headline grading fix in #19 |
| OPS-8 | Automated recovery and rollback | VERIFIED AND PASSING (HTTP 503, wrong output, canary abort, 18 chaos experiments including OOM; application release restore on a fixture, 17 Dec trials) / IMPLEMENTED BUT UNVERIFIED (automatic platform rollback, DEP-10) | `healing_service.py`, `rollback_service.py`, `deploy_on_vm.sh` | as above | Earlier versions of this row listed platform rollback as verified; it has never run live. Trial restores: every `rollback_failed` was a readiness-fault restore, none in runs 2 and 3d (`docs/research/rollout-trials/README.md`) |
| OPS-9 | Operational and incident history | VERIFIED AND PASSING | `OperationalEvent`, `Incident`, `HealingRun` tables | `test_incident_memory.py` | Schema gaps G4 |
| OPS-10 | Resource limits and quotas | VERIFIED AND PASSING | Kyverno limits rule; ResourceQuotas | `test_platform_ops.py` | — |

### 3.6 Spec work of 15 Dec (PRs #71–#77)

| ID | Requirement | Status | Implementation | Tests | Evidence / limitation |
|---|---|---|---|---|---|
| S15-1 | Rollout failure classes and phased deadlines (PR #71) | VERIFIED AND PASSING (with the PR #82 caveat) | `rollout_classifier.py`, `rollout_verification.py`, `scripts/measure_rollout_trials.py` | `test_rollout_classifier.py`, `test_rollout_verification.py`, `test_rollout_trials.py` | `docs/research/rollout-trials/README.md`: 7 runs, 155 trials, every decision correct, every class correct from run 1b on, 0 s downtime. **Caveat:** the runs used the code of PR #82 (fixes to the classifier, the verifier and the harness made during the runs), copied into the runner Pod; #82 is merged (`7c72c7e`), but its deploy was still awaiting approval when this was written |
| S15-2 | Fenced writes and recovery outcomes (PR #73) | VERIFIED AND PASSING (fence claim in real deploys) / IMPLEMENTED BUT UNVERIFIED (fenced rollback, `fenced_out`, `superseded_by_newer_deployment`, SIGKILL takeover) | `fencing.py`, `outcome_journal.py`, `recovery_sweep.py`, `platform_lease.py`, `verify_recovery.py` | `test_fenced_recovery.py`, `test_platform_fencing.py` | Fence tokens claimed in the 16–17 Dec deploys (section 4e). The drills in `docs/KUBERNETES_VERIFICATION.md` have not been run. Live findings fixed: #78, #80 |
| S15-3 | Artifact-bound approvals and role matrix (PR #72) | IMPLEMENTED BUT UNVERIFIED | `approvals.py`, migration `0012_approval_records` | `test_approval_records.py` | Unit-tested. The live database has the table (migrated to `0013`), but no approval flow was exercised for this audit |
| S15-4 | Generation gates (PR #76) | IMPLEMENTED BUT UNVERIFIED | `generation_findings.py`, `wiring_check.py`, `docs/OPERATIONS.md` "Generation gates" | `test_generation_gates.py` | Unit-tested, and exercised live by the 22 benchmark jobs (run `20261217T095319Z`): the static gate blocked 2, operator approval recorded for the 20 that passed it, the sandboxed acceptance stage ran for each |
| S15-5 | Durable job lifecycle and idempotent submission (PR #77) | IMPLEMENTED BUT UNVERIFIED | `transitions.py`, `lifecycle_recovery.py`, `release_requests.py`, `validation_runs.py`, migration `0013_job_lifecycle` | `test_job_lifecycle.py` | Migration `0013_job_lifecycle` applied live (section 4e); the lifecycle behaviour (restart recovery, idempotency keys) was not exercised live |
| S15-6 | Generation benchmark, 22 specs (PR #74, runner fix #83) | VERIFIED AND PASSING (harness); product result 2/22 | `benchmarks/generation/`, `scripts/run_generation_benchmark.py`, `scripts/summarize_generation_benchmark.py` | `test_generation_benchmark.py`; [`docs/research/generation-benchmark/20261217T095319Z`](research/generation-benchmark/20261217T095319Z/README.md) | Run live 17 Dec: 2/22 full success (95% Wilson 2.5–27.8%), every attempt in the denominator; model calls and tokens not exposed by the API (null) |
| S15-7 | Cloud Build CI parity with `ci.yml`, kubeconform (PR #75) | VERIFIED AND PASSING | `scripts/ci/cloud_ci.sh`, `scripts/ci/kubeconform.sh`, `scripts/ci/tools.py` | `test_ci_audit.py` (`test_fallback_gates_match_ci_yml`), `test_pipeline_metrics.py` | Cloud Build CI passes on PRs and ran inside the deploy builds of `665eb7d`, `57bf0db` and `51eb642`; on 16 Dec it stopped the deploy of `46b6777` on a real bug (#78). The new queue and validation metrics and alerts have not been observed firing |
| S15-8 | Deploy-script tests on Linux | IMPLEMENTED BUT UNVERIFIED (which tests ran on Linux is not recorded here) | `tests/test_ci_deploy_recovery.py` (the deploy's host lock uses Linux `flock`) | same | These tests skip themselves on macOS and are meant for the Linux CI runner. Cloud Build CI (Linux) passed for the deployed commits, but its skip list was not captured for this audit, so it is not confirmed here that they ran |

### 4. Functional correctness

| ID | Requirement | Status | Evidence / limitation |
|---|---|---|---|
| FC-1 | Business logic and output verified, not just HTTP 200 | VERIFIED AND PASSING | Blackbox body checks (`"total":20`); `NexoraLabAppIncorrect` fired on a wrong answer with HTTP 200 |
| FC-2 | AI outputs validated against schemas | IMPLEMENTED BUT UNVERIFIED | `DiagnosisResult` Pydantic validation, JSON schema for the model |
| FC-3 | Detect loops and malformed output | IMPLEMENTED BUT UNVERIFIED (PR #64) | Repeat-penalty retry in `llm_service.py`; anomalies counted and raised as `model_output_*` watchdog events |
| FC-4 | Diagnoses grounded, confirmed / probable / insufficient, can abstain | VERIFIED AND PASSING (deterministic, and model headlines checked against measurements since PR #26) / model text alone is weak: its headline contradicted the measured timeout in 4 of 4 live slow-response runs | G3 |
| FC-5 | Post-deploy smoke tests and digest match | VERIFIED AND PASSING | `verify_rollout.py` |
| FC-6 | Roll back healthy-but-wrong deployments | VERIFIED AND PASSING | Wrong output with HTTP 200 healed live at 332 s, `functional_output` true |

### 5. CI/CD stabilization

| ID | Requirement | Status | Evidence / limitation |
|---|---|---|---|
| STB-1 | Root-cause audit of intermittent failures | VERIFIED AND PASSING | `docs/CI_CD_ROOT_CAUSE_AUDIT.md` |
| STB-2 | Concurrency, job dependencies, timeouts | VERIFIED AND PASSING | `ci.yml` concurrency; job and step timeouts |
| STB-3 | Structured errors and failure artifacts | VERIFIED AND PASSING | `scripts/ci/run.py` |
| STB-4 | Bounded retries only for transient failures | VERIFIED AND PASSING | GHCR read-after-write retry; `test_publish_retries_only_…` |
| STB-5 | Automated failure classification | IMPLEMENTED BUT UNVERIFIED (PR #63) | Classified as an artifact; the CI-failure incident now reads it and is filed as quality gate or infrastructure |
| STB-6 | End-to-end regression | IMPLEMENTED BUT UNVERIFIED (PR #61) | Docker integration test in CI; cluster tests by hand |
| STB-7 | arm64 and amd64 | VERIFIED AND PASSING (demo app) | Platform amd64 only |

### 6. Feature 1 — self-healing

| ID | Requirement | Status | Evidence / limitation |
|---|---|---|---|
| F1-1 | Continuous monitoring and detection | VERIFIED AND PASSING | Detection in all live scenarios above |
| F1-2 | Events and logs collected | VERIFIED AND PASSING | `healing_service.Cluster.evidence` |
| F1-3 | Prometheus metrics retrieved as evidence | VERIFIED AND PASSING | After PR #23: 5 of 5 metrics measured in 4 of 4 live runs (1 Dec 11:10); before it, every query got HTTP 400 |
| F1-4 | Correlate metrics, logs and deploy history | PARTIALLY IMPLEMENTED | Revisions only |
| F1-5 | Severity classification | IMPLEMENTED BUT UNVERIFIED (PR #64) | `services/severity.py`: evidence, label and environment, with a stored reason |
| F1-6 | RAG over historical incidents | VERIFIED AND PASSING | `incident_service.similar` |
| F1-7 | Code or configuration patches | PARTIALLY IMPLEMENTED | Bounded template patches; the AI code-fix flow is separate and manual |
| F1-8 | Isolated validation of fixes | VERIFIED AND PASSING | Clone validation passed in both HTTP runs |
| F1-9 | Static, security and functional tests on fixes before approval | PARTIALLY IMPLEMENTED | Clone check is Ready-only; Kyverno admission |
| F1-10 | Human approval before production changes | VERIFIED AND PASSING | Every run waited at `awaiting_approval` |
| F1-11 | Trigger CI/CD after approval | PARTIALLY IMPLEMENTED | Code fixes become PRs; healing patches the Deployment directly |
| F1-12 | Verify recovery | VERIFIED AND PASSING | 18 of 18 chaos recoveries verified with 6 checks each, including OOM (leftover-pod fix from PR #19) |
| F1-13 | Failure categories | See next table | — |

| Category | Detect | Diagnose | Remediate |
|---|---|---|---|
| CrashLoopBackOff | yes (live ×3) | specific (missing configuration key) | rollback (live, healed ×3) |
| ImagePullBackOff | yes (live ×3) | specific | rollback (live, healed ×3) |
| HTTP 503 | yes (live) | business-check 5xx signature (unit-tested) | rollback (live, healed) |
| Readiness / liveness | `probe_failing` from the kubelet event (PR #63) | specific (status code or error) | rollback when the release is newer than the verified one, else human |
| OOMKilled | yes (live ×3) | specific | memory ×2 (live, healed ×3) |
| CPU throttling | yes (live ×5, `NexoraHealingCPUThrottled`) | specific, from the measured throttled ratio (live ×2 after PR #23) | CPU ×2, cap 1000m (live, healed ×5) |
| Slow responses | yes (live ×7, functional check) | `slow_response` from the measured timeout; headline is the measured cause since PR #26 (live ×2), the model's reading kept as a labelled cause | rollback (live, healed ×7) |
| Invalid env vars | yes (live ×3) | specific | rollback (live, healed ×3) |
| Dependency install | CI | specific | manual code fix |
| Database connectivity | host:port connection errors with readiness (PR #63) | specific | rollback only for a newer release or changed database settings, else human; never a database change |
| Configuration errors | yes | specific | rollback |
| Failed CI/CD | yes (live) | failed step and STB-5 class (PR #63) | no |
| Failed releases | yes | no incident | auto rollback |

### 7. Feature 2 — DevSecOps

| ID | Requirement | Status | Evidence / limitation |
|---|---|---|---|
| F2-1 | AST, Ruff, Bandit, SAST | VERIFIED AND PASSING | CI |
| F2-2 | Dependency vulnerability scan | IMPLEMENTED BUT UNVERIFIED (PR #60) | Image scan plus Trivy scan of requirements and lock files; run locally with the pinned Trivy, not yet in a pipeline |
| F2-3 | Trivy image scan | VERIFIED AND PASSING | CI and Cloud Build |
| F2-4 | Gitleaks | VERIFIED AND PASSING | CI `secrets` job, full history, redacted |
| F2-5 | Kyverno enforcement (privileged, hostPath, limits, non-root, digests) | VERIFIED AND PASSING | Enforced in 4 namespaces; negative fixtures in CI |
| F2-6 | SBOM | VERIFIED AND PASSING (Cloud Build) | Same as CD-4: CycloneDX in build `a5f0407c` (this row said NOT IMPLEMENTED by mistake) |
| F2-7 | Least-privilege RBAC | VERIFIED AND PASSING | `kubernetes/rbac.yaml`; the lab Role was *too* narrow (G1) |
| F2-8 | Secret management | VERIFIED AND PASSING | Secret Manager → K8s Secret via stdin |
| F2-9 | Security report and configurable thresholds | VERIFIED AND PASSING (thresholds) / PARTIALLY IMPLEMENTED (report) | One thresholds file (PR #17); SBOM and scan JSON per build; CVE history API (PR #33) |
| F2-10 | Security dashboard | IMPLEMENTED BUT UNVERIFIED (CVE view) | Vulnerabilities page shows the CVE history and trend (PR #33, #34); live history is empty until builds post summaries |
| F2-11 | Exceptions: authorization, justification, expiry | VERIFIED AND PASSING | PR #17 merged; `exceptions_check.py` runs in CI on `main` (3 exceptions, 0 problems); Trivy `expired_at` exit 1 when expired (verified locally); CODEOWNERS |

### 8. Feature 3 — GitOps

| ID | Requirement | Status | Evidence / limitation |
|---|---|---|---|
| F3-1 | Argo CD with GitHub as source of truth | VERIFIED AND PASSING (detection) | `kubernetes/gitops/application.yaml` |
| F3-2 | Sync status and drift detection | VERIFIED AND PASSING | Drift test above |
| F3-3 | Helm charts for NEXORA services | IMPLEMENTED BUT UNVERIFIED (live) | `charts/nexora`; production render identical to `platform.yaml`; `helm lint --strict` in CI (PR #35) |
| F3-4 | Environment-specific values | IMPLEMENTED BUT UNVERIFIED (live) | `values.yaml` / `values-staging.yaml` (platform); `environments.py` (applications, PR #38) |
| F3-5 | Desired vs actual display | PARTIALLY IMPLEMENTED | Names and status only |
| F3-6 | Controlled reconciliation and Git-based rollback | IMPLEMENTED BUT UNVERIFIED (live) | Manual-sync Application confined to `nexora-platform-staging`; `scripts/gitops_rollback.py` (PR #35); never synced live |
| F3-7 | Ownership model documented | VERIFIED AND PASSING | `docs/OBSERVABILITY.md` Ownership table |

### 9. Feature 4 — progressive delivery

| ID | Requirement | Status | Evidence / limitation |
|---|---|---|---|
| F4-1 | Canary with Prometheus analysis and auto-abort | VERIFIED AND PASSING | Promote 173 s; abort 46 s |
| F4-2 | 10/25/50/100 stages with observation | VERIFIED AND PASSING | Live: 1/8, 2/8, 4/8, 8/8 pods with a pause and analysis per step (section 4b) |
| F4-3 | Blue-green | VERIFIED AND PASSING | Live: preview held, active switched on approval, bad release aborted with active untouched (section 4b) |
| F4-4 | Traffic distribution | PARTIALLY IMPLEMENTED | Replica-count split (Traefik disabled); no precise percentage is claimed |
| F4-5 | Availability and resource metrics in analysis | IMPLEMENTED BUT UNVERIFIED (as abort cause) | Availability and memory-vs-limit analyses run (PR #39); the 1 Dec aborts were triggered by success rate |
| F4-6 | Promotion approval | VERIFIED AND PASSING | Live: canary held 215 s at the gate, blue-green preview held, both promoted only by `--promote` |
| F4-7 | Integration with recovery | VERIFIED AND PASSING (persisting abort) / PARTIALLY (brief abort) | After PR #41 the alert fires; a persisting abort opened incident #71; an abort restored within seconds is not delivered by Alertmanager |

### 10. Feature 5 — Terraform

| ID | Requirement | Status | Evidence / limitation |
|---|---|---|---|
| F5-1 | Existing infrastructure in Terraform (VM, disk, firewall, SAs, IAM, buckets, IP, trigger) | VERIFIED AND PASSING | 42 imported; second plan "No changes" |
| F5-2 | fmt and validate in CI | VERIFIED AND PASSING | `ci.yml:64-71` |
| F5-3 | Plan in CI | VERIFIED AND PASSING | Keyless WIF; run 46592645149 passed |
| F5-4 | Secure state, no secrets | VERIFIED AND PASSING | GCS backend, versioning, public-access prevention |
| F5-5 | No auto-apply, no destroy | VERIFIED AND PASSING | Only manual applies |
| F5-6 | Recovery procedure documented | IMPLEMENTED BUT UNVERIFIED (PR #66) | `docs/TERRAFORM_RECOVERY_RUNBOOK.md`; no step ever run |

### 11. Feature 6 — incident memory

| ID | Requirement | Status | Evidence / limitation |
|---|---|---|---|
| F6-1 | Structured incident record (all spec fields) | VERIFIED AND PASSING (self-healing path) / PARTIALLY IMPLEMENTED (alert path) | PR #20 deployed; 17 of 17 self-healing records complete; alert-path records stay `unknown`. Severity was `warning` in all 17; the `critical` path (no Ready pod) was not observed live |
| F6-2 | Chunking, embeddings, persistent vectors, semantic search | VERIFIED AND PASSING | Chroma, MiniLM; RAG top-1 14/14 (`OBSERVED_RESULTS.md`) |
| F6-3 | Only verified fixes trusted; failed ones labelled | IMPLEMENTED BUT UNVERIFIED (live) | `incident_service.py:120`; unit-tested |
| F6-4 | Deduplication | VERIFIED AND PASSING | Live 1 Dec 12:21: 4 failures → 3 incidents, 0 alert-only duplicates, 8 of 8 alert events linked (PR #24); an identical recurrence increments `occurrences`. Recurrences merge only when no pod name appears in the evidence |
| F6-5 | Metadata filtering, retention, versioning, retrieval evaluation | IMPLEMENTED BUT UNVERIFIED (PR #62 adds versioning and evaluation) | Filtering and retention merged (PR #20, unit-tested; a live retention removal has not been observed yet). Evaluation measured on fixtures only (section 4d) |
| F6-6 | Redaction | VERIFIED AND PASSING | `security.redact`; `test_redaction` |

### 12. Feature 7 — chaos lab

| ID | Requirement | Status | Evidence / limitation |
|---|---|---|---|
| F7-1 | Isolated namespace, limits, quota, cleanup | VERIFIED AND PASSING | `nexora-chaos`; baseline restored after every run except an SSH drop on 1 Dec (restored manually, output `total: 20`) |
| F7-2 | Fault types | VERIFIED AND PASSING (8 types live) | OOM, crash, bad image, bad env, CPU throttling, slow response (section 4a), HTTP 503, wrong output, and since PR #31 probe failure and config drift (1 Dec 14:48–15:01: both healed, section 4) |
| F7-3 | 13-step protocol | VERIFIED AND PASSING | 18 runs: baseline record, isolation check, post-recovery business check, verified cleanup, JSON report with statistics |
| F7-4 | Emergency termination, overlap lock, approval | IMPLEMENTED BUT UNVERIFIED (signals) / VERIFIED AND PASSING (lock, `--confirm`) | The 18-run session ran under the lock with `--confirm`; SIGTERM/SIGHUP cleanup is unit-tested only |

### 13. Feature 8 — observability, watchdog, self-healing operations

| ID | Requirement | Status | Evidence / limitation |
|---|---|---|---|
| F8-1 | Watchdog: heartbeats, deadlines, retries, backoff, breakers, escalation | VERIFIED AND PASSING | Heartbeat escalation 35 s; circuit 120 s |
| F8-2 | Watchdog: stalled generation | VERIFIED AND PASSING (stalled job recovered in 1.0 s by the worker) / IMPLEMENTED BUT UNVERIFIED (watchdog cancel, needs a dead worker thread) | The 30 Nov "failure" was the test: the idle worker interrupts the injected row before the watchdog cycle |
| F8-3 | Watchdog: CI failed and CI stuck | VERIFIED AND PASSING (failed) / IMPLEMENTED BUT UNVERIFIED (stuck) | `ci_stuck` has no test |
| F8-4 | Blackbox HTTP/HTTPS/TLS/TCP/DNS, allowlisted | VERIFIED AND PASSING | 8 Probe objects, 9 series succeeding |
| F8-5 | Synthetic business tests | VERIFIED AND PASSING | `/api/selftest`, shop quote check |
| F8-6 | Alertmanager: severity, grouping, dedupe, `send_resolved`, authenticated | VERIFIED AND PASSING | Duplicate-alert scenario |
| F8-7 | Correlation: watchdog, alerts, CI | VERIFIED AND PASSING | — |
| F8-8 | Correlation: K8s events, application logs, Argo CD failures | VERIFIED AND PASSING (recording) / IMPLEMENTED BUT UNVERIFIED (joining a live incident) | PR #32: live 1 Dec 15:29, 5 Kubernetes Warning signals and 1 Argo CD OutOfSync signal recorded; none had an open incident to join yet |
| F8-9 | L1 / L2 / L3 recovery | VERIFIED AND PASSING (L1, L2) / PARTIALLY IMPLEMENTED (L3 manual) | — |
| F8-10 | Deterministic operation without Ollama | VERIFIED AND PASSING | Ollama-unavailable scenario |
| F8-11 | MTTD / MTTR dashboards | VERIFIED AND PASSING | `reliability.py`, operations dashboard |
| F8-12 | Same-VM blind spot documented | VERIFIED AND PASSING | `docs/OBSERVABILITY.md` Limits |
| F8-13 | Overhead measured before and after | VERIFIED AND PASSING | Section 5 |

### 14–17. UI, observability, research, cost

| ID | Requirement | Status | Evidence / limitation |
|---|---|---|---|
| UI-1 | 21 dashboard sections on real data | PARTIALLY IMPLEMENTED | PR #37: Chaos shows recorded self-healing outcomes; Chaos and Benchmarks state "not measured yet" with what produces the data instead of empty tables. Infrastructure pages unchanged |
| UI-2 | Uniform pending/running/success/failed/blocked/degraded/recovered states | IMPLEMENTED BUT UNVERIFIED (browser) | `frontend/status.py` maps every backend status to the seven states (test asserts each value); unknown never shows as success; AppTest renders only (PR #37) |
| OBS-1 | All spec 15 signals monitored | VERIFIED AND PASSING (metrics and panels) | Alerts missing for CPU, network, RAG latency, success ratios |
| OBS-2 | Correlation IDs across services | VERIFIED AND PASSING | G13 |
| OBS-3 | Bounded logs and retention | VERIFIED AND PASSING (journald, Prometheus, Cloud Logging) / APPLIED, NOT YET ACTIVE (kubelet 10 MiB × 3) | Terraform applied 1 Dec 14:40 (1 in-place change, VM startup metadata); takes effect at the next VM boot |
| OBS-4 | Image and artifact retention | VERIFIED AND PASSING (node, PR #13: 12 removed live) / IMPLEMENTED BUT UNVERIFIED (registry policy applied; first deletions due 5 Dec) | Section 5 |
| RES-1 | Existing research results preserved | VERIFIED AND PASSING | `docs/OBSERVED_RESULTS.md`: the 24 Nov results unchanged, the 17 Dec trial runs added below them; raw runs in `docs/research/rollout-trials/` (the 24 Nov run directory unchanged) |
| RES-2 | Baselines A–E with repeated trials, mean / median / SD / percentiles | PARTIALLY IMPLEMENTED | E: n = 18 with statistics; B, C, D: n = 3 each; A not measured. Section 4c |
| COST-1 | No new paid infrastructure | VERIFIED AND PASSING | Section 5 |
| COST-2 | Capacity measured before installing components | VERIFIED AND PASSING | Section 5 |

## 7. Known limitations

- **Same-VM blind spot.** All monitoring runs on the VM it watches, so a complete VM outage cannot be reported by this stack.
- **Automatic platform rollback never triggered live.** Its target selection, fencing and journal ran in real
  deploys on 16–17 Dec, but the rollback itself has never been triggered live and is tested with command doubles
  only (DEP-10).
- **Platform rollouts cause downtime.** Backend rollouts use `Recreate` because SQLite lives on a ReadWriteOnce volume.
- **Canary traffic is split by replica count.** There is no traffic router, so no precise percentages are claimed.
- **Unit-test-only scenarios.** ChromaDB outage and repeated recovery failure are verified only by unit tests, because faking them on the single production backend would break it.
- **Stalled-generation watchdog path.** The watchdog cancels a stalled job only when the worker thread has died, which cannot be induced live without restarting the backend; unit-tested only (F8-2). A stalled row with a live worker is recovered by the worker in about 1 s.
