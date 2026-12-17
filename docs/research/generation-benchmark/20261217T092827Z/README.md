# Aborted generation benchmark run 20261217T092827Z

Kept as recorded. The runner (`scripts/run_generation_benchmark.py` from main `51eb642`) predated the job states of
PR #77: NEXORA saved the first job's source in about 3 minutes and ended it `awaiting_approval`, but the runner waited
for `completed`, recorded a generation timeout at its spec limit and cancelled the job. The run was stopped after that
single attempt; PR #83 fixed the runner, and run `20261217T095319Z` is the complete run. This attempt is not a
measurement of generation.
