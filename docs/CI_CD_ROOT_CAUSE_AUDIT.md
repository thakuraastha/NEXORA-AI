# NEXORA CI/CD root-cause audit

Audit started 30 November 2026 (IST); second pass 1 December 2026. Status: branch `fix/ci-root-cause-audit` at `9731f48` passed five consecutive hosted CI runs plus controlled-failure, live-API and live-cluster checks. It is not merged: the production Cloud Build path still runs the pre-audit configuration from `main` until the branch is reviewed and merged.

## Scope and method

Inspected both GitHub Actions workflows, the Google Cloud Build trigger/configuration, all container recipes and dependency inputs, security/admission scripts, project publication, test fixtures, RAG ingestion/diagnosis, the platform VM deployment/startup scripts, and application rollout/rollback/approval services. The cloud target remains the existing K3s/containerd installation on `nexora-vm`, `asia-south1-b`, project `gen-lang-client-0103573973`; no Jenkins, new cluster, VM, database, queue or monitoring infrastructure was introduced.

Captured 60 recent workflow records, complete logs and job/step metadata for ten representative successful/failed runs, Cloud Build history and representative cloud logs, and a read-only VM baseline. Raw evidence is retained in ignored `data/ci-audit/`; CI evidence artifacts will carry subsequent validation. Classification distinguishes an observed failure from an inferred risk and a controlled reproduction. A red workflow is not automatically a flaky pipeline.

## Confirmed causes and evidence

