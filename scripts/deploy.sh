#!/usr/bin/env bash
set -euo pipefail
: "${IMAGE:?Set IMAGE=ghcr.io/owner/repo:40-character-commit-sha}"
python3 scripts/release.py nexora-app "$IMAGE" --namespace nexora
