# Rollout trial run 20261217T074417Z (run 3b)

The four files `trials.jsonl`, `run.json` and `run-complete.json` (written by the harness on the VM) and `summary.json` (`scripts/summarize_rollout_trials.py` output) are copied byte-for-byte; nothing was re-measured or edited. The [index](../README.md) compares this run with the others.

## What ran

- 2026-12-17T07:44:17.835603+00:00 to 2026-12-17T08:10:57.833933+00:00 (UTC), 20 trials.
- Google Cloud VM `nexora-vm`, c3-standard-8 (8 vCPU, 32 GiB), single-node K3s; trial Deployments in namespace `nexora-ablation` (fixture `rollout-trial-20261217t074417z`: one replica, `maxUnavailable: 0`, `maxSurge: 1`, `progressDeadlineSeconds: 90`).
- Fixture image `asia-south1-docker.pkg.dev/gen-lang-client-0103573973/nexora/platform@sha256:43882cdcfb023716eeec77151efa5e08c98e82407d88c17c052e09698be01615`. The deployed platform was `main` at `51eb642`.
- Harness and backend code: branch `fix/trial-harness-fence` (PR #82, not merged when this was written) at commit `609ae46`, copied into the runner Pod; the deployed image supplied only the Python dependencies.
- Deadlines `production_phased`: startup 90 s, readiness 15 s, stability window 15 s (the production defaults).
- Image pull policy `IfNotPresent`, image cache: warm (the fixture image is already on the node; not removed between trials). Seed 42, 5 trials per scenario, rejected healthy candidates observed for up to 180 s.
- Availability probe on (every 0.5 s): 2613 samples, 0 failed.
- Inference load (`--inference-load`): `qwen2.5-coder:7b` through Ollama, concurrency 2, up to 20 requests per trial; 182 sent, 182 answered, 0 failed.

| Scenario | Injected fault | Expected | Detection (patch to decision), s, min to max |
| --- | --- | --- | --- |
| `healthy` | none | accept | 21.0249 to 23.3343 |
| `readiness` | /health answers HTTP 503 | reject | 90.185 to 92.0516 |
| `crash` | process exits with ModuleNotFoundError at start | reject | 2.1532 to 2.2863 |
| `image_pull` | image reference on a registry that does not resolve | reject | 90.371 to 92.0486 |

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
| Healthy time-to-ready, s | n = 5; mean 5.5839, SD 1.1389, median 6.3824, min 4.2618, max 6.4691 |
| Recovery duration, s | n = 12; mean 72.932, SD 45.6457, median 109.2819, min 21.095, max 111.0111 |
| Downtime, s | 20 trials probed; mean 0.0, max 0.0 |

## Findings

- With inference load: 182 Ollama requests sent, 182 answered, 0 failed (4 to 15 per trial).
- Decisions: 20 of 20 correct. Classes: 20 of 20.
- Restores: readiness trials 8, 16 and 17 recorded `rollback_failed`. The recorded reason shows the restored
  release healthy with one terminating pod of the rejected release:
  `stabilization_timeout (deployment status replicas=1 updated=1 ready=1 available=1 unavailable=0 terminating=1)`.
- Fix before run 3c (commit `741934e`): the stability window fails only on a restart, a replacement pod, a pod
  that is not Ready or too few ready pods.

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
| `trials.jsonl` | `b781facf14758ef71bb5a1211c958842ee3390b517c3502edfac0a44d53dd8c4` |
| `run.json` | `d3031e5bed27c4e27827ee874293e7f1aeeccb1f7ee44ef47c71d03518ba4b26` |
| `run-complete.json` | `e80f420e87ecee144cfd4380ede63a1b8108c11b03ce1e63aaa02017de14226d` |
| `summary.json` | `8049ab05254eddcd7fac21dcf57bacf3a5bd5d008acf855b1e27a25c3c556bdf` |

`python -m scripts.summarize_rollout_trials docs/research/rollout-trials/20261217T074417Z` reproduces `summary.json` byte-for-byte (checked with `main` at `51eb642`).
