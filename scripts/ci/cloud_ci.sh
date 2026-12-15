#!/usr/bin/env bash
# The verify checks of .github/workflows/ci.yml, run inside Cloud Build when GitHub could not run CI for this
# commit (scripts/ci/github_gate.py wrote /workspace/cloud-ci-required). Same pinned dependencies, same
# thresholds (security-policy.env), same commands; any failure stops the build before images are built.
# Image scans run in the scan-built-images step as always; the secrets scan runs there too in this mode.
# This step has no Docker daemon, so the scanners ci.yml runs as digest-pinned containers (Kyverno CLI,
# Trivy) and kubeconform run as the same versions' release binaries, pinned by sha256 in scripts/ci/tools.py
# (fail closed on a mismatch). tests/test_ci_audit.py compares these gates with ci.yml's so they cannot drift.
set -euo pipefail
set -a; . ./security-policy.env; set +a
# The slim Python image has no git; repository-workspace tests use it, as on the GitHub runner.
command -v git >/dev/null || { apt-get update -qq && apt-get install -y -qq --no-install-recommends git >/dev/null; }
mkdir -p .ci-evidence
python3 -m pip install --quiet --require-hashes -r requirements-ci.lock
APP_ROOT=$(python3 scripts/app_root.py)
python3 scripts/ci/run.py --name security-exceptions --timeout 60 -- python3 scripts/ci/exceptions_check.py
python3 scripts/ci/run.py --name ast --timeout 60 -- python3 scripts/ast_check.py
python3 scripts/ci/run.py --name ruff --timeout 60 -- ruff check .
python3 scripts/ci/run.py --name pytest --timeout 600 -- python3 -m pytest -m 'not integration' -q -p no:cacheprovider
python3 scripts/ci/run.py --name bandit-platform --timeout 120 -- bandit -q -r backend rag scripts --severity-level "$BANDIT_SEVERITY"
python3 scripts/ci/run.py --name bandit-app --timeout 60 -- bandit -q -r "$APP_ROOT/app" --severity-level "$BANDIT_SEVERITY"
if [ -f kubernetes/security/kyverno-policies.yaml ]; then
  # Fetched and verified first, so a slow download is not reported as a scanner timeout; writes KYVERNO=, TRIVY=, KUBECONFORM=.
  python3 scripts/ci/run.py --name ci-tools --timeout 600 -- python3 scripts/ci/tools.py --env-file .ci-bin/tools.env kyverno trivy kubeconform
  . .ci-bin/tools.env
  NEXORA_KYVERNO_BIN="$KYVERNO" python3 scripts/ci/run.py --name kyverno-policies --timeout 300 -- python3 scripts/ci/policy_check.py
  python3 scripts/ci/run.py --name trivy-config --timeout 300 -- "$TRIVY" config --skip-version-check --cache-dir .ci-bin/trivy-cache --severity "$TRIVY_SEVERITY" --exit-code 1 --ignorefile .trivyignore.yaml --skip-dirs data --skip-dirs .venv --skip-dirs tests --skip-dirs kubernetes/security/tests --skip-dirs generated_projects --skip-dirs .ci-bin .
  python3 scripts/ci/run.py --name kubeconform --timeout 300 -- bash scripts/ci/kubeconform.sh "$KUBECONFORM"
fi
echo '{"step":"cloud-ci","result":"passed"}'
# Security and human-approval gates remain fail-closed.
