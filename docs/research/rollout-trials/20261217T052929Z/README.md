# Rollout trial run 20261217T052929Z (run 1)

The four files `trials.jsonl`, `run.json` and `run-complete.json` (written by the harness on the VM) and `summary.json` (`scripts/summarize_rollout_trials.py` output) are copied byte-for-byte; nothing was re-measured or edited. The [index](../README.md) compares this run with the others.

## What ran

- 2026-12-17T05:29:29.603979+00:00 to 2026-12-17T05:51:56.968698+00:00 (UTC), 20 trials.
- Google Cloud VM `nexora-vm`, c3-standard-8 (8 vCPU, 32 GiB), single-node K3s; trial Deployments in namespace `nexora-ablation` (fixture `rollout-trial-20261217t052929z`: one replica, `maxUnavailable: 0`, `maxSurge: 1`, `progressDeadlineSeconds: 90`).
- Fixture image `asia-south1-docker.pkg.dev/gen-lang-client-0103573973/nexora/platform@sha256:43882cdcfb023716eeec77151efa5e08c98e82407d88c17c052e09698be01615`. The deployed platform was `main` at `51eb642`.
- Harness and backend code: branch `fix/trial-harness-fence` (PR #82, not merged when this was written) at commit `dffda27`, copied into the runner Pod; the deployed image supplied only the Python dependencies.
- Deadlines `production_phased`: startup 90 s, readiness 15 s, stability window 15 s (the production defaults).
- Image pull policy `IfNotPresent`, image cache: warm (the fixture image is already on the node; not removed between trials). Seed 42, 5 trials per scenario, rejected healthy candidates observed for up to 180 s.
- Availability probe on (every 0.5 s): 2602 samples, 0 failed.
- No inference load.

| Scenario | Injected fault | Expected | Detection (patch to decision), s, min to max |
| --- | --- | --- | --- |
| `healthy` | none | accept | 20.2948 to 22.6502 |
| `readiness` | /health answers HTTP 503 | reject | 90.1598 to 91.7233 |
| `crash` | process exits with ModuleNotFoundError at start | reject | 2.0575 to 2.1064 |
| `image_pull` | image reference on a registry that does not resolve | reject | 90.1733 to 91.9536 |

## Results

| Measure | Value |
| --- | --- |
| Confusion matrix | healthy accepted 5, healthy rejected 0, faulty accepted 0, faulty rejected 15 |
| False rejection rate | 0/5, Wilson 95% 0.0 to 0.4345 |
| False acceptance rate | 0/15, Wilson 95% 0.0 to 0.2039 |
| `healthy` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `healthy` 5 |
| `readiness` | decisions 5/5; class 2/5 (Wilson 95% 0.1176 to 0.7693); predicted: `startup_timeout` 3, `readiness_probe_failure` 2 |
| `crash` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `application_crash` 5 |
| `image_pull` | decisions 5/5; class 5/5 (Wilson 95% 0.5655 to 1.0); predicted: `image_pull_failure` 5 |
| Restores of rejected candidates | 15: `recovered` 12, `rollback_failed` 3; verified by the harness's own check 12 |
| Healthy time-to-ready, s | n = 5; mean 5.3824, SD 1.1474, median 6.1776, min 4.0974, max 6.2663 |
| Recovery duration, s | n = 12; mean 72.4572, SD 45.8801, median 108.6512, min 20.3158, max 110.3705 |
| Downtime, s | 20 trials probed; mean 0.0, max 0.0 |

## Findings

- Decisions: 20 of 20 correct. Classes: 17 of 20. Readiness trials 1, 4 and 8 were labelled `startup_timeout`
  instead of `readiness_probe_failure`. The readiness fault answers `/health` with HTTP 503, so the startupProbe
  fails too; the kubelet kills the container when the startupProbe budget runs out, at the same moment as the
  90 s startup deadline, and the classifier ranked that kill first.
- Restores: readiness trials 1, 4 and 17 recorded `rollback_failed` with no reason (their `recovery` record has no
  `detail`). The other 12 rejected candidates were restored and verified.
- Fix before run 1b (commit `3021992`): a startup-probe kill after HTTP-error answers is classified as a readiness
  failure, and the reason a restore failed is recorded.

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
| `trials.jsonl` | `013a72e072424a635631cbd8889694e9cdd15381e0906e174d2d8ff3cba249bf` |
| `run.json` | `4a5d3ff7b22314b6c97da08a877f41ceac690337d44d75dd8b1f0bb328390df6` |
| `run-complete.json` | `d94f09ed7f2a6eefdc977e39dc093c7069dacf585e41cfdce06746fdfc00c0c4` |
| `summary.json` | `ad2232c638c2e5fb40d8d2b742ce0a958632fb5273d1817a44d1b86de288d132` |

`python -m scripts.summarize_rollout_trials docs/research/rollout-trials/20261217T052929Z` reproduces `summary.json` byte-for-byte (checked with `main` at `51eb642`).
