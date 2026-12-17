# Rollout trial evidence

Each subdirectory is one run of `scripts/measure_rollout_trials.py`, kept as the harness wrote it. Raw files are
never edited, re-measured or pruned; each run directory has its own README with what ran, what it found and the
SHA-256 of every file. Every number on this page comes from those files (`summary.json` is the output of
`scripts/summarize_rollout_trials.py` for the run; the restore counts come from `trials.jsonl`).

| Run | Directory | Date (UTC) | Harness commit | Scenarios | Inference load |
| --- | --- | --- | --- | --- | --- |
| historical | [20261124T170837Z](20261124T170837Z/README.md) | 24 Nov | harness of that day | healthy, readiness, crash, image_pull | no |
| 1 | [20261217T052929Z](20261217T052929Z/README.md) | 17 Dec 05:29–05:51 | `dffda27` | healthy, readiness, crash, image_pull | no |
| 1b | [20261217T055603Z](20261217T055603Z/README.md) | 17 Dec 05:56–06:18 | `3021992` | healthy, readiness, crash, image_pull | no |
| 2 | [20261217T062340Z](20261217T062340Z/README.md) | 17 Dec 06:23–07:03 | `9c24136` | adds slow_start, oom, unschedulable | no |
| 3 | [20261217T070640Z](20261217T070640Z/README.md) | 17 Dec 07:06–07:33 | `9c24136` | healthy, readiness, crash, image_pull | yes |
| 3b | [20261217T074417Z](20261217T074417Z/README.md) | 17 Dec 07:44–08:10 | `609ae46` | healthy, readiness, crash, image_pull | yes |
| 3c | [20261217T082345Z](20261217T082345Z/README.md) | 17 Dec 08:23–08:50 | `741934e` | healthy, readiness, crash, image_pull | yes |
| 3d | [20261217T085716Z](20261217T085716Z/README.md) | 17 Dec 08:57–09:23 | `f5a30a7` | healthy, readiness, crash, image_pull | yes |

The historical run used one 12 s deadline and is documented, unchanged, in its own README (3 of 5 healthy
candidates rejected). It is not comparable with the 17 December runs and is not part of the tables below.

## What the 17 December runs share

- Google Cloud VM `nexora-vm`: c3-standard-8 (8 vCPU, 32 GiB), single-node K3s. Trial Deployments in
  `nexora-ablation`: one replica, `maxUnavailable: 0`, `maxSurge: 1`, `progressDeadlineSeconds: 90`.
- Fixture image
  `asia-south1-docker.pkg.dev/gen-lang-client-0103573973/nexora/platform@sha256:43882cdcfb023716eeec77151efa5e08c98e82407d88c17c052e09698be01615`;
  the deployed platform was `main` at `51eb642`.
- Production phased deadlines: startup 90 s, readiness 15 s, stability window 15 s. Warm cached image
  (`IfNotPresent`), seed 42, 5 trials per scenario, availability probe every 0.5 s.
- The harness and backend code were copied into the runner Pod from branch `fix/trial-harness-fence` (PR #82) at
  the commit listed per run; the deployed image supplied only the Python dependencies. Each commit fixed what the
  previous run exposed (see [Sequence of fixes](#sequence-of-fixes)). PR #82 was not merged when this was written.
- Inference load (runs 3 to 3d): `qwen2.5-coder:7b` through Ollama, concurrency 2, up to 20 requests per trial.
  Requests sent / answered / failed: run 3 184 / 184 / 0, run 3b 182 / 182 / 0, run 3c 187 / 187 / 0,
  run 3d 188 / 188 / 0.
- Injected faults: `readiness` (`/health` answers HTTP 503), `crash` (process exits with `ModuleNotFoundError` at
  start), `image_pull` (image on a registry that does not resolve), and in run 2 `slow_start` (healthy application
  that sleeps before serving; harness default 60 s, not recorded in `run.json`), `oom` (allocates 512 MiB under a
  64 MiB limit) and `unschedulable` (a nodeSelector no node matches).

## Healthy/faulty confusion matrix

FRR: false rejection rate (healthy candidates rejected). FAR: false acceptance rate (faulty candidates accepted).
Intervals are Wilson 95% score intervals as `summary.json` reports them.

| Run | Run id | Trials | Healthy accepted | Healthy rejected | Faulty accepted | Faulty rejected | FRR (Wilson 95%) | FAR (Wilson 95%) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `20261217T052929Z` | 20 | 5 | 0 | 0 | 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) |
| 1b | `20261217T055603Z` | 20 | 5 | 0 | 0 | 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) |
| 2 | `20261217T062340Z` | 35 | 10 | 0 | 0 | 25 | 0/10 (0.0–0.2775) | 0/25 (0.0–0.1332) |
| 3 | `20261217T070640Z` | 20 | 5 | 0 | 0 | 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) |
| 3b | `20261217T074417Z` | 20 | 5 | 0 | 0 | 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) |
| 3c | `20261217T082345Z` | 20 | 5 | 0 | 0 | 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) |
| 3d | `20261217T085716Z` | 20 | 5 | 0 | 0 | 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) |
| Pooled 1b + 2 + 3d | — | 75 | 20 | 0 | 0 | 55 | 0/20 (0.0–0.1611) | 0/55 (0.0–0.0653) |

