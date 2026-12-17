# Observed results and reporting limits

Evidence dates: 24 November 2026 (UTC), and 17 December 2026 for the live rollout trials in
[Live rollout trials, 17 December 2026](#live-rollout-trials-17-december-2026). These are bounded engineering experiments,
not a representative evaluation of all application prompts or production incidents.
The percentages and error bars in the preliminary draft do not have matching raw
baseline runs and must not be presented as measured findings.

## Replacement for preliminary Table IV

| Configuration | Static pass rate | Image leakage | Rollout classification | Verified candidate recovery time | Composite diagnostic score |
| --- | --- | --- | --- | --- | --- |
| Unguarded generation | Not measured | Not measured | Not measured | Not measured | Not measured |
| Conventional CI/CD | Not measured | Not measured | Not measured | Not measured | Not measured |
| Manual operations | Not measured | Not measured | Not measured | Not measured | Not measured |
| NEXORA-AI | Representative rate not measured | Representative rate not measured | 17/20 (85%) | 22.02 ± 11.40 s, n=15 faults | Not measured |

Run `20261124T170837Z` used the actual controller against a separate Kubernetes
fixture Deployment: five healthy candidates and five each of readiness failure,
container crash and image pull failure, in a seeded shuffled order. The experimental
rollout deadline was 12 seconds; the production default was then one 120-second deadline
(now separate startup, readiness and stability-window deadlines of 90, 15 and 15 seconds). All 15 faulty
candidates were rejected and verified recovered. Only 2/5 healthy candidates were
accepted before the short deadline; trials 12, 14 and 19 were false failures. Retain
these failures when reporting accuracy. Their cause was not determined: the harness did
not capture Kubernetes events or record whether the deadline or the `/health` check
failed, and its log contains no inference activity, so it gives no evidence that
concurrent inference was present or contributed (an earlier version of this page said it
was). False rejection rate 3/5 (Wilson 95% interval 0.23–0.88); false acceptance rate
0/15 (0.00–0.20). What the run did and did not measure is listed in
[docs/research/rollout-trials/20261124T170837Z/README.md](research/rollout-trials/20261124T170837Z/README.md).

Recovery measures fault patch to restoration of the exact previous ready template
and independent HTTP health verification. It includes detection time. An old ready
replica can continue serving during this process, so it is **not service-outage MTTR**.
The ± term is the sample standard deviation across individual trials, not a confidence
interval or variation across independent runs. No outlier was removed.

| Injected fault | Verified recovery | Mean ± sample SD (seconds) |
| --- | --- | --- |
| Readiness | 5/5 | 26.86 ± 19.03 |
| Crash | 5/5 | 18.95 ± 4.30 |
| Image pull | 5/5 | 20.24 ± 5.39 |
| All faults | 15/15 | 22.02 ± 11.40 |

Recompute from the saved raw evidence (now kept in the repository) using:
`python -m scripts.summarize_rollout_trials docs/research/rollout-trials/20261124T170837Z/table-iv-observed.json`.
The job also preserved evidence on the workspace PVC at
`/app/data/experiments/table-iv-latest.json`. `scripts/measure_rollout_trials.py`
records the protocol and individual trials. Do not replace missing human baselines
with simulated operators, the historical single blocked publication with a general
image leakage rate, or runbook retrieval relevance with diagnostic correctness.

## Live rollout trials, 17 December 2026

The run above is kept as it was recorded. Seven later runs used the production phased verifier (startup 90 s,
readiness 15 s, stability window 15 s) on the Google Cloud VM (c3-standard-8, single-node K3s, namespace
`nexora-ablation`), with a warm cached image, seed 42, 5 trials per scenario and an availability probe on every
trial. The harness and backend code came from PR #82 (`fix/trial-harness-fence`, not merged when this was written)
at a different commit per run, each fixing what the previous run exposed. Raw files, per-run READMEs and the full
tables: [docs/research/rollout-trials/README.md](research/rollout-trials/README.md).

| Run | Scenarios | Inference load | Healthy accepted / rejected | Faulty accepted / rejected | FRR (Wilson 95%) | FAR (Wilson 95%) | Classes correct | `rollback_failed` restores |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | healthy, readiness, crash, image_pull | no | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 17/20 | 3 |
| 1b | same | no | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 20/20 | 2 |
| 2 | adds slow_start, oom, unschedulable | no | 10 / 0 | 0 / 25 | 0/10 (0.0–0.2775) | 0/25 (0.0–0.1332) | 35/35 | 0 |
| 3 | healthy, readiness, crash, image_pull | yes | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 20/20 | 5 |
| 3b | same | yes | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 20/20 | 3 |
| 3c | same | yes | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 20/20 | 3 |
| 3d | same | yes | 5 / 0 | 0 / 15 | 0/5 (0.0–0.4345) | 0/15 (0.0–0.2039) | 20/20 | 0 |
| Pooled 1b + 2 + 3d | — | — | 20 / 0 | 0 / 55 | 0/20 (0.0–0.1611) | 0/55 (0.0–0.0653) | 75/75 | 2 |

- **Decisions:** every one of the 155 trials was accepted or rejected correctly.
- **Classes:** run 1 labelled 3 readiness faults `startup_timeout` (the kubelet's startup-probe kill and the 90 s
  startup deadline coincide); from run 1b on, every class was correct, including OOM (`resource_exhaustion`) and
  unschedulable (`scheduling_failure`) in run 2.
- **Restores:** every `rollback_failed` was a readiness-fault restore. Run 1 recorded no reason. From run 1b on the
  reason was `stabilization_timeout`; in runs 3b and 3c it showed the restored release Ready with one pod of the
  rejected release still terminating. Each run's fix is listed in the index. Run 3d had none, but 4 of its restores
  are missing from the recovery statistic because the harness's own check was stricter than the verifier (fixed
  afterwards in PR #82 commit `7a0a89b`): it covers 11 of 15.
- **Healthy time-to-ready:** 4.0974 to 6.5531 s for plain healthy candidates across all runs; run 2's slow starts
  were accepted at 64.1735 to 64.6074 s.
- **Recovery duration** (patch to a restored, Ready, `/health`-verified previous template; includes detection) ranged
  from 20.3158 to 111.5148 s across runs; per-run means are 65.8349 to 75.6069 s. It follows detection: crash and
  OOM candidates were rejected 2.0575 to 2.4046 s after the patch, readiness, image-pull and unschedulable ones at
  the 90 s startup deadline (90.0024 to 92.1012 s).
- **Downtime:** 0 s in every trial of every run, measured by the availability probe (0 failed samples). The fixture
  has one replica with `maxUnavailable: 0`, so the old replica kept serving. Recovery duration is not downtime.
- Not measured: uncached images, other resource profiles, human or conventional baselines, production MTTR, and the
  platform's own automatic rollback.

## Table V: observed ablations

| Configuration | Malformed admitted / total | Conflicting mutations / overlapping requests | Relevant top-1 runbooks / queries | Verified recovery / faults |
| --- | --- | --- | --- | --- |
| Full NEXORA-AI | 0/12 | 0/12 | 14/14 | 3/3 |
| Without AST admission | 12/12 | N/A | N/A | N/A |
| Without Lease coordination | N/A | 12/12 | N/A | 0/3 |
| Without runbook retrieval | N/A | N/A | 0/14 | N/A |

Run `20261124T120458Z`: twelve predeclared compiler-invalid artifacts; six paired
mutation requests; fourteen predeclared queries over sixteen runbook sections; three
readiness faults with a competing recovery writer. The full Lease admitted one
request per pair and rejected its overlapping competitor; it did not serialize all
12 requests. Invalid artifacts were never executed or published. The top-1 relevance
check uses known expected section IDs and is separate from diagnosis quality.
These small, selected fixtures do not estimate general production reliability.

## Model observations

The three choices evaluated on 24 November were: Qwen2.5-Coder 0.5B, 1.5B and 3B. Recommendations
are about this machine's memory/speed tradeoff, not a claim of best global performance.
One two-function Python microtask bundle per model yielded 0/1 independent task passes
for each. The 1.5B result took 16.692 s and the 3B result 183.564 s. The 0.5B attempt
failed before runtime; its raw source was not retained, so its failure cannot be
classified more specifically. These observations do not establish arbitrary app
success rates or a guaranteed 2–5 second custom generation latency.

## Full-stack development checks

A fresh 1.5B calculator planning call completed server-side in 292.008 seconds, after a 220-second client deadline. Its HTML-root JSON expectation needed correction. A developer-scoped attempt was rejected for an attempted trusted-support-file change. These are failed attempts, not successful app-generation evidence. Developer-authored scope and a single bounded contract repair now provide recovery paths without weakening admission, exact-source approval or runtime checks. A later attempt must be reported with its own outcome.

On 25 November Qwen3.5 2B was installed as an additional evaluation choice; its availability does not extend the earlier three-model benchmark. Heavy inference was stopped at the user's request to keep the Mac light. Daily operation uses 2 CPUs/6 GiB with models on demand, so it is not the same environment as the 24 November experiments.
