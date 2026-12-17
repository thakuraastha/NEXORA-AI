# Rollout trial run 20261217T085716Z (run 3d)

The four files `trials.jsonl`, `run.json` and `run-complete.json` (written by the harness on the VM) and `summary.json` (`scripts/summarize_rollout_trials.py` output) are copied byte-for-byte; nothing was re-measured or edited. The [index](../README.md) compares this run with the others.

## What ran

- 2026-12-17T08:57:16.481988+00:00 to 2026-12-17T09:23:34.691742+00:00 (UTC), 20 trials.
- Google Cloud VM `nexora-vm`, c3-standard-8 (8 vCPU, 32 GiB), single-node K3s; trial Deployments in namespace `nexora-ablation` (fixture `rollout-trial-20261217t085716z`: one replica, `maxUnavailable: 0`, `maxSurge: 1`, `progressDeadlineSeconds: 90`).
- Fixture image `asia-south1-docker.pkg.dev/gen-lang-client-0103573973/nexora/platform@sha256:43882cdcfb023716eeec77151efa5e08c98e82407d88c17c052e09698be01615`. The deployed platform was `main` at `51eb642`.
- Harness and backend code: branch `fix/trial-harness-fence` (PR #82, not merged when this was written) at commit `f5a30a7`, copied into the runner Pod; the deployed image supplied only the Python dependencies.
- Deadlines `production_phased`: startup 90 s, readiness 15 s, stability window 15 s (the production defaults).
- Image pull policy `IfNotPresent`, image cache: warm (the fixture image is already on the node; not removed between trials). Seed 42, 5 trials per scenario, rejected healthy candidates observed for up to 180 s.
- Availability probe on (every 0.5 s): 2610 samples, 0 failed.
- Inference load (`--inference-load`): `qwen2.5-coder:7b` through Ollama, concurrency 2, up to 20 requests per trial; 188 sent, 188 answered, 0 failed.

| Scenario | Injected fault | Expected | Detection (patch to decision), s, min to max |
| --- | --- | --- | --- |
| `healthy` | none | accept | 20.9776 to 21.2607 |
| `readiness` | /health answers HTTP 503 | reject | 90.0024 to 91.7831 |
| `crash` | process exits with ModuleNotFoundError at start | reject | 2.1499 to 2.2943 |
| `image_pull` | image reference on a registry that does not resolve | reject | 90.546 to 92.1012 |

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
| Restores of rejected candidates | 15: `recovered` 15; verified by the harness's own check 11 |
| Healthy time-to-ready, s | n = 5; mean 4.3277, SD 0.0737, median 4.3066, min 4.2427, max 4.4084 |
| Recovery duration, s | n = 11; mean 69.7452, SD 46.5295, median 108.8305, min 21.0191, max 110.9999 |
| Downtime, s | 20 trials probed; mean 0.0, max 0.0 |

## Findings

- With inference load: 188 Ollama requests sent, 188 answered, 0 failed (4 to 16 per trial).
- Decisions: 20 of 20 correct. Classes: 20 of 20.
- Restores: no `rollback_failed`; all 15 restores recorded `recovered` (accepted by the phased verifier).
- **Recovery statistic covers 11 of 15 restores.** Readiness trials 1, 4, 16 and 17 have `verified: false` and
  `recovery_seconds: null`: the harness's own post-restore check used a stricter rule than the verifier and did
  not count a restore while the rejected pod was still terminating. Fixed afterwards in PR #82 commit `7a0a89b`
  (the harness now checks with the verifier's rule); no run with that fix is recorded here.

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
| `trials.jsonl` | `9877cd81b7424aeb34b9f9ac9c4a09afaac52b2a80ebdc8659e0a1e188e3f88c` |
| `run.json` | `9f6a9ce0e7eb7cd1c20385a7b365e43af86e20f22a3b64b713c0789e10cb59e1` |
| `run-complete.json` | `ebfc1f6165146529e777c8c3000cfb552b1593398263aea0919d5cfdfa4c873c` |
| `summary.json` | `04b7b2a761bf4c0c6f1ce84f77ab4f085b3c12df8c00311327e5d14d4d14242f` |

`python -m scripts.summarize_rollout_trials docs/research/rollout-trials/20261217T085716Z` reproduces `summary.json` byte-for-byte (checked with `main` at `51eb642`).