The pooled row adds runs 1b, 2 and 3d: three separate runs with their own trials and different scenario mixes,
so no trial is counted twice. All three ran after the classification fix (`3021992`); run 3d also had every
verifier fix through `f5a30a7`, runs 1b and 2 did not. It is computed with the same Wilson function the summary
uses: `python -c "from scripts.summarize_rollout_trials import rate; print(rate(0, 20), rate(0, 55))"`.
Every run, including 1, 3, 3b and 3c, made only correct accept/reject decisions, so the choice of runs to pool does
not change the counts, only n.

## Decisions, classes, restores and durations

| Run | Decisions correct | Classes correct | Restores recorded `recovered` | `rollback_failed` | In the recovery statistic | Recovery duration, s (mean ± SD; median; min–max) | Downtime, s (trials probed) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 20/20 | 17/20 | 12/15 | 3 | 12 | 72.4572 ± 45.8801; 108.6512; 20.3158–110.3705 | 0.0 (20/20) |
| 1b | 20/20 | 20/20 | 13/15 | 2 | 13 | 75.6069 ± 45.1292; 109.2692; 20.5739–111.5148 | 0.0 (20/20) |
| 2 | 35/35 | 35/35 | 25/25 | 0 | 25 | 74.5741 ± 44.6425; 110.1372; 20.9373–110.4587 | 0.0 (35/35) |
| 3 | 20/20 | 20/20 | 10/15 | 5 | 10 | 65.8349 ± 46.8824; 65.7103; 21.2332–111.0451 | 0.0 (20/20) |
| 3b | 20/20 | 20/20 | 12/15 | 3 | 12 | 72.932 ± 45.6457; 109.2819; 21.095–111.0111 | 0.0 (20/20) |
| 3c | 20/20 | 20/20 | 12/15 | 3 | 12 | 73.1995 ± 45.9634; 109.8247; 20.9832–110.8197 | 0.0 (20/20) |
| 3d | 20/20 | 20/20 | 15/15 | 0 | 11 | 69.7452 ± 46.5295; 108.8305; 21.0191–110.9999 | 0.0 (20/20) |

- Every `rollback_failed` was a readiness-fault restore. Every other rejected candidate was restored and verified.
- Run 3d: all 15 restores were accepted by the verifier, but 4 readiness restores have `recovery_seconds: null`
  because the harness's own post-restore check was stricter than the verifier (fixed afterwards in PR #82 commit
  `7a0a89b`). Its recovery statistic covers 11 of 15 restores for that reason.
- **Recovery duration is not downtime.** Recovery is patch until the restored previous template was Ready and
  passed `/health` (verified recoveries of rejected candidates); it includes detection. Downtime is the time the
  fixture Service did not answer `/health`, measured only because every trial polled it. With one replica and
  `maxUnavailable: 0` the old replica kept serving: 0 failed samples in every run, so 0 s measured downtime in
  every trial of every run.
