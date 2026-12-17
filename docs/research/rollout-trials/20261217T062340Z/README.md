# Rollout trial run 20261217T062340Z (run 2)

The four files `trials.jsonl`, `run.json` and `run-complete.json` (written by the harness on the VM) and `summary.json` (`scripts/summarize_rollout_trials.py` output) are copied byte-for-byte; nothing was re-measured or edited. The [index](../README.md) compares this run with the others.

## What ran

- 2026-12-17T06:23:40.945756+00:00 to 2026-12-17T07:03:24.851141+00:00 (UTC), 35 trials.
- Google Cloud VM `nexora-vm`, c3-standard-8 (8 vCPU, 32 GiB), single-node K3s; trial Deployments in namespace `nexora-ablation` (fixture `rollout-trial-20261217t062340z`: one replica, `maxUnavailable: 0`, `maxSurge: 1`, `progressDeadlineSeconds: 90`).
- Fixture image `asia-south1-docker.pkg.dev/gen-lang-client-0103573973/nexora/platform@sha256:43882cdcfb023716eeec77151efa5e08c98e82407d88c17c052e09698be01615`. The deployed platform was `main` at `51eb642`.
- Harness and backend code: branch `fix/trial-harness-fence` (PR #82, not merged when this was written) at commit `9c24136`, copied into the runner Pod; the deployed image supplied only the Python dependencies.
- Deadlines `production_phased`: startup 90 s, readiness 15 s, stability window 15 s (the production defaults).
- Image pull policy `IfNotPresent`, image cache: warm (the fixture image is already on the node; not removed between trials). Seed 42, 5 trials per scenario, rejected healthy candidates observed for up to 180 s.
- Availability probe on (every 0.5 s): 4737 samples, 0 failed.
- No inference load.

| Scenario | Injected fault | Expected | Detection (patch to decision), s, min to max |
| --- | --- | --- | --- |
| `healthy` | none | accept | 20.9081 to 23.0013 |
| `slow_start` | healthy application that sleeps before serving (--slow-start-seconds) | accept | 80.7037 to 81.2195 |
| `readiness` | /health answers HTTP 503 | reject | 91.1065 to 91.6711 |
| `crash` | process exits with ModuleNotFoundError at start | reject | 2.1508 to 2.214 |
| `image_pull` | image reference on a registry that does not resolve | reject | 91.3814 to 91.607 |
| `oom` | allocates 512 MiB under a 64 MiB memory limit | reject | 2.154 to 2.226 |
| `unschedulable` | nodeSelector that no node matches | reject | 91.3403 to 91.5688 |

## Results

| Measure | Value |
| --- | --- |
| Confusion matrix | healthy accepted 10, healthy rejected 0, faulty accepted 0, faulty rejected 25 |
| False rejection rate | 0/10, Wilson 95% 0.0 to 0.2775 |
| False acceptance rate | 0/25, Wilson 95% 0.0 to 0.1332 |
| `healthy` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `healthy` 5 |
| `slow_start` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `healthy` 5 |
| `readiness` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `readiness_probe_failure` 5 |
| `crash` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `application_crash` 5 |
| `image_pull` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `image_pull_failure` 5 |
| `oom` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `resource_exhaustion` 5 |
| `unschedulable` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `scheduling_failure` 5 |
| Restores of rejected candidates | 25: `recovered` 25; verified by the harness's own check 25 |
| Healthy time-to-ready, s | n = 10; mean 34.7756, SD 31.2651, median 35.2756, min 4.2874, max 64.6074 |
| Recovery duration, s | n = 25; mean 74.5741, SD 44.6425, median 110.1372, min 20.9373, max 110.4587 |
| Downtime, s | 35 trials probed; mean 0.0, max 0.0 |

## Findings

- Seven scenarios, 35 trials. Decisions: 35 of 35 correct. Classes: 35 of 35.
- Restores: all 25 rejected candidates were restored and verified; no `rollback_failed`.
- Slow starts (the application sleeps before serving; the harness default `--slow-start-seconds` is 60, and the
  value is not recorded in `run.json`) were accepted, with time-to-ready 64.1735 to 64.6074 s (5 trials). The
  plain healthy candidates were ready in 4.2874 to 6.3778 s. The summary's healthy time-to-ready (n = 10) pools
  both.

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
| `trials.jsonl` | `3b39038246ea026efa0157e3a1903eeaeffbcf4492b3dbe29cdc07e2f1d8318a` |
| `run.json` | `e3a1711534e57775b1ba7e4cb58c2d43a07f9523b03f8aa4e480c7496c651ce3` |
| `run-complete.json` | `df9889510a860996448211edf8e287e52ec082b7e767668d256c8ebeb838fde4` |
| `summary.json` | `425677bfe6602ac969334a2c01cb26e7f0e887e28d1b211af52d41f121d20ad8` |

`python -m scripts.summarize_rollout_trials docs/research/rollout-trials/20261217T062340Z` reproduces `summary.json` byte-for-byte (checked with `main` at `51eb642`).