| Finding | Evidence | Classification and response |
|---|---|---|
| Latest AST admission failure | [46459872628](https://github.com/thakuraastha/NEXORA-AI/actions/runs/46459872628), commit `7f59cf2`, fails `tests/test_remediation.py:984: forbidden exec()`. Re-running the unchanged failed job failed again on attempt 2. All four platform image scans succeeded. | Current deterministic test-code/policy conflict. Keep the AST gate. The regression now parses/compiles the repaired source and constructs its actual Pydantic field declarations from the AST without executing text. It still checks absent-field defaults, required fields, validation rejection and idempotence. |
| Cloud deployment bypasses failed CI | Cloud Build `4be97d3e-705d-47b4-857c-533acf8852db` succeeded for the same `7f59cf2` that GitHub CI rejected. It started independently on a main push. | Current proven admission mismatch, not a transient failure. Cloud Build now requires exact-SHA completed trusted main-push CI success before either build, then scans the actual cloud-built platform and validation images before push/deploy. |
| Genuine security failures | [46176002494](https://github.com/thakuraastha/NEXORA-AI/actions/runs/46176002494), [46173560534](https://github.com/thakuraastha/NEXORA-AI/actions/runs/46173560534), [46164682318](https://github.com/thakuraastha/NEXORA-AI/actions/runs/46164682318): Bandit B602, shell=True in rollout_platform.py. | Historical deterministic issue already corrected before this audit. Preserve the gate; do not add retries or suppressions. |
| Vulnerability admission | [44323014542](https://github.com/thakuraastha/NEXORA-AI/actions/runs/44323014542): apt CVE-2026-109518 and zlib CVE-2026-85091. [46140923212](https://github.com/thakuraastha/NEXORA-AI/actions/runs/46140923212): oauthlib 4.0.0, HIGH CVE-2026-49272, fixed in 4.0.1. | Genuine findings, not flaky scans. Historical versions were already updated. New hash locks and a fixed Debian snapshot make package selection reviewable; the current vulnerability database remains live and must still reject newly identified risks. |
| Disk exhaustion | [46140923212](https://github.com/thakuraastha/NEXORA-AI/actions/runs/46140923212) and [46140925678](https://github.com/thakuraastha/NEXORA-AI/actions/runs/46140925678): Dockerfile Trivy image export ends with no space left on device. | Historical runner resource exhaustion. CPU-only Torch was already adopted. This audit verifies CPU artifact hashes, keeps dependency closure pinned, captures disk state, and drops only unused build cache before scanning the retained image. No severity reduction or failed-scan retry. |
| Wrong architecture binary | Same two Nov 28 runs: validation image build exits 126, `/bin/sh: 1: node: Exec format error`, with the earlier single-platform Node digest. | Historical architecture mismatch, already fixed in platform recipes by a multi-architecture index. The JavaScript-check container now uses that reviewed index too; candidate image architectures are explicitly checked and both AMD64/ARM64 smoke checks remain. |
| Protected-environment policy failure | [41086449502](https://github.com/thakuraastha/NEXORA-AI/actions/runs/41086449502): Require a protected deployment environment. | Historical policy/configuration failure. The user previously selected explicit local approval for the private repository. This audit preserves that approval design and does not restore an unsupported protected-environment dependency. |

## Nondeterminism and risks found by comparison

- The unchanged latest failure repeats. In the sampled runs, there is no evidence that a unit-test assertion alternates between pass/fail for the same code/environment. Do not label tests flaky without that evidence.
- HTTP connection-refused tracebacks during initial container health polling appear in successful runs [46428688530](https://github.com/thakuraastha/NEXORA-AI/actions/runs/46428688530) and [46430192708](https://github.com/thakuraastha/NEXORA-AI/actions/runs/46430192708). They are expected startup evidence, distinct from a failed final smoke check. Readiness polling is now bounded by time, checks early process exit and emits final state instead of repeated tracebacks.
- Binfmt cache-reservation warnings also occur in successful runs. They were not fatal and do not justify retries. The emulator image and Buildx/BuildKit versions are now pinned; the redundant emulator image-cache race is disabled.
- `requirements-ci.txt` and frontend/app requirements pinned only direct dependencies. The logs show transitive resolution changes while top-level versions stayed fixed. Full transitive hash locks, pip check, install provenance and lock-keyed pip caching now control this drift.
- Mutable Debian package indexes, Cloud Build builder tags and tooling defaults permitted changes across executions. Container builds now use a reviewed fixed snapshot, pinned base/tool/builder digests and hash-checked Python artifacts. K3s installation is pinned to the version observed on the current VM; an existing VM is not upgraded by this change.
- Cloud Build previously used `/tmp/nexora-deploy.tgz` and removed/replaced `/opt/nexora/src` without a deployment lock. Overlapping invocations could replace each other's source. No sampled production failure proves this was an observed historical cause. The candidate uses BUILD_ID-specific staging, a VM flock, the existing Kubernetes operation Lease and active-generation checks. Controlled concurrency tests must confirm contention is refused.
- Standalone repository publication omitted `scripts/container_smoke.py`, which its copied CI called. New CI helpers/hash locks must likewise be published. The bootstrap file set is corrected and tested without publishing a real repository.

## Fixes and affected files

| Area | Files | Behavior |
|---|---|---|
| CI gates, caching and timeouts | `.github/workflows/ci.yml`, `scripts/ci/verify_containers.sh` | Existing gates and two-architecture checks retained; Python/Buildx/BuildKit/binfmt pinned; pip and scanner caches; fresh scanner DB checks; per-command/job timeouts; typed provenance and always-uploaded evidence. No continue-on-error on admission steps. |
| Reproducible dependencies | `requirements*.lock`, `frontend/requirements.lock`, template locks, validation lock, `scripts/ci/lock_dependencies.py` | All selected versions and release hashes checked. Official CPU wheel hashes are separate; Torch installs CPU-only before full locked closure. Cache does not determine accepted contents. |
| Container builds | Root/frontend Dockerfiles, platform/validation Containerfiles, template Dockerfiles, test-runner recipe | Fixed Debian snapshot, existing patched base digests, hash installs and pip check. Runtime dependencies and privilege boundaries remain. |
| Cloud admission and transport | `deploy/gcp/cloudbuild.yaml`, `scripts/ci/github_gate.py` | Exact SHA/repository/path/event CI gate; no success fallback to another SHA; scan actual rebuilt images; full commit tags and digest deployment; unique staging; pinned builders; bounded step/overall timeouts. |
| VM rollout/recovery | `deploy/gcp/deploy_on_vm.sh`, `scripts/ci/verify_rollout.py`, `deploy/gcp/vm_startup.sh` | Digest syntax checked before mutation; serialized operations and shared Lease; prior exact pod templates; failed deployment restoration with readiness/digest/HTTP verification; failed recovery remains nonzero; Helm atomic upgrade; K3s version pinned. |
| Standalone bootstrap | `backend/services/github_service.py`, `backend/services/project_context.py` | Publish trusted smoke/helper/lock files; include the application lock in complete starter ZIPs. Scope approval and PR publication behavior remain unchanged. |
| Evidence and RAG | `scripts/ci/run.py`, `backend/services/rag_service.py`, `knowledge_base/github_actions_errors.md` | Redacted logs/events, exit category, SHA/run/attempt/duration, JUnit/Trivy/install evidence, compatible diagnosis JSON. Retrieval preserves CI-specific failure signals. No automatic LLM fix/deploy. |
| Regression controls | `tests/test_ci_audit.py`, `tests/test_ci_deploy_recovery.py`, `scripts/ci/security_control.py`, repaired `tests/test_remediation.py` | Wrong provenance/failure/timeout rejection; no retry of failed assertions; secret masking; exact image verification; real scanner negative controls; mocked rollout/rollback and Linux lock contention. |

## Security and approval invariants

Pull requests keep read-only package permissions. Publishing still needs verify, platform-security and full-history secret scanning, and only runs on trusted main pushes. No vulnerability allowlist, gate suppression, assert removal or test retry was added. Cloud Build's CI-read Secret is exposed only to its gate step. The existing deployer identity was granted Secret Accessor on the existing nexora-github-token Secret only, and the no-deploy Cloud Build controls verified this access. The setup script now reproduces that scoped grant. No personal key was created. Prefer a dedicated read-only Actions credential when replacing the existing approved credential.

Application releases retain the separate exact-image human approval, trusted CI/CD provenance, namespace Lease, immutable-image checks, smoke checks, durable attempt handling and verified rollback. The legacy `minikube-local` deployment environment name is retained because it is a validated API protocol value, not a statement that the cloud uses Minikube. Platform rollout changes do not automatically approve/publish a generated application.

## Retry policy

No historical sample established a transient registry/PyPI/GitHub network failure as a confirmed cause. Therefore this change does not add blanket retry loops. A failed test, rejected AST, CVE, missing credential, wrong architecture or exhausted disk remains a failure on the first attempt. The only polling is bounded waiting for normal CI-in-progress/readiness state. Scanner/cache availability never converts a failed gate to success.

## Validation ledger

Baseline: 294 existing tests pass locally even though the standalone AST gate rejects the regression test. That difference demonstrates why a unit suite alone is not pipeline validation. Repeated baseline Actions attempt 2 failed at the same AST call.

Candidate local checks: AST, Ruff, Bandit, shell syntax and YAML parsing pass. The expanded suite reports 310 passed, three Linux-only controls skipped on macOS and 12 existing infrastructure integration tests deselected. Linux controls must execute on Ubuntu CI; this is not evidence of successful live-cluster fault injection.

Initial complete hosted candidate [46474180353](https://github.com/thakuraastha/NEXORA-AI/actions/runs/46474180353), code `1661979`, passed all verification, four platform scans and full-history secret scanning. The Linux-only lock and recovery controls executed on Ubuntu. Real Trivy and Gitleaks negative controls passed, as did both architecture smoke checks. This is one initial candidate run, not yet repeated evidence for the final revision.

Live Cloud Build no-source/no-deploy controls use the existing deployer identity and real private-repository API:

| Control | Build | Observed result |
|---|---|---|
| Accept exact successful main-push SHA `95d9a08` | `64457d82-2981-4c6b-8465-b53f1a416da5` | SUCCESS; admitted GitHub run 46430192708, attempt 1. |
| Reject exact failed main-push SHA `7f59cf2` | `c23784cd-f7b5-40fd-885a-c03520437907` | Expected FAILURE; explicit rejection of GitHub run 46459872628. No build/push/deploy step exists in this control. |

The first version of both cloud controls failed before executing Python because the pinned Cloud SDK image has no python3 on PATH. This was a candidate configuration defect discovered by validation, not a historical root cause. The admission step now uses the same pinned Python image as the application base; SDK remains only for the deployment transport. Both corrected controls above exercised the real credential and API.

The new rollout verifier also passed read-only against both current VM deployments: Ready replicas, exact spec/runtime digest and HTTP 200 through their Services. It does not constitute a live rollback fault test. Repeated final-revision CI validation remains pending; do not call the deployed pipeline fixed based on these checks.

## Residual limits

Hash locks and snapshots control package/artifact selection; they do not establish bit-for-bit equality of arbitrary Docker builds. GitHub-hosted runner kernels/tool images, remote service availability, package retention and vulnerability database updates remain external inputs. Security DB updates may intentionally turn a previously green image red. The live VM showed 50 GB free disk, about 28 GB available memory and a Ready node at baseline; this does not prove future resource safety under every AI workload.

The main branch, cloud trigger configuration and production scripts remain unchanged until reviewed candidate changes are activated; only the scoped Secret read grant and isolated no-deploy controls were applied live. A production main-push test and an explicitly approved application release are distinct from branch/workflow-dispatch validation. Do not merge, activate a new deployment or manufacture an approval merely to make this report green.

GitHub returned HTTP 403 for the private repository branch-protection API, requiring a plan upgrade or public repository. No plan, visibility or protection change was made. The cloud exact-SHA CI gate and existing explicit application approval remain necessary controls; repository administrators can still change workflow code and should review these changes.


## Second pass (1 December 2026)

### History re-classified

All 58 `NEXORA CI` runs (29 Oct to 30 Nov) were pulled: 39 success, 12 failure, 7 cancelled. No commit SHA ever both passed and failed, so there is no evidence of a test that flips between pass and fail on unchanged code. Every failure was classified from its failed step and log:

| Runs | Cause | Class |
|---|---|---|
| 46459872628 | AST gate: `exec()` in a regression test | Deterministic, fixed in the first pass |
| 46176002494, 46173560534, 46164682318 | Bandit B602 `shell=True` | Deterministic, fixed before the audit |
| 46140925678, 46140923212 | Runner disk exhausted exporting the image to Trivy; `node` exec format error | Resource and architecture, fixed before and in the first pass |
| 44323014542, 40962354694, 40962186071, 40961879130 | Trivy HIGH/CRITICAL findings | Genuine security rejections, not flakes |
| **45391951632** | **`Fatal Python error: Segmentation fault`, exit 139.** The dead-code scan's worker thread was executing on the shared StaticPool SQLite connection while the `client` fixture's teardown ran `engine.dispose()` and closed it. | **The only genuinely nondeterministic failure: a race condition.** Fixed on 24 Nov (`1b857e4`, scans run synchronously in the test fixture). This pass confirmed no other backend thread (generation worker, RAG warm-up, metrics bridge) starts when `get_db` is overridden. |
| **45502242532** | PR from the Studio UI: `generated_projects/second-project/tests` did not exist (pytest exit 4). | **Deterministic generated-project defect.** Generated apps now always receive platform-written tests. |
| 46202600476 (`33d12a2`), 41085517673 (`8fc0bba`) | Main pushes cancelled by `cancel-in-progress: true` | **Observed.** These would have been refused by the first pass's exact-SHA cloud gate. |

### Defects found in the first-pass candidate and fixed (`9731f48`)

An independent review of `7f59cf2..8fc171c`, verified against the live trigger and VM, found these. All were fixed:

| Defect | Failure scenario | Fix | Files |
|---|---|---|---|
| Deploy Lease had no duration and could not be reclaimed | A deploy killed by the timeout, an IAP drop or the 02:00 VM stop leaves the Lease, so every later deploy fails until someone deletes it by hand. The backend also read it as expiring after 600 s, so an app release could take it during a longer platform deploy. | Lease records `leaseDurationSeconds` 3300 plus acquire/renew time. An expired Lease is taken over atomically with `kubectl replace` and its resourceVersion; a live one refuses with exit 75 before any cluster change. Release deletes only our holder. | `scripts/ci/platform_lease.py`, `deploy/gcp/deploy_on_vm.sh` |
| Active-job check required a running backend | A backend that is crashing or Pending makes `kubectl exec` fail, so the deploy that would repair it can never ship. | Check jobs only when the backend has a ready pod; generation runs in-process, so a pod that isn't ready can't be running jobs. SQLite busy timeout set to 30 s. | `deploy/gcp/deploy_on_vm.sh` |
| Main-push CI cancelled itself | A code push followed by a docs-only push: CI for the code commit is cancelled, its cloud build is refused, and the docs push starts no build (the trigger ignores `docs/**` and `*.md`). The code is never deployed. | Main pushes are grouped per SHA and never cancelled; pull requests still cancel superseded runs. | `.github/workflows/ci.yml` |
| Out-of-order deploys | With uncancelled CI, an older build could finish after a newer one and roll production back. | `github_gate.py current` compares the commit with main. Newer commits that change deployable files mark the build superseded; later steps skip, because the newer commit's gated build deploys. Checked after admission and again just before deploy. | `scripts/ci/github_gate.py`, `deploy/gcp/cloudbuild.yaml` |
| Timeout budget could SIGKILL a rollback | `timeout --kill-after=360 1800` while two rollbacks can take about 400 s; the step timeouts summed above the 4800 s overall limit. | VM `timeout --kill-after=900 2400`; deploy step 3450 s; overall 7200 s. The sequential worst case is 7070 s, tested. | `deploy/gcp/cloudbuild.yaml` |
| `run.py` lost the log of a hung step and left orphans | Output was buffered until exit, so a job-level timeout or cancel wrote no evidence. Only the direct child was killed, so docker CLIs kept running. | Own process group, line-by-line redacted streaming, SIGTERM then SIGKILL to the group, and evidence always written (exit 130, category `cancelled`). | `scripts/ci/run.py` |
| Evicted pods failed rollout verification | Failed or Evicted pods keep their labels, so a healthy rollout (and its rollback check) reported a pod-count mismatch. | Ignore pods in `Failed` or `Succeeded` phase. | `scripts/ci/verify_rollout.py` |
| VM disk accumulation | `/opt/nexora/releases/*`, the tarballs and rollback state were never removed. | Keep the five newest releases and a week of state; remove the tarball after extracting it. | `deploy/gcp/deploy_on_vm.sh`, `cloudbuild.yaml` |
| Regression test lost end-to-end coverage | The AST-safe rewrite only rebuilt the Pydantic model. | Import the repaired app in a subprocess and assert 200 `{"id": 1, ...}` and 422 when a client field is missing. | `tests/test_remediation.py` |

### Validation evidence (second pass)

| Check | Result |
|---|---|
| Local suite | 325 passed, 6 Linux-only skipped, 12 integration deselected. Ruff, AST gate, Bandit and `bash -n` all clean. |
| Linux-only deploy controls (Ubuntu container, real `deploy_on_vm.sh` with command doubles) | 6 of 6 passed: rollback verified, `rollback_failed` reported, live Lease refused before any change, expired Lease taken over, unready backend not blocking, flock contention |
| Repeated hosted CI, final revision `9731f48` | 46480403200, 46482478755, 46483368939, 46484319802, 46485416168: **5 of 5 success**, every job, 278 to 364 s, no reruns. Earlier branch revisions 46474180353 and 46475499192 also succeeded. |
| Controlled failure: failing unit test | 46480464630: stopped at Pytest. Evidence: `pytest 1 test_failure attempts=1`, `pytest-diagnosis.json`. Publish skipped. |
| Controlled failure: forbidden `exec()` | 46480470571: stopped at AST analysis. Evidence: `ast 1 security_gate attempts=1`. |
| CI evidence into the RAG diagnosis | `pytest-diagnosis.json` POSTed to the live cloud `/api/diagnose`. In 42 s it named the failing test and assertion and cited the `github_actions_errors.md#Failed unit tests` runbook. |
| Gate against the real GitHub API | `7f59cf2` admit: rejected (run 46459872628 failure), current: yes. `95d9a08` admit: accepted (run 46430192708), current: superseded and marker written. |
| Lease on the live K3s cluster | Acquire; second holder refused (75); wrong-holder release refused; release; expired Lease taken over; release. The Lease was absent before and after. |
| `verify_rollout.py` on the live VM (read-only) | Backend and frontend: replicas ready, digest `sha256:ae9fc004...` verified, HTTP 200 |

The controlled-failure branches were deleted after their runs.

## Remaining risks (after the second pass)

- **Not active in production until merged.** `main` still carries the pre-audit Cloud Build config, so a commit that fails GitHub CI is still deployed today (as `7f59cf2` was). Merging this branch activates the gate. The first main push after merging is the real end-to-end proof and should be watched.
- **Frozen Debian snapshot vs. live CVE database.** Builds are reproducible, but once Debian ships a fix for a HIGH/CRITICAL package, Trivy (`--ignore-unfixed`) fails every commit until `DEBIAN_SNAPSHOT` is bumped in each recipe. This is intentional fail-closed behaviour; nothing bumps it automatically. snapshot.debian.org throttling (5xx) is also an unmitigated, though unobserved, external risk.
- **No retries on the GitHub API reads in the gate.** One 5xx or DNS failure during the up-to-20-minute wait fails the build closed (nothing is deployed) and needs a manual rerun. Not observed, so no retry was added. Re-running a failed CI attempt does not re-trigger Cloud Build.
- **The rollback restores only the backend and frontend pod templates.** The ConfigMap (`VALIDATION_IMAGE`), the Ollama manifest and the Services stay at the new revision.
- **Job protection is a point-in-time check.** A generation job submitted after the check can still be interrupted by the backend's Recreate rollout. Active jobs fail the deploy rather than waiting.
- The flock waits up to 600 s rather than refusing, so overlapping deploys queue.
- Branch protection could not be set (HTTP 403 on the private-repository plan). Repository administrators can still change workflows.


## Follow-up: verified GHCR visibility delay during Studio deployment

Run [46537189724](https://github.com/thakuraastha/NEXORA-AI/actions/runs/46537189724), main `143eb6c`, passed all tests and all security jobs. Publishing pushed both architecture images and created index `sha256:ec96c6e0c7526959f3b480733b759af11397377b62188fef3da56b259bf9ab74`; the immediate final inspect returned `not found` at 23:38:29 UTC on 30 November 2026. A subsequent authenticated registry read returned HTTP 200 for that exact index and both constituent digests. Re-running only the failed publish job succeeded on attempt 2 using the same tested image artifact. This is observed read-after-write visibility behavior, distinct from the earlier deterministic failures.

The publish check now polls only the exact single-line `ERROR: <exact commit image>: not found` response after successful pushes and manifest creation. It makes at most three read-only inspections, with delays of two and four seconds and a 30-second timeout per read. Authentication, multiline/ambiguous errors, TLS/network failures, tests, scans, pushes and deployment operations are not retried. Persistent absence remains a failure. Structured output records each read attempt. The helper is included in standalone repository publication, and controlled tests cover eventual visibility, persistent absence, authentication, network and ambiguous responses. No security gate or approval was removed.
