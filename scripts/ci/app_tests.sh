#!/usr/bin/env bash
# Generated-application tests, run in a locked-down container instead of directly on the CI runner.
# The tests are code NEXORA generated, so they get no network, no runner credentials or environment,
# no capabilities, a read-only root filesystem and bounded memory and processes. Two phases:
#   1. dependencies: the reviewed, hash-pinned requirements-ci.lock (the same set the runner used before)
#      is installed into a temporary directory. Only the lock file is mounted; no generated file is present.
#   2. tests: the app is mounted read-only and copied into an in-memory /tmp, so tests that write next to
#      their sources still work; the dependencies are mounted read-only; only the JUnit report leaves.
# Usage: bash scripts/ci/app_tests.sh APP_ROOT   (writes .ci-evidence/app-pytest.xml)
set -euo pipefail
app=${1:?usage: app_tests.sh APP_ROOT}
test -d "$app/tests" || { echo "No tests directory in $app" >&2; exit 1; }
IMAGE=python:3.13.18-slim@sha256:76baad6037690d6e8c4397fbcaef17bca6f19eecef822b708fe8fa3417d30bb5
user="$(id -u):$(id -g)"
mkdir -p .ci-evidence
deps=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/nexora-app-deps.XXXXXX")
trap 'rm -rf "$deps"' EXIT
docker run --rm --user "$user" -e HOME=/tmp -e PIP_DISABLE_PIP_VERSION_CHECK=1 \
  -v "$PWD/requirements-ci.lock:/lock/requirements-ci.lock:ro" -v "$deps:/deps" "$IMAGE" \
  python -m pip install --quiet --no-cache-dir --require-hashes --target /deps -r /lock/requirements-ci.lock
docker run --rm --network=none --read-only --user "$user" --cap-drop ALL --security-opt no-new-privileges \
  --pids-limit 256 --memory 1g --tmpfs /tmp:rw,nosuid,nodev,size=256m \
  -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/deps:/tmp/app \
  -v "$PWD/$app:/src:ro" -v "$deps:/deps:ro" -v "$PWD/.ci-evidence:/evidence" "$IMAGE" \
  sh -ceu 'cp -R /src /tmp/app && cd /tmp/app && exec python -m pytest -q -p no:cacheprovider tests --junitxml=/evidence/app-pytest.xml'
