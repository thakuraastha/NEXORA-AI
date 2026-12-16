# Rollout trial run 20261124T170837Z (historical)

The three files here are copied byte-for-byte from the workspace `data/` directory where the run left them
(SHA-256 below). They are the only evidence of this run; nothing was re-measured or edited.

| File | What it is | SHA-256 |
| --- | --- | --- |
| `table-iv-observed.json` | The harness report: 20 trial rows with per-trial pod evidence | `812427f4963d10281b259d99337d06506f17daa16c9fcf804e261e0ae08159a1` |
| `table-iv-rollout-observed.log` | Output of the Job pod `nexora-table-iv-observed-kwfjw` | `83892ff4b86238a34d7c5a4db01a8413a84f70a405efa0fac5f6b68ecc2f90bf` |
| `table-iv-summary.json` | `scripts/summarize_rollout_trials.py` output for the report | `65c06bf37e3a664262f7c42cd536eab96bd1da549b6727099dcf20173e67007b` |

`python -m scripts.summarize_rollout_trials docs/research/rollout-trials/20261124T170837Z/table-iv-observed.json`
reproduces `table-iv-summary.json` exactly and adds the confusion matrix and Wilson intervals
(`tests/test_summarize_rollout_trials.py` checks this).

## What the run did

- 24 November 2026, 17:08:37 to 17:15:22 UTC, as a Kubernetes Job in the `nexora-ablation` namespace, with the
  harness as it was then (`scripts/measure_rollout_trials.py` before the phased verifier).
- One fixture Deployment (`table-iv-fixture`, one replica, `maxSurge: 1`, `maxUnavailable: 0`,
  `progressDeadlineSeconds: 60`). 20 candidates in a seeded shuffle (seed 42): 5 healthy, 5 readiness faults
  (`/health` answers 503), 5 crashes (`ModuleNotFoundError` at start) and 5 image pulls from `registry.invalid`.
- **One 12 s deadline** for the whole rollout (startup, readiness and convergence together), polled every 2 s,
  followed by one `/health` check through the Service proxy. No startup/readiness phases, no stability window.
  The production default at the time was a single 120 s deadline.
- Every candidate except the image-pull faults used the image the fixture was already running, so it was
  present on the node (warm). The image cache state was not recorded per trial.
- Faulty candidates were restored to the previous template; healthy candidates were not.

## Results as recorded

- Faults: 15/15 rejected and 15/15 restored with verification. Every rejection came from the deadline
  (detection 12.10 to 14.45 s), not from evidence: the harness had no failure classes.
- Healthy: 2/5 accepted (trials 3 and 18). Trials 12, 14 and 19 were rejected: false rejection rate 3/5 = 0.60,
  Wilson 95% interval 0.23 to 0.88. False acceptance rate 0/15, Wilson 95% interval 0.00 to 0.20.
- Recovery (patch to verified restore, faults only): mean 22.02 s, sample SD 11.40 s, n = 15. This includes the
  12 s detection and is not service downtime: the old replica kept serving and availability was not polled.

## What it did not measure

- **No Kubernetes events** were captured. The per-trial evidence is the pod list at the decision: pod name,
  phase and a text rendering of each container's current state. No Ready conditions, no restart counts, no
  `started` flag, no last state.
- **Why the three healthy candidates were rejected was not determined.** The harness counted a `TimeoutError`
  (deadline) and a `RuntimeError` (a failed `/health` check) the same way and did not record which happened.
  What the pod evidence does show at the decision: in trial 12 the candidate container had been running since
  17:12:45 (about 6 s after the trial started) and the previous pod was still running; in trials 14 and 19 the
  candidate was running (from about 3 s after the start) and the previous pod was no longer listed. Kubernetes
  timestamps have one-second resolution.
- **Time-to-ready of the rejected healthy candidates was not measured**: they were neither observed further nor
  rolled back. Only upper bounds follow from the next trial's start, which waited for a healthy fixture:
  trial 12 was healthy within 25.0 s of its start and trial 14 within 13.6 s. Trial 19 was the last trial; the
  run ended 0.14 s after its rejection, so no bound exists.
- **No evidence of concurrent inference.** The log holds only Kubernetes operation lines, the trial result lines
  and two Job start-up lines; nothing from Ollama or any model request, and the harness had no inference load
  option. An earlier write-up attributed the false rejections to concurrent inference; this run cannot support or
  refute that.
- No availability probe (so no downtime), no resource profile beyond the cluster size in
  `docs/KUBERNETES_VERIFICATION.md`, no uncached image trials, no human or conventional baseline.
