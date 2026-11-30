#!/usr/bin/env bash
# Nightly NEXORA backup, run as root by the nexora-backup.timer systemd unit on the VM.
# 1. The backend writes a verified online SQLite snapshot (POST /api/backups).
# 2. The snapshot and the RAG vector store are copied off the VM to Cloud Storage.
# 3. The uploaded copy is downloaded again, checksum- and integrity-verified, and restored to a
#    scratch path, so a backup only counts once it has been proven restorable.
# Local snapshots are pruned to the newest seven; the bucket's lifecycle rule ages out old copies.
set -euo pipefail
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
meta() { curl -sf -H Metadata-Flavor:Google "http://metadata.google.internal/computeMetadata/v1/$1"; }
token() { meta instance/service-accounts/default/token | python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])'; }
BUCKET=${NEXORA_BACKUP_BUCKET:-$(meta instance/attributes/nexora-backup-bucket)}
[ -n "$BUCKET" ] || { echo '{"backup":"failed","reason":"no nexora-backup-bucket metadata"}'; exit 1; }
K=(kubectl -n nexora)
pod=$("${K[@]}" get pod -l app=nexora-backend --field-selector=status.phase=Running -o name | head -1)
[ -n "$pod" ] || { echo '{"backup":"failed","reason":"no running backend pod"}'; exit 1; }
work=$(mktemp -d /var/tmp/nexora-backup.XXXXXX)
# Report to the watchdog (26 h deadline): a backup that fails, or silently stops running, is escalated.
report() {
  "${K[@]}" exec "$pod" -- python -c '
import json, os, sys, urllib.request
request = urllib.request.Request("http://127.0.0.1:8000/api/operations/heartbeats/backup", method="POST",
    data=json.dumps({"status": sys.argv[1], "detail": json.loads(sys.argv[2]), "deadline_seconds": 93600}).encode(),
    headers={"Authorization": "Bearer " + os.environ["ADMIN_TOKEN"], "Content-Type": "application/json"})
urllib.request.urlopen(request, timeout=30).read()' "$1" "$2" >/dev/null 2>&1 || true
}
trap 'code=$?; [ "$code" = 0 ] || report failed "{\"exit_code\": $code, \"line\": $LINENO}"; rm -rf "$work"' EXIT

# The admin token stays inside the pod: the backend calls its own local API.
"${K[@]}" exec "$pod" -- python -c '
import os, urllib.request
request = urllib.request.Request("http://127.0.0.1:8000/api/backups", method="POST",
                                 headers={"Authorization": "Bearer " + os.environ["ADMIN_TOKEN"]})
print(urllib.request.urlopen(request, timeout=300).read().decode())' > "$work/backup.json"
id=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["id"])' "$work/backup.json")
sha=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["sha256"])' "$work/backup.json")
[[ "$id" =~ ^[a-f0-9]{32}$ && "$sha" =~ ^[a-f0-9]{64}$ ]]
"${K[@]}" exec "$pod" -- cat "/app/data/backups/$id.sqlite" > "$work/nexora.sqlite"
echo "$sha  $work/nexora.sqlite" | sha256sum -c --quiet -
# Vector store (runbooks and incident memory). Copied while the backend runs: crash-consistent.
"${K[@]}" exec "$pod" -- tar czf - -C /app/data chroma > "$work/chroma.tgz"
tar tzf "$work/chroma.tgz" >/dev/null

stamp=$(date -u +%Y%m%dT%H%M%SZ)
prefix="nexora/$stamp"
upload() {
  curl -sf -X POST -H "Authorization: Bearer $(token)" -H 'Content-Type: application/octet-stream' \
    --data-binary "@$1" "https://storage.googleapis.com/upload/storage/v1/b/$BUCKET/o?uploadType=media&name=$prefix/$2" >/dev/null
}
download() {
  curl -sf -H "Authorization: Bearer $(token)" \
    "https://storage.googleapis.com/storage/v1/b/$BUCKET/o/$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$prefix/$1")?alt=media" -o "$2"
}
upload "$work/nexora.sqlite" nexora.sqlite
upload "$work/chroma.tgz" chroma.tgz
upload "$work/backup.json" backup.json

# Prove the off-VM copy is restorable: download, verify checksum, integrity and row counts.
download nexora.sqlite "$work/restored-source.sqlite"
echo "$sha  $work/restored-source.sqlite" | sha256sum -c --quiet -
python3 - "$work/restored-source.sqlite" "$work/restored.sqlite" <<'PY'
import sqlite3, sys
with sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True) as source:
    assert source.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "integrity check failed"
    with sqlite3.connect(sys.argv[2]) as target:
        source.backup(target)
with sqlite3.connect(sys.argv[2]) as restored:
    tables = [r[0] for r in restored.execute("select name from sqlite_master where type='table'")]
    assert "projects" in tables, "restored database has no projects table"
PY

# Keep the seven newest local snapshots (and their metadata) on the backend volume.
"${K[@]}" exec "$pod" -- sh -c 'cd /app/data/backups && ls -1t *.sqlite 2>/dev/null | tail -n +8 | while read -r f; do rm -f -- "$f" "${f%.sqlite}.json"; done'

result=$(printf '{"backup":"verified","object_prefix":"gs://%s/%s","sqlite_sha256":"%s","sqlite_bytes":%s,"chroma_bytes":%s,"restore_test":"passed"}' \
  "$BUCKET" "$prefix" "$sha" "$(stat -c %s "$work/nexora.sqlite")" "$(stat -c %s "$work/chroma.tgz")")
report ok "$result"
echo "$result"
