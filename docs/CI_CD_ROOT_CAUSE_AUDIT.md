# NEXORA CI/CD root-cause audit

Audit started 30 November 2026 (IST). Status: candidate fixes under validation; production reliability is not yet established.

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

Pull requests keep read-only package permissions. Publishing still needs verify, platform-security and full-history secret scanning, and only runs on trusted main pushes. No vulnerability allowlist, gate suppression, assert removal or test retry was added. Cloud Build's CI-read Secret is exposed only to its gate step; it must be granted read access to the existing GitHub Secret before activation. Prefer a dedicated read-only Actions credential when replacing the existing approved credential.

Application releases retain the separate exact-image human approval, trusted CI/CD provenance, namespace Lease, immutable-image checks, smoke checks, durable attempt handling and verified rollback. The legacy `minikube-local` deployment environment name is retained because it is a validated API protocol value, not a statement that the cloud uses Minikube. Platform rollout changes do not automatically approve/publish a generated application.

## Retry policy

No historical sample established a transient registry/PyPI/GitHub network failure as a confirmed cause. Therefore this change does not add blanket retry loops. A failed test, rejected AST, CVE, missing credential, wrong architecture or exhausted disk remains a failure on the first attempt. The only polling is bounded waiting for normal CI-in-progress/readiness state. Scanner/cache availability never converts a failed gate to success.

## Validation ledger

Baseline: 294 existing tests pass locally even though the standalone AST gate rejects the regression test. That difference demonstrates why a unit suite alone is not pipeline validation. Repeated baseline Actions attempt 2 failed at the same AST call.

Candidate local checks: AST, Ruff, Bandit, shell syntax and YAML parsing pass. The expanded suite reports 310 passed, three Linux-only controls skipped on macOS and 12 existing infrastructure integration tests deselected. Linux controls must execute on Ubuntu CI; this is not evidence of successful live-cluster fault injection.

Repeated remote candidate runs and controlled-failure results: pending. Do not call the pipeline fixed or deploy this candidate based solely on these local checks.

## Residual limits

Hash locks and snapshots control package/artifact selection; they do not establish bit-for-bit equality of arbitrary Docker builds. GitHub-hosted runner kernels/tool images, remote service availability, package retention and vulnerability database updates remain external inputs. Security DB updates may intentionally turn a previously green image red. The live VM showed 50 GB free disk, about 28 GB available memory and a Ready node at baseline; this does not prove future resource safety under every AI workload.

The cloud trigger and production scripts remain unchanged until reviewed candidate changes are activated. A production main-push test and an explicitly approved application release are distinct from branch/workflow-dispatch validation. Do not merge, activate a new deployment or manufacture an approval merely to make this report green.
