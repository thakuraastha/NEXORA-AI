# GitHub Actions failures

## Workflow failure
Inspect the first failed step, exact commit SHA, job logs and permissions. A skipped downstream publish is expected after tests fail. Do not infer success from a dispatch response. For GHCR permission denied, confirm packages:write and the trusted main push event. Pull-request workflows must never run on the privileged local runner.

## Failed unit tests
Read the assertion diff and test fixture at the failing commit. A failing test must block container publication and deployment. Reproduce tests only inside a resource-limited sandbox for generated source. Suggest a code fix with new regression coverage; do not weaken an assertion merely to make CI pass.

## CI admission rejected source: forbidden exec or eval
A literal forbidden dynamic-execution call in a regression test still violates the AST admission policy. Keep the admission gate. Compile or parse repaired source and validate the resulting declarative schema without evaluating source text. Do not rename the same operation to evade the gate, ignore the test, or retry a deterministic rejection. Example observed 30 November 2026: tests/test_remediation.py used exec(compile(...)); the unchanged commit failed on two attempts.

## Trivy HIGH or CRITICAL findings
An exit-code-1 report with VulnerabilityID, installed version and FixedVersion is a security rejection, not a transient infrastructure failure. Update the pinned dependency or reviewed Debian snapshot, rebuild and scan again. Preserve HIGH/CRITICAL, ignore-unfixed policy and fail-closed publication. A scanner crash or missing JSON report is not proof of a clean image. A negative control must show the expected vulnerability in the report, not merely a nonzero exit.

## No space left on device while exporting image layers
Inspect runner disk usage, image size and whether the PyTorch distribution pulled CUDA libraries. The CPU-only wheel must come from the official CPU index with reviewed hashes. Free only unused build cache after the candidate image is built; keep the actual image for Trivy. Do not retry the same oversized image until it happens to fit or lower scanner severity.

## Exec format error running Node or an ARM64 candidate
Compare manifest platform, Docker image Architecture, runner CPU architecture and emulator installation. A single-architecture digest can identify an ARM binary even when the tag looks generic. Use the reviewed multi-architecture index for Node and explicitly select linux/amd64 or linux/arm64. Emulator startup and HTTP readiness are different from an architecture mismatch. Do not skip ARM64 verification.

## Cloud Build success while GitHub CI failed
These are independent pipelines. Cloud Build must wait for a completed, successful trusted main-push CI run for exactly its full COMMIT_SHA, workflow path and repository. A green run for another SHA, a PR run, a dispatch, an old success followed by a newer failure, or a skipped job is insufficient. The Cloud Build gate fails on a rejected CI result; it polls only queued/in-progress CI with a deadline. Scan the images Cloud Build actually produces before pushing and deploying them.

## Overlapping cloud deployments and interrupted rollout
Use a unique staging directory per BUILD_ID before acquiring the platform file lock. The VM also acquires the existing namespace operation Lease before cluster writes and checks for active generation jobs. Save exact previous pod templates. A failed update must restore and verify readiness, running image digests and HTTP smoke checks, while retaining a nonzero deployment exit status. A failed rollback must say rollback_failed. Never remove a stranded Lease without checking its UID, holder and live processes; do not replay the entire deployment automatically.

## CI evidence and diagnosis inputs
CI uploads redacted step logs, events.jsonl, pytest JUnit results, pip install provenance and Trivy JSON reports as ci-evidence artifacts. Every failed wrapped step emits a *-diagnosis.json payload containing log and project_id, suitable for the existing POST /api/diagnose endpoint with workspace authentication. CI does not transmit credentials to the model, automatically invoke Ollama, or apply an AI-proposed fix. Cache-reservation warnings and HTTP connection-refused messages during bounded startup polling can occur on successful runs; use the actual failed step and exit status to distinguish them from root causes.


### GHCR manifest not found immediately after a successful publish

First distinguish an authorization/repository/tag error from read-after-write visibility. In run 46537189724, both architecture pushes and imagetools create succeeded; the immediate inspect returned not found, while a later authenticated GET returned the exact pushed index and architecture digests. A publish-only rerun with the retained tested images succeeded. After a confirmed successful create, the trusted helper permits at most three read-only inspections, retrying only the exact image's single-line not-found response (2/4-second waits, 30-second read timeout). Do not retry authentication, TLS/network errors, pushes, tests, security checks or deployment. If absence persists, fail and inspect the captured evidence. Never treat a missing image as a successful release.
