# GitHub Actions failures

## Workflow failure
Inspect the first failed step, exact commit SHA, job logs and permissions. A skipped downstream publish is expected after tests fail. Do not infer success from a dispatch response. For GHCR permission denied, confirm packages:write and the trusted main push event. Pull-request workflows must never run on the privileged local runner.

## Failed unit tests
Read the assertion diff and test fixture at the failing commit. A failing test must block container publication and deployment. Reproduce tests only inside a resource-limited sandbox for generated source. Suggest a code fix with new regression coverage; do not weaken an assertion merely to make CI pass.
