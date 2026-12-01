# NEXORA Feature 8 — Observability, Watchdog and Self-Healing Operations

Status: implemented in PRs #7, #8, #9, #11 and #12 and deployed through the gated pipeline. Live results below are measured on the deployed VM. The full audit and traceability matrix is in [NEXORA_AUDIT_AND_TRACEABILITY.md](NEXORA_AUDIT_AND_TRACEABILITY.md).

## Architecture

```
 node-exporter ─┐   kube-state-metrics ─┐   Blackbox Exporter (HTTP/HTTPS body checks, TLS, TCP, DNS) ─┐
 NEXORA /metrics┴──────────► Prometheus (2 d / 3 GB) ◄── Argo CD / Rollouts metrics ◄────────────────┘
                                  │ alert rules (severity, sustained "for")
                                  ▼
                            Alertmanager ── group, inhibit, dedupe, send_resolved ──► POST /api/alerts (detection-only token)
                                                                                              │
 Python watchdog (in backend, leader-locked) ── findings ──► OperationalEvent (dedupe by key, correlate by workload)
   heartbeats · deadlines · L1 recovery (3 tries, 30/60/120 s) · circuit breakers               │
                                                                                              ▼
                     one Incident per correlation group ──► incident memory (SQLite + Chroma; trusted = verified)
                                                                                              │
                     managed workload ──► self-healing run: evidence → RAG + memory diagnosis (deterministic fallback)
                                          → bounded plan (L2) → isolated clone validation → human approval
                                          → redeploy → verification (health, business output, images, cleared, stable)
                                          → outcome stored → MTTD / MTTR
```

## Audit: existing vs added

