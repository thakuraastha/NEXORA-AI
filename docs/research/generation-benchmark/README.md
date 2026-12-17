# Generation benchmark results

Runs:

| Run | What it is |
|---|---|
| [`20261217T095319Z`](20261217T095319Z/README.md) | Complete run: 22 specs, one attempt each, 2/22 passed every stage |
| [`20261217T092827Z`](20261217T092827Z/README.md) | Aborted after one attempt: the runner predated the job states of PR #77 (fixed in PR #83) |

Each run of `scripts/run_generation_benchmark.py` creates its own subdirectory named by its UTC start time
(for example `20270104T091500Z/`) containing:

- `run.json`: the run's settings (NEXORA API address, requested model, repeats, spec ids, repository commit and
  the acceptance-test digest of every spec). No token is stored.
- `attempts.jsonl`: one JSON line per attempt, appended as each attempt finishes, including failures, rejections,
  timeouts and platform errors. Never edited or rewritten.
- `summary-<UTC timestamp>.json`: written by `scripts/summarize_generation_benchmark.py`; a new file each time.

Runs are committed as they are: append-only, never overwritten, never pruned to look better. How specs and tests are
written, how to run the benchmark on the VM and what counts as success: `benchmarks/generation/README.md`.
