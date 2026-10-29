#!/usr/bin/env bash
# Run only with Minikube administrator context during bootstrap.
set -euo pipefail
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
p=Path(os.environ['NEXORA_OUTPUT']); p.write_text(json.dumps(value)); p.chmod(0o600)
print(str(p))
CONFIGPY
done
