#!/usr/bin/env bash
set -euo pipefail
: "${ADMIN_TOKEN:?Set ADMIN_TOKEN}"
: "${NEXORA_API:=http://127.0.0.1:8000}"
curl --fail-with-body --max-time 240 -X POST "$NEXORA_API/api/deployments/nexora-app/rollback" -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' --data '{"reason":"Explicit operator rollback request"}'
