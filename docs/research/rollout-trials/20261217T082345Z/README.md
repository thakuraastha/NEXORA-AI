# Rollout trial run 20261217T082345Z (run 3c)

The four files `trials.jsonl`, `run.json` and `run-complete.json` (written by the harness on the VM) and `summary.json` (`scripts/summarize_rollout_trials.py` output) are copied byte-for-byte; nothing was re-measured or edited. The [index](../README.md) compares this run with the others.

## What ran

- 2026-12-17T08:23:45.899225+00:00 to 2026-12-17T08:50:12.600752+00:00 (UTC), 20 trials.
- Google Cloud VM `nexora-vm`, c3-standard-8 (8 vCPU, 32 GiB), single-node K3s; trial Deployments in namespace `nexora-ablation` (fixture `rollout-trial-20261217t082345z`: one replica, `maxUnavailable: 0`, `maxSurge: 1`, `progressDeadlineSeconds: 90`).
- Fixture image `asia-south1-docker.pkg.dev/gen-lang-client-0103573973/nexora/platform@sha256:43882cdcfb023716eeec77151efa5e08c98e82407d88c17c052e09698be01615`. The deployed platform was `main` at `51eb642`.
- Harness and backend code: branch `fix/trial-harness-fence` (PR #82, not merged when this was written) at commit `741934e`, copied into the runner Pod; the deployed image supplied only the Python dependencies.
- Deadlines `production_phased`: startup 90 s, readiness 15 s, stability window 15 s (the production defaults).
- Image pull policy `IfNotPresent`, image cache: warm (the fixture image is already on the node; not removed between trials). Seed 42, 5 trials per scenario, rejected healthy candidates observed for up to 180 s.
- Availability probe on (every 0.5 s): 2630 samples, 0 failed.
- Inference load (`--inference-load`): `qwen2.5-coder:7b` through Ollama, concurrency 2, up to 20 requests per trial; 187 sent, 187 answered, 0 failed.

| Scenario | Injected fault | Expected | Detection (patch to decision), s, min to max |
| --- | --- | --- | --- |
| `healthy` | none | accept | 22.941 to 23.2837 |
| `readiness` | /health answers HTTP 503 | reject | 90.3807 to 91.9749 |
| `crash` | process exits with ModuleNotFoundError at start | reject | 2.1587 to 2.2905 |
| `image_pull` | image reference on a registry that does not resolve | reject | 90.5478 to 91.9573 |

## Results

| Measure | Value |
| --- | --- |
| Confusion matrix | healthy accepted 5, healthy rejected 0, faulty accepted 0, faulty rejected 15 |
| False rejection rate | 0/5, Wilson 95% 0.0 to 0.4345 |
| False acceptance rate | 0/15, Wilson 95% 0.0 to 0.2039 |
| `healthy` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `healthy` 5 |
| `readiness` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `readiness_probe_failure` 5 |
| `crash` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `application_crash` 5 |
| `image_pull` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `image_pull_failure` 5 |
| Restores of rejected candidates | 15: `recovered` 12, `rollback_failed` 3; verified by the harness's own check 12 |
| Healthy time-to-ready, s | n = 5; mean 6.3908, SD 0.0811, median 6.3559, min 6.2931, max 6.4838 |
| Recovery duration, s | n = 12; mean 73.1995, SD 45.9634, median 109.8247, min 20.9832, max 110.8197 |
| Downtime, s | 20 trials probed; mean 0.0, max 0.0 |

## Findings

- With inference load: 187 Ollama requests sent, 187 answered, 0 failed (4 to 16 per trial).
- Decisions: 20 of 20 correct. Classes: 20 of 20.
- Restores: readiness trials 4, 16 and 17 still recorded `rollback_failed`, with the same recorded reason as run 3b
  (`stabilization_timeout (... terminating=1)`). The new stability-window detail added by `741934e` was absent.
  As analysed in commit `f5a30a7`, the failure was the readiness deadline expiring: readiness required no
  terminating replica, and under load the rejected pod's termination outlasted the 15 s readiness deadline. The
  expiry was labelled with the classifier's fallback class.
- Fix before run 3d (commit `f5a30a7`): readiness is judged by the release's own pods; a terminating pod of the
  replaced release does not hold it back.

## Definitions (from `run.json` and `summary.json`)

- `detection_seconds`: Patch until the verifier accepted or rejected the candidate.
- `time_to_ready_seconds`: Patch until the candidate was Ready and the rollout converged (also measured for a rejected healthy candidate, by continued observation).
- `recovery_seconds`: Patch until the restored previous template was Ready and passed /health; includes detection and, for a rejected healthy candidate, the observation time.
- `downtime_seconds`: Only with --availability-probe: time the fixture Service did not answer /health.
- Recovery duration in the summary: Patch until the restored previous template was Ready and passed /health (verified recoveries of rejected candidates). An old replica may keep serving meanwhile, so this is not downtime.
- Recovery duration is not downtime. Downtime is reported only because every trial polled the Service; with one replica and `maxUnavailable: 0` the old replica kept serving while the candidate was judged and restored.

## Not measured

- Uncached images: the fixture image was already on the node in every trial (the image-pull fault points at a registry that does not resolve). Also multi-node clusters and other resource profiles.
- Production MTTR, human or conventional-CI/CD baselines.
- The platform's own deploy and rollback: these trials exercise the application release verifier and restore on a fixture Deployment, not `deploy_on_vm.sh`.

## Files

| File | SHA-256 |
| --- | --- |
| `trials.jsonl` | `f2fabfd2cee5ad52ad7931ac2c5cd46e3b63c8cd539b5078f63eee94a359328c` |
| `run.json` | `a5670d0cd00bfbb447044723dc492dc2fc2257a9cfee86680feecd13af611bdd` |
| `run-complete.json` | `241e7e5165d3d111b9b87b8bcaf0e03ee6287fcda573df5319ee967577d49f72` |
| `summary.json` | `889cddc1b9e0fb8e94ae118162ed371d11f54258606da51adb6a0a057cc80f4a` |

`python -m scripts.summarize_rollout_trials docs/research/rollout-trials/20261217T082345Z` reproduces `summary.json` byte-for-byte (checked with `main` at `51eb642`).
