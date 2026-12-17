# Generation benchmark run 20261217T095319Z

One attempt for each of the 22 specs in `benchmarks/generation/specs/`, against NEXORA deployed on the Google Cloud VM
(main `51eb642`, platform image `sha256:43882cdc…`; single-node K3s on a c3-standard-8). NEXORA's configured model
`qwen2.5-coder:7b` on CPU through Ollama. `attempts.jsonl` and `run.json` are exactly as the runner wrote them;
`summary-20261217T133122Z.json` is the output of `scripts/summarize_generation_benchmark.py`.

- Runner: `scripts/run_generation_benchmark.py` from PR #83 (`4fe29d1`), copied with the specs into a pod in the
  `nexora` namespace. It called NEXORA's HTTP API with an operator token read from the cluster secret by reference
  (never printed, not stored here). `repository_commit` in `run.json` is null because the pod had no git checkout.
- Acceptance tests: written by hand from each spec before generation, independent of the generating model; their
  SHA-256 per spec is in `run.json`. Runtime and browser stages ran inside NEXORA's restricted validation Job
  (no network, non-root, read-only root filesystem).
- Every attempt is in the denominator: failures, rejections and timeouts included. A web spec counts as a success
  only if its browser stage (Playwright, checking that the UI calls the intended API) passed.

## Results

| Group | Success | 95% Wilson interval |
|---|---|---|
| All 22 specs | 2/22 (9.1%) | 2.5–27.8% |
| Full-stack web (12) | 1/12 (8.3%) | 1.5–35.4% |
| API-only (10) | 1/10 (10.0%) | 1.8–40.4% |

Where each attempt stopped:

| Outcome | Count |
|---|---|
| Passed every stage | 2 (`api-polls`, `web-feedback-ratings`) |
| Failed the independent acceptance tests at runtime | 16 |
| Blocked by NEXORA's static findings | 2 |
| Generation timed out | 2 |
| Rejected at approval | 0 |
| Platform error | 0 |

- First-attempt success 1/22; success after repair 1/22. Repair rounds per attempt: 0 for 13, 1 for 4, 2 for 3
  (2 attempts timed out before reporting).
- Generation time on the server (20 attempts that finished generating): median 292.5 s, minimum 112.6 s,
  maximum 1039.3 s.
- Model calls and token counts: not exposed by NEXORA's API, recorded as null.
- Browser stage: passed 1, not run 11 (an earlier stage failed), skipped 10 (API-only profiles).

## What this measures

A 7B code model on CPU usually produces an application that builds, passes NEXORA's static gates and starts, but does
not meet its specification when exercised by tests written independently of the model. NEXORA's gates and runtime
validation stopped every one of those before release (no release was attempted in this run). One run, one attempt per
spec: the intervals are wide.