- The bimodal recovery durations follow detection: crash and OOM candidates are rejected about 2 s after the
  patch, readiness, image-pull and unschedulable candidates at the 90 s startup deadline (per-scenario detection
  ranges are in each run's README).

### Healthy time-to-ready

| Run | n | Mean ± SD, s | Median, s | Min–max, s |
| --- | --- | --- | --- | --- |
| 1 | 5 | 5.3824 ± 1.1474 | 6.1776 | 4.0974–6.2663 |
| 1b | 5 | 5.0652 ± 1.1074 | 4.278 | 4.2148–6.2781 |
| 2 | 10 | 34.7756 ± 31.2651 | 35.2756 | 4.2874–64.6074 |
| 3 | 5 | 4.7974 ± 0.9831 | 4.3481 | 4.3103–6.5531 |
| 3b | 5 | 5.5839 ± 1.1389 | 6.3824 | 4.2618–6.4691 |
| 3c | 5 | 6.3908 ± 0.0811 | 6.3559 | 6.2931–6.4838 |
| 3d | 5 | 4.3277 ± 0.0737 | 4.3066 | 4.2427–4.4084 |

Run 2 pools 5 healthy candidates (4.2874–6.3778 s) and 5 slow starts (64.1735–64.6074 s), all accepted.

### Per-class accuracy, run 2 (no load, seven scenarios)

| Scenario | n | Decisions correct | Class correct (Wilson 95%) | Predicted classes |
| --- | --- | --- | --- | --- |
| healthy | 5 | 5/5 | 5/5 (0.5655–1.0) | `healthy` 5 |
| slow_start | 5 | 5/5 | 5/5 (0.5655–1.0) | `healthy` 5 |
| readiness | 5 | 5/5 | 5/5 (0.5655–1.0) | `readiness_probe_failure` 5 |
| crash | 5 | 5/5 | 5/5 (0.5655–1.0) | `application_crash` 5 |
| image_pull | 5 | 5/5 | 5/5 (0.5655–1.0) | `image_pull_failure` 5 |
| oom | 5 | 5/5 | 5/5 (0.5655–1.0) | `resource_exhaustion` 5 |
| unschedulable | 5 | 5/5 | 5/5 (0.5655–1.0) | `scheduling_failure` 5 |

### Per-class accuracy, run 3d (inference load)

| Scenario | n | Decisions correct | Class correct (Wilson 95%) | Predicted classes |
| --- | --- | --- | --- | --- |
| healthy | 5 | 5/5 | 5/5 (0.5655–1.0) | `healthy` 5 |
| readiness | 5 | 5/5 | 5/5 (0.5655–1.0) | `readiness_probe_failure` 5 |
| crash | 5 | 5/5 | 5/5 (0.5655–1.0) | `application_crash` 5 |
| image_pull | 5 | 5/5 | 5/5 (0.5655–1.0) | `image_pull_failure` 5 |

## Sequence of fixes

| Run | What it exposed | Fix (branch `fix/trial-harness-fence`, PR #82) |
| --- | --- | --- |
| 1 | 3 readiness faults labelled `startup_timeout` (the kubelet's startup-probe kill and the 90 s startup deadline coincide); 3 readiness restores `rollback_failed` with no reason recorded | `3021992`: HTTP-error answers to the startupProbe mean a readiness failure; the restore reason is recorded |
| 1b | 2 readiness restores `rollback_failed` (`stabilization_timeout`) | `9c24136`: a terminating pod of the rejected release does not break the restored release's stability window |
| 2 | nothing: 35/35, all restores verified | — |
| 3 | under inference load, 5 readiness restores `rollback_failed` (`stabilization_timeout`) | `609ae46`: stability window judged by the release's own pods; evidence of a failed restore kept |
| 3b | 3 readiness restores `rollback_failed`; the reason showed the restored release healthy with one terminating pod of the rejected release | `741934e`: the window fails only on a restart, a replacement, a pod that is not Ready or too few ready pods |
| 3c | 3 still `rollback_failed`: the readiness deadline expired (a terminating pod outlasted 15 s under load), labelled with the classifier's fallback class | `f5a30a7`: readiness judged by the release's own pods |
| 3d | no `rollback_failed`; the harness's own post-restore check was stricter than the verifier (4 restores left out of the recovery statistic) | `7a0a89b`: the harness checks restores with the verifier's rule (no run recorded with it) |

## Not measured

- Uncached images, multi-node clusters and other resource profiles.
- Production MTTR, human operators or conventional CI/CD baselines.
- The platform's own deploy and automatic rollback (`deploy_on_vm.sh`): these trials exercise the application
  release verifier and restore on a fixture Deployment. No live automatic rollback of the platform has happened.
- Any run with PR #82 commit `7a0a89b`, or with PR #82 merged and deployed.
