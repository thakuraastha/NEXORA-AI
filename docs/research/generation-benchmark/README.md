# Generation benchmark results

No benchmark run has happened yet. This directory holds no results.

Each run of `scripts/run_generation_benchmark.py` creates its own subdirectory named by its UTC start time
(for example `20270104T091500Z/`) containing:

- `run.json`: the run's settings (NEXORA API address, requested model, repeats, spec ids, repository commit and
  the acceptance-test digest of every spec). No token is stored.
- `attempts.jsonl`: one JSON line per attempt, appended as each attempt finishes, including failures, rejections,
  timeouts and platform errors. Never edited or rewritten.
- `summary-<UTC timestamp>.json`: written by `scripts/summarize_generation_benchmark.py`; a new file each time.

Runs are committed as they are: append-only, never overwritten, never pruned to look better. How specs and tests are
written, how to run the benchmark on the VM and what counts as success: `benchmarks/generation/README.md`.
