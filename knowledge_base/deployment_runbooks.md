# Deployment recovery runbook

## New rollout fails
Only deploy a tested immutable SHA-tagged image after protected-environment approval. Record the current healthy template and revision before replacing it. Serialize operations with the namespace's nexora-operation-lock Lease. Wait for observed generation, updated/ready/available replicas and configured readiness probes. An LLM never determines health.

## Verified recovery
On new-release failure, restore the exact previous healthy pod template and wait for the resulting rollout. Record failed revision, restored revision and verification result. If recovery checks fail, report rollback_failed, preserve logs and escalate to the operator. Never label the deployment recovered based on a successful patch request alone.

## Stale operation lock
After a process crash, inspect all active deployment processes before an administrator deletes the nexora-operation-lock Lease. Locks are deliberately not stolen automatically, preventing overlapping mutations after long timeouts.
