#!/usr/bin/env bash
# Readiness polling is bounded; assertions and application/security failures are never retried.
set -euo pipefail
: "${IMAGE:?}" "${APP_ROOT:?}"
mkdir -p .ci-evidence
id=""
cleanup() {
  code=$?
  if [ -n "$id" ]; then
    docker logs "$id" || true
    docker inspect --format '{{json .State}}' "$id" || true
    docker rm -f "$id" >/dev/null || true
  fi
  exit "$code"
}
trap cleanup EXIT
for arch in amd64 arm64; do
  actual=$(docker image inspect "$IMAGE-$arch" --format '{{.Architecture}}')
  test "$actual" = "$arch"
  docker image inspect "$IMAGE-$arch" --format '{{json .Id}}' > ".ci-evidence/image-$arch.json"
  id=$(docker run --platform "linux/$arch" -d --memory=256m --cpus=1 --pids-limit=64 \
    --network=none --read-only --tmpfs /tmp:rw,noexec,nosuid,size=32m \
    --cap-drop ALL --security-opt no-new-privileges "$IMAGE-$arch")
  deadline=$((SECONDS + 90))
  healthy=false
  while [ "$SECONDS" -lt "$deadline" ]; do
    test "$(docker inspect --format '{{.State.Running}}' "$id")" = true
    if timeout 10 docker exec "$id" python -c 'import urllib.request; assert urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=3).status == 200' >/dev/null 2>&1; then
      healthy=true
      break
    fi
    sleep 1
  done
  test "$healthy" = true
  checks='[]'
  if [ -f "$APP_ROOT/NEXORA_SCOPE.json" ]; then
    checks=$(python -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1]))["approved_scope"].get("acceptance_checks", [])))' "$APP_ROOT/NEXORA_SCOPE.json")
  fi
  docker exec -i -e "NEXORA_APPROVED_CHECKS=$checks" "$id" python - < scripts/container_smoke.py
  docker rm -f "$id" >/dev/null
  id=""
done
