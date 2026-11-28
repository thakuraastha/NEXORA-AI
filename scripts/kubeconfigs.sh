#!/usr/bin/env bash
# Bootstrap only: mint scoped reader/deployer kubeconfigs from an explicit administrator kubeconfig.
set -euo pipefail
umask 077
# Never fall back to whatever context is current in the user's shell.
export KUBECONFIG="${NEXORA_ADMIN_KUBECONFIG:?Set NEXORA_ADMIN_KUBECONFIG to the NEXORA cluster administrator kubeconfig}"
mkdir -p data/kubeconfigs
context_file="$(mktemp)"
trap 'rm -f "$context_file"' EXIT
kubectl config view --raw --minify --flatten > "$context_file"
for role in reader deployer; do
  token="$(kubectl -n nexora create token "nexora-$role" --duration=24h)"
  target="$(pwd)/data/kubeconfigs/$role.json"
  NEXORA_BOOTSTRAP_CONFIG="$context_file" NEXORA_OUTPUT="$target" NEXORA_ROLE="$role" NEXORA_TOKEN="$token" .venv/bin/python - <<'CONFIGPY'
import os,json,yaml
from pathlib import Path
value=yaml.safe_load(Path(os.environ['NEXORA_BOOTSTRAP_CONFIG']).read_text())
value['users']=[{'name':'nexora-'+os.environ['NEXORA_ROLE'],'user':{'token':os.environ['NEXORA_TOKEN']}}]
value['contexts'][0]['context']['user']='nexora-'+os.environ['NEXORA_ROLE']
value['contexts'][0]['context']['namespace']='nexora'
p=Path(os.environ['NEXORA_OUTPUT']); fd=os.open(p, os.O_WRONLY|os.O_CREAT|os.O_TRUNC, 0o600); os.fchmod(fd, 0o600); os.write(fd, json.dumps(value).encode()); os.close(fd)
print(str(p))
CONFIGPY
done
