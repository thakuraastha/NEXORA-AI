# Observed results and reporting limits

Evidence date: 24 November 2026 (UTC). These are bounded engineering experiments,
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
