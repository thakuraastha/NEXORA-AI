#!/usr/bin/env bash
# The verify checks of .github/workflows/ci.yml, run inside Cloud Build when GitHub could not run CI for this
# commit (scripts/ci/github_gate.py wrote /workspace/cloud-ci-required). Same pinned dependencies, same
# thresholds (security-policy.env), same commands; any failure stops the build before images are built.
# Image scans run in the scan-built-images step as always; the secrets scan runs there too in this mode.
set -euo pipefail
set -a; . ./security-policy.env; set +a
# The slim Python image has no git; repository-workspace tests use it, as on the GitHub runner.
command -v git >/dev/null || { apt-get update -qq && apt-get install -y -qq --no-install-recommends git >/dev/null; }
mkdir -p .ci-evidence
python3 -m pip install --quiet --require-hashes -r requirements-ci.lock
python3 scripts/ci/run.py --name security-exceptions --timeout 60 -- python3 scripts/ci/exceptions_check.py
python3 scripts/ci/run.py --name ast --timeout 60 -- python3 scripts/ast_check.py
python3 scripts/ci/run.py --name ruff --timeout 60 -- ruff check .
python3 scripts/ci/run.py --name pytest --timeout 600 -- python3 -m pytest -m 'not integration' -q -p no:cacheprovider
python3 scripts/ci/run.py --name bandit-platform --timeout 120 -- bandit -q -r backend rag scripts --severity-level "$BANDIT_SEVERITY"
echo '{"step":"cloud-ci","result":"passed"}'
