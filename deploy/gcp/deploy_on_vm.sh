#!/usr/bin/env bash
# Deploy every NEXORA service onto the VM's K3s cluster. Run as root by Cloud Build over
# an IAP SSH tunnel: deploy_on_vm.sh PLATFORM_IMAGE@sha256:... VALIDATION_IMAGE@sha256:...
# Images are pulled with the VM service account's short-lived token; nothing is stored.
set -euo pipefail
PLATFORM_IMAGE=$1
VALIDATION_IMAGE=$2
SRC=$(cd "$(dirname "$0")/../.." && pwd)
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
PROJECT=$(curl -sf -H Metadata-Flavor:Google http://metadata.google.internal/computeMetadata/v1/project/project-id)
DOMAIN=$(curl -sf -H Metadata-Flavor:Google http://metadata.google.internal/computeMetadata/v1/instance/attributes/nexora-domain || true)
GRAFANA=${DOMAIN:+https://grafana.$DOMAIN}
token() {
  curl -sf -H Metadata-Flavor:Google \
    http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])'
}

echo "== waiting for K3s"
for _ in $(seq 1 100); do kubectl get nodes >/dev/null 2>&1 && break; sleep 3; done
kubectl wait --for=condition=Ready node --all --timeout=300s

echo "== AppArmor profile nexora-workload"
install -m 0644 "$SRC/kubernetes/platform/apparmor/nexora-workload" /etc/apparmor.d/nexora-workload
apparmor_parser -r /etc/apparmor.d/nexora-workload

echo "== pulling tested images"
for image in "$PLATFORM_IMAGE" "$VALIDATION_IMAGE"; do
  k3s crictl pull --creds "oauth2accesstoken:$(token)" "$image" >/dev/null
done

echo "== monitoring (kube-prometheus-stack $(cat "$SRC/monitoring/CHART_VERSION"))"
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true
helm repo update prometheus-community >/dev/null
helm upgrade --install nexora-monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace --version "$(cat "$SRC/monitoring/CHART_VERSION")" \
  -f "$SRC/monitoring/prometheus/values.yaml" -f "$SRC/monitoring/prometheus/k3s-values.yaml" \
  --wait --timeout 15m >/dev/null

echo "== platform manifests"
kubectl apply -f "$SRC/kubernetes/namespace.yaml" -f "$SRC/kubernetes/rbac.yaml" \
  -f "$SRC/kubernetes/platform/model-power.yaml" -f "$SRC/kubernetes/platform/validation.yaml" \
  -f "$SRC/kubernetes/platform/generated-network.yaml"
# The credential-store Secret is created once; re-applying it would erase stored connections.
kubectl -n nexora get secret nexora-github-connections >/dev/null 2>&1 ||
  kubectl -n nexora create secret generic nexora-github-connections
sed '1,/^---$/d' "$SRC/kubernetes/platform/github-connections.yaml" | kubectl apply -f -
kubectl apply -f "$SRC/kubernetes/monitoring/dashboard.yaml" -f "$SRC/kubernetes/monitoring/alerts.yaml"

if ! kubectl -n nexora get secret nexora-settings >/dev/null 2>&1; then
  # The workspace token lives in Secret Manager; it is never printed or written to disk.
  admin=$(curl -sf -H "Authorization: Bearer $(token)" \
    "https://secretmanager.googleapis.com/v1/projects/$PROJECT/secrets/nexora-admin-token/versions/latest:access" |
    python3 -c 'import base64, json, sys; print(base64.b64decode(json.load(sys.stdin)["payload"]["data"]).decode())')
  kubectl -n nexora create secret generic nexora-settings \
    --from-literal=ADMIN_TOKEN="$admin" --from-literal=ACCESS_USERS_JSON='{}' --from-literal=GITHUB_TOKEN=
fi
kubectl -n nexora create configmap nexora-settings --dry-run=client -o yaml \
  --from-literal=DATABASE_URL=sqlite:////app/data/nexora.db \
  --from-literal=GITHUB_AUTH_MODE=token \
  --from-literal=GITHUB_REPOSITORY=thakuraastha/NEXORA-AI \
  --from-literal=OLLAMA_URL=http://ollama:11434 \
  --from-literal=OLLAMA_MODEL=qwen2.5-coder:7b \
  --from-literal=OLLAMA_NUM_CTX=8192 \
  --from-literal=OLLAMA_NUM_PREDICT=4096 \
  --from-literal=OLLAMA_KEEP_ALIVE=30m \
  --from-literal=VALIDATION_APPARMOR_PROFILE=nexora-workload \
  --from-literal=GENERATION_MODE=llm \
  --from-literal=KUBE_NAMESPACE=nexora \
  --from-literal=PROMETHEUS_URL=http://nexora-monitoring-kube-pro-prometheus.monitoring.svc:9090 \
  --from-literal=GRAFANA_URL="${GRAFANA:-http://127.0.0.1:13000}/d/nexora/nexora-ai" \
  --from-literal=CHROMA_PATH=/app/data/chroma \
  --from-literal=HF_HOME=/app/data/huggingface \
  --from-literal=VALIDATION_NAMESPACE=nexora-validation \
  --from-literal=VALIDATION_IMAGE="$VALIDATION_IMAGE" | kubectl apply -f -

# In-cluster Ollama is the AI runtime here (no Mac): running, 7 of 8 vCPUs, 7B model memory.
sed -e 's/^  replicas: 0$/  replicas: 1/' \
    -e "s/cpu: '4'/cpu: '7'/" -e 's/memory: 6Gi/memory: 20Gi/' \
    -e "/OLLAMA_CONTEXT_LENGTH/{n;s/'4096'/'8192'/}" \
    -e "/OLLAMA_KEEP_ALIVE/{n;s/60s/30m/}" \
    -e 's/storage: 16Gi/storage: 30Gi/' \
    "$SRC/kubernetes/platform/ollama.yaml" | kubectl apply -f -
sed "s|PLATFORM_IMAGE|$PLATFORM_IMAGE|g" "$SRC/kubernetes/platform/platform.yaml" | kubectl apply -f -
kubectl apply -f "$SRC/deploy/gcp/access.yaml"

echo "== rollout"
kubectl -n nexora rollout status deployment/ollama --timeout=10m
kubectl -n nexora exec deployment/ollama -- ollama show qwen2.5-coder:7b >/dev/null 2>&1 ||
  kubectl -n nexora exec deployment/ollama -- ollama pull qwen2.5-coder:7b >/dev/null
kubectl -n nexora rollout status deployment/nexora-backend --timeout=15m
# Index the runbooks for failure diagnosis; idempotent, and keeps the index in step with the code.
kubectl -n nexora exec deployment/nexora-backend -- python -m rag.ingest
kubectl -n nexora rollout status deployment/nexora-frontend --timeout=10m
kubectl -n nexora get deployments -o wide
echo "Deployed $PLATFORM_IMAGE"
