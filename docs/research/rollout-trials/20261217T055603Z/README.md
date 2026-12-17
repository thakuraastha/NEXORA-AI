# Rollout trial run 20261217T055603Z (run 1b)

The four files `trials.jsonl`, `run.json` and `run-complete.json` (written by the harness on the VM) and `summary.json` (`scripts/summarize_rollout_trials.py` output) are copied byte-for-byte; nothing was re-measured or edited. The [index](../README.md) compares this run with the others.

## What ran

- 2026-12-17T05:56:03.636006+00:00 to 2026-12-17T06:18:23.191083+00:00 (UTC), 20 trials.
- Google Cloud VM `nexora-vm`, c3-standard-8 (8 vCPU, 32 GiB), single-node K3s; trial Deployments in namespace `nexora-ablation` (fixture `rollout-trial-20261217t055603z`: one replica, `maxUnavailable: 0`, `maxSurge: 1`, `progressDeadlineSeconds: 90`).
- Fixture image `asia-south1-docker.pkg.dev/gen-lang-client-0103573973/nexora/platform@sha256:43882cdcfb023716eeec77151efa5e08c98e82407d88c17c052e09698be01615`. The deployed platform was `main` at `51eb642`.
- Harness and backend code: branch `fix/trial-harness-fence` (PR #82, not merged when this was written) at commit `3021992`, copied into the runner Pod; the deployed image supplied only the Python dependencies.
- Deadlines `production_phased`: startup 90 s, readiness 15 s, stability window 15 s (the production defaults).
- Image pull policy `IfNotPresent`, image cache: warm (the fixture image is already on the node; not removed between trials). Seed 42, 5 trials per scenario, rejected healthy candidates observed for up to 180 s.
- Availability probe on (every 0.5 s): 2614 samples, 0 failed.
- No inference load.

| Scenario | Injected fault | Expected | Detection (patch to decision), s, min to max |
| --- | --- | --- | --- |
| `healthy` | none | accept | 20.8089 to 22.8358 |
| `readiness` | /health answers HTTP 503 | reject | 90.0887 to 91.3371 |
| `crash` | process exits with ModuleNotFoundError at start | reject | 2.1061 to 2.175 |
| `image_pull` | image reference on a registry that does not resolve | reject | 90.6377 to 92.0082 |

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
| Restores of rejected candidates | 15: `recovered` 13, `rollback_failed` 2; verified by the harness's own check 13 |
| Healthy time-to-ready, s | n = 5; mean 5.0652, SD 1.1074, median 4.278, min 4.2148, max 6.2781 |
| Recovery duration, s | n = 13; mean 75.6069, SD 45.1292, median 109.2692, min 20.5739, max 111.5148 |
| Downtime, s | 20 trials probed; mean 0.0, max 0.0 |

## Findings

- Decisions: 20 of 20 correct. Classes: 20 of 20.
- Restores: readiness trials 4 and 16 recorded `rollback_failed`, reason
  `recovery verification failed: stabilization_timeout`. The other 13 were restored and verified.
- Fix before run 2 (commit `9c24136`): a terminating pod of the rejected release no longer breaks the restored
  release's stability window.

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
| `trials.jsonl` | `f82ad0d079ecad7f6b06c856eba9af450b2d310c5ca323fee2949065f627f206` |
| `run.json` | `0a462133f5139daf7c80f607f1b4f134d3d5f4d6f821eb943dce169d67d2b200` |
| `run-complete.json` | `21b5980d4aac364d50fc9f0f0ca97b51f0169753b447fc05f8e708f2ce54a51a` |
| `summary.json` | `e172a1a87be67fde683a87ba57180ffa34c8c2a2d200a35e4c40255339c404b4` |

`python -m scripts.summarize_rollout_trials docs/research/rollout-trials/20261217T055603Z` reproduces `summary.json` byte-for-byte (checked with `main` at `51eb642`).
