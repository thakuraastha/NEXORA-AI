# Rollout trial run 20261217T070640Z (run 3)

The four files `trials.jsonl`, `run.json` and `run-complete.json` (written by the harness on the VM) and `summary.json` (`scripts/summarize_rollout_trials.py` output) are copied byte-for-byte; nothing was re-measured or edited. The [index](../README.md) compares this run with the others.

## What ran

- 2026-12-17T07:06:40.361948+00:00 to 2026-12-17T07:33:16.185720+00:00 (UTC), 20 trials.
- Google Cloud VM `nexora-vm`, c3-standard-8 (8 vCPU, 32 GiB), single-node K3s; trial Deployments in namespace `nexora-ablation` (fixture `rollout-trial-20261217t070640z`: one replica, `maxUnavailable: 0`, `maxSurge: 1`, `progressDeadlineSeconds: 90`).
- Fixture image `asia-south1-docker.pkg.dev/gen-lang-client-0103573973/nexora/platform@sha256:43882cdcfb023716eeec77151efa5e08c98e82407d88c17c052e09698be01615`. The deployed platform was `main` at `51eb642`.
- Harness and backend code: branch `fix/trial-harness-fence` (PR #82, not merged when this was written) at commit `9c24136`, copied into the runner Pod; the deployed image supplied only the Python dependencies.
- Deadlines `production_phased`: startup 90 s, readiness 15 s, stability window 15 s (the production defaults).
- Image pull policy `IfNotPresent`, image cache: warm (the fixture image is already on the node; not removed between trials). Seed 42, 5 trials per scenario, rejected healthy candidates observed for up to 180 s.
- Availability probe on (every 0.5 s): 2617 samples, 0 failed.
- Inference load (`--inference-load`): `qwen2.5-coder:7b` through Ollama, concurrency 2, up to 20 requests per trial; 184 sent, 184 answered, 0 failed.

| Scenario | Injected fault | Expected | Detection (patch to decision), s, min to max |
| --- | --- | --- | --- |
| `healthy` | none | accept | 21.2185 to 23.341 |
| `readiness` | /health answers HTTP 503 | reject | 90.4628 to 91.1331 |
| `crash` | process exits with ModuleNotFoundError at start | reject | 2.201 to 2.4046 |
| `image_pull` | image reference on a registry that does not resolve | reject | 90.7936 to 92.0248 |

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
| Restores of rejected candidates | 15: `recovered` 10, `rollback_failed` 5; verified by the harness's own check 10 |
| Healthy time-to-ready, s | n = 5; mean 4.7974, SD 0.9831, median 4.3481, min 4.3103, max 6.5531 |
| Recovery duration, s | n = 10; mean 65.8349, SD 46.8824, median 65.7103, min 21.2332, max 111.0451 |
| Downtime, s | 20 trials probed; mean 0.0, max 0.0 |

## Findings

- With inference load: 184 Ollama requests sent, 184 answered, 0 failed (4 to 16 per trial).
- Decisions: 20 of 20 correct. Classes: 20 of 20.
- Restores: all 5 readiness restores (trials 1, 4, 8, 16, 17) recorded `rollback_failed`, reason
  `recovery verification failed: stabilization_timeout`. Crash and image-pull restores: 10 of 10 verified.
- Same harness commit as run 2, which had no failed restore without load.
- Fix before run 3b (commit `609ae46`): the stability window is judged by the release's own pods, and the evidence
  of a failed restore is kept.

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
| `trials.jsonl` | `acf9b0822a2f75ffc16511f805e159c81308dce0120c4ff7c9fe1ff47356987d` |
| `run.json` | `2a8a73a2ec7db7a114897008c98c6a78965c4127399d2186e024a0bcfc52eb4a` |
| `run-complete.json` | `a67920716a2ab6a01de3cd9ea49cec1547a6c9f1e9f425c2cad67d1333adb5e4` |
| `summary.json` | `220824dc394b363c1a0c077c2e46667a4c955dea8bd17fe46e09ea4a9938ce1a` |

`python -m scripts.summarize_rollout_trials docs/research/rollout-trials/20261217T070640Z` reproduces `summary.json` byte-for-byte (checked with `main` at `51eb642`).