| Capability | Before Feature 8 | Feature 8 |
|---|---|---|
| Node, Pod, Kubernetes metrics | node-exporter, kube-state-metrics, Prometheus | Reused. Adds retention size, operations dashboard |
| Alert routing | Default Alertmanager (null receiver), healing route for one namespace | Global severity route to NEXORA, inhibition, `send_resolved`, authenticated |
| Endpoint probing | None | Blackbox Exporter: body-checked HTTP, HTTPS/TLS expiry, TCP, DNS, allowlist NetworkPolicy |
| Functional correctness | Container smoke for generated apps; `/health` for the platform | `/api/selftest` (business logic) on every rollout. Probes check correct outputs. Healing verifies the declared business answer |
| Workflow supervision | Worker interrupt on restart; model loop retry | Watchdog: heartbeats, deadlines, bounded L1 recovery, escalation, single leader |
| AI unavailability | Failures surfaced as 503 | Circuit breaker on Ollama, 10 s connect timeout, deterministic diagnosis fallback |
| Evidence grading | Evidence lines only | confirmed / probable / insufficient_evidence on every diagnosis |
| Correlation and dedupe | One open healing run per Deployment (racy) | Fingerprint dedupe, per-workload correlation, one incident; serialized detection (PR #8) |
| Recovery levels | Self-healing (bounded L2), approval-gated code fixes | L1 watchdog actions; L2 self-healing and Argo Rollouts aborts; L3 unchanged and approval-gated |
| Incident memory | Stored outcomes, recall of all past incidents | Only verified fixes are trusted remediation knowledge |
| MTTD/MTTR, CI/CD reliability | None | Computed from recorded timestamps; CI success ratio and duration from GitHub runs |
| Log and metric bounds | Prometheus 2 d | Plus 3 GB size cap, kubelet log rotation (10 MiB × 3), journald 500 MB / 14 d |

Not introduced: Nagios, a second Prometheus, a log database, a service mesh or any paid service.

## Ownership (no conflicting controllers)

| Actor | Owns | Never does |
|---|---|---|
| Kubernetes probes | Container restarts | — |
| Watchdog | Cancel stalled generation, restart the generation thread, delete failed validation Jobs, remove an expired Lease (UID and resourceVersion preconditions) | Restart or delete platform pods. Write Argo objects |
| Self-healing | Pod-template changes in `nexora-chaos`, after validation and approval | Touch the platform namespace |
| Argo Rollouts | Canary promotion and abort | — |
| Argo CD | Drift detection (no auto-sync) | Deploy |
| Cloud Build | Platform deploys under the operation Lease | — |

## Recovery levels

1. **Deterministic (automatic).** Watchdog L1 actions, each at most 3 attempts with 30/60/120 s backoff, then a single escalation. Kubernetes restarts crashed containers itself.
2. **Controlled deployment recovery.** Self-healing restores the previous ReplicaSet template or raises memory within a cap. It is validated as an isolated clone and needs operator approval. Argo Rollouts aborts failed canaries.
3. **AI remediation.** The existing approval-gated code-fix flow. The model proposes a fix to an approved file, it is validated in the isolated namespace and security-checked, and it is published through CI. Nothing reaches production without a human approving the exact hash.

## Limits

- **Same-VM blind spot.** Prometheus, Alertmanager, the watchdog and Grafana run on the VM they watch. A complete VM outage (stopped, kernel hang, network loss) cannot be reported by this stack. Covering it needs an external check, such as a free Cloud Monitoring uptime check; none was added because the requirement excluded additional services.
- The watchdog runs inside the backend process. If the backend is down, `NexoraWatchdogStalled` fires from Prometheus and Kubernetes restarts the backend.
- Two scenarios are verified by unit tests only, because faking them on the single production backend would break it: a ChromaDB outage, and recovery failing repeatedly (the attempt budget and escalation).

## Requirement traceability

| Spec section | Implementation | Automated tests | Live evidence |
|---|---|---|---|
| 2 Watchdog | `backend/services/watchdog.py`, `watchdog_kinds.py`, `job_service.heartbeat`, `kubernetes_service.WatchdogCluster` | `tests/test_watchdog.py` | see Results |
| 2 Retries, backoff, breakers | `backend/core/resilience.py`, `llm_service.OLLAMA` | `test_circuit_breaker_*`, `test_retry_*`, `test_backoff_schedule_doubles` | see Results |
| 3 Monitoring | `kubernetes/monitoring/{blackbox-values,probes,operations-alerts,operations-dashboard}.yaml` | `test_lab_declares_and_probes_*`, `test_operations_dashboard_*` | see Results |
| 3 Synthetic business tests | `backend/services/selftest.py`, `/api/selftest`, `http_shop_quote` | `test_selftest_*` | see Results |
| 4 Alerting and correlation | `monitoring/prometheus/k3s-values.yaml`, `backend/services/alert_service.py`, `/api/alerts` | `test_alerts_are_deduplicated_*`, `test_concurrent_alert_deliveries_*` | see Results |
| 5 Diagnosis and healing | `rag_service.{diagnose,deterministic_diagnosis,grade}`, `healing_service`, `incident_service` | `test_deterministic_diagnosis_*`, `test_diagnosis_keeps_working_*`, `tests/test_self_healing.py` | see Results |
| 6 Functional verification | `healing_service.Cluster.verify`, `scripts/ci/verify_rollout.py` | `test_running_but_functionally_wrong_*`, `test_live_digest_and_http_*` | see Results |
| 7 Dashboards and memory | Operations dashboard (36 panels), Studio Operations page, `reliability.py` | `test_operations_dashboard_*`, `test_incident_memory.py` | see Results |
| 8 Constraints | Resource limits, retention, log rotation, allowlisted probes | `test_platform_ops.py` | Overhead below |
| 9 Testing | `scripts/failure_matrix.py`, `scripts/chaos_lab.py`, `scripts/progressive_delivery.py` | — | Results |

## Results

Measured on the deployed system (single trials unless stated). Every line is an observation, not an estimate.

| Mandatory test (spec 9) | Detection | Diagnosis | Recovery | Verdict |
|---|---|---|---|---|
| Ollama inference timeout / AI diagnosis unavailable | 45 s; circuit open at 120 s | Deterministic, "confirmed", correct, 0.1 s | Cleared 180 s after the fault was removed | Pass |
| Stalled AI generation | Re-checked 1 Dec: the idle worker marks the stale job `interrupted` in 1.0 s, before the watchdog cycle | — | Recovered by the worker; the watchdog cancel (dead worker thread) is unit-tested only | Pass (recovery); the 30 Nov "fail" was the test design |
| FastAPI / ChromaDB failure | Blackbox `NexoraEndpointDown` and `NexoraWatchdogStalled` (FastAPI); ChromaDB check unit-tested | — | — | Not injected live (would take down the single production backend) |
| CrashLoopBackOff (crash after rollout), 3 runs | 181, 156, 115 s | Cause named 3 of 3 (missing configuration key) | `rollback`, healed at 387, 357, 322 s | Pass |
| ImagePullBackOff (bad image), 3 runs | 85, 95, 90 s | Cause named 3 of 3 | `rollback`, healed at 307, 322, 307 s | Pass |
| Invalid environment variable, 3 runs | 105, 186, 111 s | Cause named 3 of 3 | `rollback`, healed at 307, 387, 302 s | Pass |
| CPU throttling, 3 runs | 186, 186, 191 s | Cause named 3 of 3, but without the throttling metric (see below) | `increase_cpu`, healed at 372, 373, 383 s | Pass (recovery); metric evidence failing |
| Slow responses, 3 runs | 150, 151, 151 s | **Not named**: the model said "repeated restarts" | `rollback`, healed at 377, 381, 384 s | Pass (recovery); **fail** (diagnosis) |
| HTTP 503 | 200 s; re-test after PR #13: 180 s | "readiness probe failure", probable | Re-test: rollback, healed at 434 s, all 6 checks true | Pass (re-test) |
| Wrong output despite HTTP 200 | 130 s; re-test: 150 s | Model headline wrong ("repeated restarts"); stricter grade since PR #19 | Re-test: rollback, healed at 332 s | Pass (recovery); diagnosis wording weak |
| Memory exhaustion (OOM), 3 runs | 105, 85, 85 s | Cause named 3 of 3, "confirmed" 2 of 3 | `increase_memory`, healed at 312, 287, 292 s | Pass |
| Failed CI/CD execution | ≤ 302 s after CI finished | Title-level only | Cleared ≤ 99 s after CI went green | Pass (detection and clearing) |
| Failed deployment (canary, 30% errors) | Analysis failed at 0.686 < 0.99 | — | Aborted in 46 s; stable kept serving | Pass |
| Configuration drift | OutOfSync immediately; alert at 351 s | — | Revert Synced in 1 s | Pass |
| Duplicate alerts | — | — | 1 created, 0 duplicates, 1 refreshed, 1 resolved | Pass |
| Repeated recovery failures | Unit-tested (`test_failed_recovery_backs_off_then_escalates_exactly_once`) | — | — | Not injected live |
| Failed backup heartbeat | Escalated in 35 s | — | Cleared 60 s after recovery | Pass |

The six chaos faults ran 3 rounds each on `85233a5` (1 Dec 07:35–09:19 UTC). Across all 18 runs:

| n = 18 | Mean | Median | Std dev | p90 | Min | Max |
|---|---|---|---|---|---|---|
| Time to detect (s) | 134.1 | 132.5 | 40.7 | 186 | 85 | 191 |
| Time to recover (s) | 342.2 | 339.5 | 38.2 | 384 | 287 | 387 |

Recovery times include the approval step. Every cleanup was verified, with the business answer `total: 20`.
**Prometheus metrics were missing from every one of these diagnoses**: the pod pattern was invalid PromQL
(HTTP 400). After PR #23 was deployed, a re-run of CPU throttling and OOM (2 rounds, 11:10–11:33 UTC) measured 5 of 5
metrics in all 4 runs and filed both CPU failures as `cpu_throttled`. Slow responses were never named because the
timeout was recorded as `MaxRetryError`. After PR #24 (live, 12:21–12:44 UTC) both slow responses were filed as
`slow_response` with the measured timeout in the evidence, but the model's headline still said "repeated restarts";
it is graded probable, not confirmed. The same run produced one incident per failure with no alert-only duplicates.
Since PR #26 a measured cause outranks a contradicting model headline: in the 13:16–13:29 UTC check, 2 of 2 slow
responses were headlined "responds too slowly … no answer within the time limit" (`headline_source` = measurement),
with the model's "repeated restarts" kept as a labelled possible cause.
The full per-run table is in section 4a of `NEXORA_AUDIT_AND_TRACEABILITY.md`.

MTTD from a real Alertmanager delivery: 233 s. Overhead before and after, and the cost impact, are in section 5 of the audit document.
