#!/usr/bin/env bash
# Reviewed generated code executes only in restricted Kubernetes Jobs.
set -euo pipefail
project="${1:?Pass the reviewed generated project directory}"
"$(dirname "$0")/../.venv/bin/python" -m scripts.validate_directory "$project"
