#!/usr/bin/env bash
# Only use a dedicated disposable Docker host for user-reviewed generated code.
set -euo pipefail
project="${1:?Pass the reviewed generated project directory}"
docker run --rm --memory=512m --cpus=1 --pids-limit=96 --network=none --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --cap-drop ALL --security-opt no-new-privileges --user 65534:65534 -v "$(cd "$project" && pwd):/workspace:ro" -w /workspace nexora-test-runner:local pytest -q -p no:cacheprovider
