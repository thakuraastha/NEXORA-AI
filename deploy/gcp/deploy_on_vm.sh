#!/usr/bin/env bash
# Deploy every NEXORA service onto the VM's K3s cluster. Run as root by Cloud Build over
# an IAP SSH tunnel: deploy_on_vm.sh PLATFORM_IMAGE@sha256:... VALIDATION_IMAGE@sha256:...
# Images are pulled with the VM service account's short-lived token; nothing is stored.
set -euo pipefail
PLATFORM_IMAGE=$1
VALIDATION_IMAGE=$2
SRC=$(cd "$(dirname "$0")/../.." && pwd)
# Reject mutable tags before taking locks or touching the cluster.
for image in "$PLATFORM_IMAGE" "$VALIDATION_IMAGE"; do
  [[ "$image" =~ ^[a-z0-9.-]+/[A-Za-z0-9_./-]+@sha256:[a-f0-9]{64}$ ]] || { echo 'Digest-pinned images required' >&2; exit 2; }
done
COMMIT_SHA=${3:?Full tested commit SHA required}
[[ "$COMMIT_SHA" =~ ^[a-f0-9]{40}$ ]] || { echo 'Full commit SHA required' >&2; exit 2; }
STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)
umask 077
exec 9>"${NEXORA_DEPLOY_LOCK_FILE:-/var/lock/nexora-platform-deploy.lock}"
flock -w 600 9 || { echo 'Platform deployment lock timed out' >&2; exit 1; }
# Bound on-disk history: keep the five newest staged releases and a week of rollback state.
case "$SRC" in
  /opt/nexora/releases/*)
    ls -1dt /opt/nexora/releases/*/ | tail -n +6 | while read -r old; do
      [ "${old%/}" = "$SRC" ] || rm -rf -- "${old%/}"
    done ;;
esac
find /var/tmp -maxdepth 1 -name 'nexora-deploy.*' -mtime +7 -exec rm -rf -- {} + 2>/dev/null || true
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

# The platform and application controllers coordinate on the existing namespace Lease.
lease_holder=""
changed=false
# The recorded recovery is the worst one seen across the Deployments.
worse() {
  rank() { case $1 in verified) echo 0;; no_previous_template) echo 1;; superseded_by_newer_deployment) echo 2;;
    rollback_failed) echo 3;; fenced_out) echo 4;; *) echo 3;; esac; }
  if [ "$(rank "$2")" -gt "$(rank "$1")" ]; then echo "$2"; else echo "$1"; fi
}
state=$(mktemp -d /var/tmp/nexora-deploy.XXXXXX)
on_exit() {
  result=$?
  trap - EXIT
  set +e
  recovery=not_required
  if [ "$result" -ne 0 ]; then
    kubectl -n nexora get pods -o wide
    kubectl -n nexora get events --field-selector=type=Warning --sort-by=.lastTimestamp | tail -30
    if [ "$changed" = true ]; then
      # Restores the rollback target chosen before any change: the last verified release, or the previous one
      # when no verified marker exists (logged by platform_release.py plan).
      # Every rollback write is fenced: the Lease is renewed first, and the patch applies only while the
      # Deployment still carries this run's fence token and the generation its own apply produced
      # (platform_release.py restore). A newer deployment is never overwritten.
      recovery=verified
      for name in nexora-backend nexora-frontend; do
        if [ ! -s "$state/$name.json" ]; then recovery=$(worse "$recovery" no_previous_template); continue; fi
        if ! python3 "$SRC/scripts/ci/platform_lease.py" renew "$lease_holder"; then
          recovery=$(worse "$recovery" fenced_out); break
        fi
        python3 "$SRC/scripts/ci/platform_release.py" restore "$name" "$state" "$lease_holder"
        case $? in
          0) ;;
          3) recovery=$(worse "$recovery" superseded_by_newer_deployment); continue ;;
          4) recovery=$(worse "$recovery" fenced_out); continue ;;
          *) recovery=$(worse "$recovery" rollback_failed); continue ;;
        esac
        # Startup, readiness and a stability window (the release verifier), then digest, HTTP and self-test.
        python3 "$SRC/scripts/ci/verify_recovery.py" "$name" || recovery=$(worse "$recovery" rollback_failed)
        image=$(cat "$state/$name.image")
        container=api; [ "$name" != nexora-frontend ] || container=ui
        python3 "$SRC/scripts/ci/verify_rollout.py" "$name" "$image" "$container" || recovery=$(worse "$recovery" rollback_failed)
      done
      if [ "$recovery" = verified ]; then
        # The restored release passed the same verification; Kubernetes renumbered its revision, so record it again.
        for name in nexora-backend nexora-frontend; do
          container=api; [ "$name" != nexora-frontend ] || container=ui
          python3 "$SRC/scripts/ci/platform_release.py" mark-verified "$name" "$container" "$(cat "$state/$name.image")" \
            "$(cat "$state/$name.commit" 2>/dev/null)" || echo "WARNING $name: last-verified marker not refreshed" >&2
        done
      fi
    fi
  fi
  if [ -n "$lease_holder" ]; then
    python3 "$SRC/scripts/ci/platform_lease.py" release "$lease_holder" || result=1
    # Release history (commit, image digest, start/finish, result, rollback target) for the backend to show;
    # only for a run that held the lease. Best effort: recording never changes the deploy's result.
    python3 "$SRC/scripts/ci/platform_release.py" record "$state" "$COMMIT_SHA" "$PLATFORM_IMAGE" "$STARTED" \
      "$result" "$recovery" || echo 'WARNING platform release outcome not recorded' >&2
  fi
  printf '{"commit_sha":"%s","exit_code":%s,"recovery":"%s"}\n' "$COMMIT_SHA" "$result" "$recovery" | tee "$state/result.json"
  exit "$result"
}
trap on_exit EXIT
trap 'exit 143' TERM INT
# Namespace may not exist on first installation; no release can then be in progress.
kubectl apply -f "$SRC/kubernetes/namespace.yaml" >/dev/null
# A run killed with SIGKILL (Cloud Build's kill after the TERM grace) ran no trap: its "started" journal entry has
# no outcome. This run holds the VM's deploy flock, so that run is dead: record it as interrupted with what is
# running now (nothing is redeployed), and take over the Lease it left instead of waiting for it to expire.
python3 "$SRC/scripts/ci/platform_release.py" interrupted "$state"
dead=()
if [ -s "$state/dead-holders" ]; then
  while read -r gone; do [ -z "$gone" ] || dead+=(--takeover-dead "$gone"); done < "$state/dead-holders"
fi
# A unique holder per run; an expired Lease left by a killed run is taken over, a live one refuses.
holder="cloud-platform:$COMMIT_SHA:$(date +%s)-$$"
python3 "$SRC/scripts/ci/platform_lease.py" acquire "$holder" "${dead[@]}"
lease_holder=$holder
# Journal the start before any mutation, so a SIGKILL from here on is detected by the next deploy.
python3 "$SRC/scripts/ci/platform_release.py" start "$state" "$COMMIT_SHA" "$PLATFORM_IMAGE" "$STARTED" "$holder"
# This run's fence tokens on the release targets (STATE/NAME.fence); every later write to them is checked against
# them. mark-verified reads them through these variables.
python3 "$SRC/scripts/ci/platform_lease.py" fence "$holder" "$state" nexora-backend nexora-frontend
export NEXORA_FENCE_HOLDER=$holder NEXORA_FENCE_STATE=$state
# Do not interrupt inference work while replacing the single SQLite backend. Generation runs
# inside the backend process, so a backend with no ready pod (crashing, Pending) has no
# running jobs; refusing then would block the very deployment that repairs it.
ready=$(kubectl -n nexora get deployment nexora-backend -o jsonpath='{.status.readyReplicas}' 2>/dev/null || true)
if [ "${ready:-0}" -ge 1 ]; then
  active=$(kubectl -n nexora exec deploy/nexora-backend -- python -c "import sqlite3; print(sqlite3.connect('/app/data/nexora.db', timeout=30).execute(\"select count(*) from generation_jobs where status in ('queued','running','saving')\").fetchone()[0])")
  [ "$active" = 0 ] || { echo "Active generation jobs ($active) block platform rollout; retry the build after they finish" >&2; exit 1; }
else
  echo "Backend has no ready pod; no in-process generation can be running"
fi
# Rollback targets, chosen before any change: the last verified release (nexora.ai/verified-revision), falling
# back to the template running now when no verified marker exists.
python3 "$SRC/scripts/ci/platform_release.py" plan nexora-backend api "$state"
python3 "$SRC/scripts/ci/platform_release.py" plan nexora-frontend ui "$state"

echo "== AppArmor profile nexora-workload"
install -m 0644 "$SRC/kubernetes/platform/apparmor/nexora-workload" /etc/apparmor.d/nexora-workload
apparmor_parser -r /etc/apparmor.d/nexora-workload

echo "== host services: nightly verified backup"
install -m 0750 "$SRC/deploy/gcp/backup.sh" /usr/local/sbin/nexora-backup
install -m 0644 "$SRC/deploy/gcp/nexora-backup.service" "$SRC/deploy/gcp/nexora-backup.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now nexora-backup.timer >/dev/null
# Bounded host logs (container logs are rotated by the kubelet; see vm_startup.sh).
journald=${NEXORA_JOURNALD_DIR:-/etc/systemd/journald.conf.d}
mkdir -p "$journald"
printf '[Journal]\nSystemMaxUse=500M\nMaxRetentionSec=14day\n' > "$journald/nexora.conf"
systemctl restart systemd-journald

echo "== pulling tested images"
for image in "$PLATFORM_IMAGE" "$VALIDATION_IMAGE"; do
  k3s crictl pull --creds "oauth2accesstoken:$(token)" "$image" >/dev/null
done

echo "== alert webhook credential"
# One detection-only token: Alertmanager sends it, the backend checks it. It must exist before
# Alertmanager starts (the pod mounts it). An earlier chaos-lab token is reused if present.
kubectl get namespace monitoring >/dev/null 2>&1 || kubectl create namespace monitoring >/dev/null
if ! kubectl -n monitoring get secret nexora-alert-webhook >/dev/null 2>&1; then
  { kubectl -n nexora-chaos get secret nexora-healing-webhook -o jsonpath='{.data.token}' 2>/dev/null || true; } |
    python3 -c 'import base64, json, secrets, sys; old = sys.stdin.read().strip(); token = base64.b64decode(old).decode() if old else secrets.token_urlsafe(32); print(json.dumps({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "nexora-alert-webhook", "namespace": "monitoring"}, "stringData": {"token": token}}))' |
    kubectl create -f - >/dev/null
fi

echo "== Grafana Cloud metrics"
# Optional: when the Secret Manager secret exists, Prometheus also ships a filtered set of metrics to
# the Grafana Cloud stack (monitoring/prometheus/grafana-cloud.yaml). The metrics-write token goes from
# Secret Manager to the Kubernetes Secret on stdin; it is never printed, passed as an argument or stored.
MONITORING_VALUES=(-f "$SRC/monitoring/prometheus/values.yaml" -f "$SRC/monitoring/prometheus/k3s-values.yaml")
if cloud=$(curl -sf -H "Authorization: Bearer $(token)" \
    "https://secretmanager.googleapis.com/v1/projects/$PROJECT/secrets/nexora-grafana-cloud-token/versions/latest:access"); then
  printf '%s' "$cloud" |
    python3 -c 'import base64, json, sys; token = base64.b64decode(json.load(sys.stdin)["payload"]["data"]).decode().strip(); print(json.dumps({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "nexora-grafana-cloud", "namespace": "monitoring"}, "stringData": {"username": "3800856", "password": token}}))' |
    kubectl apply -f - >/dev/null
  MONITORING_VALUES+=(-f "$SRC/monitoring/prometheus/grafana-cloud.yaml")
  echo "Grafana Cloud remote write enabled"
else
  echo "Grafana Cloud remote write not configured (no nexora-grafana-cloud-token secret)"
fi
unset cloud

echo "== monitoring (kube-prometheus-stack $(cat "$SRC/monitoring/CHART_VERSION"))"
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true
helm repo update prometheus-community >/dev/null
helm upgrade --install nexora-monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace --version "$(cat "$SRC/monitoring/CHART_VERSION")" \
  "${MONITORING_VALUES[@]}" \
  --atomic --wait --timeout 15m >/dev/null

echo "== admission policies (Kyverno chart $(cat "$SRC/kubernetes/security/KYVERNO_CHART_VERSION"))"
helm repo add kyverno https://kyverno.github.io/kyverno/ >/dev/null 2>&1 || true
helm repo update kyverno >/dev/null
helm upgrade --install kyverno kyverno/kyverno --namespace kyverno --create-namespace \
  --version "$(cat "$SRC/kubernetes/security/KYVERNO_CHART_VERSION")" -f "$SRC/kubernetes/security/kyverno-values.yaml" \
  --atomic --wait --timeout 10m >/dev/null
# Policies are in force before any platform workload below is admitted.
kubectl apply -f "$SRC/kubernetes/security/kyverno-policies.yaml"

echo "== platform manifests"
kubectl apply -f "$SRC/kubernetes/namespace.yaml" -f "$SRC/kubernetes/rbac.yaml" \
  -f "$SRC/kubernetes/staging.yaml" -f "$SRC/kubernetes/platform/model-power.yaml" -f "$SRC/kubernetes/platform/validation.yaml" \
  -f "$SRC/kubernetes/platform/generated-network.yaml"
# The credential-store Secret is created once; re-applying it would erase stored connections.
kubectl -n nexora get secret nexora-github-connections >/dev/null 2>&1 ||
  kubectl -n nexora create secret generic nexora-github-connections
sed '1,/^---$/d' "$SRC/kubernetes/platform/github-connections.yaml" | kubectl apply -f -
kubectl apply -f "$SRC/kubernetes/monitoring/dashboard.yaml" -f "$SRC/kubernetes/monitoring/alerts.yaml" \
  -f "$SRC/kubernetes/monitoring/logging.yaml"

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
  --from-literal=GITHUB_OAUTH_CLIENT_ID=Ov23likWrQMadJqffuJR \
  --from-literal=GRAFANA_LOGS_URL='https://console.cloud.google.com/logs/query;query=resource.type%3D%22global%22?project=gen-lang-client-0103573973' \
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
  --from-literal=HEALING_NAMESPACES=nexora-chaos \
  --from-literal=VALIDATION_IMAGE="$VALIDATION_IMAGE" | kubectl apply -f -

echo "== progressive delivery (Argo Rollouts chart $(cat "$SRC/kubernetes/delivery/ARGO_ROLLOUTS_CHART_VERSION"))"
helm repo add argo https://argoproj.github.io/argo-helm >/dev/null 2>&1 || true
helm repo update argo >/dev/null
helm upgrade --install argo-rollouts argo/argo-rollouts --namespace argo-rollouts --create-namespace \
  --version "$(cat "$SRC/kubernetes/delivery/ARGO_ROLLOUTS_CHART_VERSION")" -f "$SRC/kubernetes/delivery/argo-rollouts-values.yaml" \
  --atomic --wait --timeout 10m >/dev/null
sed "s|VALIDATION_IMAGE|$VALIDATION_IMAGE|g" "$SRC/kubernetes/delivery/canary.yaml" | kubectl apply -f -
sed "s|VALIDATION_IMAGE|$VALIDATION_IMAGE|g" "$SRC/kubernetes/delivery/bluegreen.yaml" | kubectl apply -f -
kubectl apply -f "$SRC/kubernetes/platform/studio-reader.yaml"

echo "== GitOps drift detection (Argo CD chart $(cat "$SRC/kubernetes/gitops/ARGO_CD_CHART_VERSION"))"
helm upgrade --install argocd argo/argo-cd --namespace argocd --create-namespace \
  --version "$(cat "$SRC/kubernetes/gitops/ARGO_CD_CHART_VERSION")" -f "$SRC/kubernetes/gitops/argo-cd-values.yaml" \
  --atomic --wait --timeout 10m >/dev/null
# Read-only repository credential from Secret Manager, passed on stdin; never printed or stored on disk.
curl -sf -H "Authorization: Bearer $(token)" \
  "https://secretmanager.googleapis.com/v1/projects/$PROJECT/secrets/nexora-github-token/versions/latest:access" |
  python3 -c 'import base64, json, sys; token = base64.b64decode(json.load(sys.stdin)["payload"]["data"]).decode().strip(); print(json.dumps({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "nexora-repository", "namespace": "argocd", "labels": {"argocd.argoproj.io/secret-type": "repository"}}, "stringData": {"type": "git", "url": "https://github.com/thakuraastha/NEXORA-AI.git", "username": "x-access-token", "password": token}}))' |
  kubectl apply -f - >/dev/null
kubectl apply -f "$SRC/kubernetes/gitops/application.yaml"
# Re-adopt after every deploy: this script applies some of the same manifests with kubectl (it must, to
# bootstrap a cluster before Argo CD exists), which drops Argo CD's tracking annotation, so every such object
# would look drifted (live 1 Dec: 12 OutOfSync resources after a deploy). Syncing the exact commit this
# deploy just applied adds the annotation back without changing content; between deploys any difference is
# real drift, and Argo CD still never syncs on its own.
kubectl -n argocd patch application nexora-cluster-config --type merge \
  -p "{\"operation\":{\"initiatedBy\":{\"username\":\"nexora-deploy\"},\"sync\":{\"revision\":\"$COMMIT_SHA\"}}}" >/dev/null

echo "== chaos lab and self-healing detection"
sed "s|VALIDATION_IMAGE|$VALIDATION_IMAGE|g" "$SRC/kubernetes/chaos/lab.yaml" | kubectl apply -f -
# Alertmanager routes every alert to NEXORA with the monitoring credential; the backend reads the same
# value (stdin only, never an argument). The earlier namespace-scoped route is removed: no duplicates.
kubectl -n monitoring get secret nexora-alert-webhook -o jsonpath='{.data.token}' |
  python3 -c 'import base64, json, sys; print(json.dumps({"stringData": {"HEALING_WEBHOOK_TOKEN": base64.b64decode(sys.stdin.read()).decode()}}))' |
  kubectl -n nexora patch secret nexora-settings --type merge --patch-file /dev/stdin >/dev/null
kubectl -n nexora-chaos delete alertmanagerconfig nexora-self-healing --ignore-not-found >/dev/null
# CI/CD reliability monitoring reads GitHub Actions run results with the existing read credential
# (also used by the Cloud Build admission gate and Argo CD); stdin only, never an argument.
curl -sf -H "Authorization: Bearer $(token)" \
  "https://secretmanager.googleapis.com/v1/projects/$PROJECT/secrets/nexora-github-token/versions/latest:access" |
  python3 -c 'import base64, json, sys; print(json.dumps({"stringData": {"GITHUB_CI_READ_TOKEN": base64.b64decode(json.load(sys.stdin)["payload"]["data"]).decode().strip()}}))' |
  kubectl -n nexora patch secret nexora-settings --type merge --patch-file /dev/stdin >/dev/null

echo "== endpoint, TLS, DNS and functional probes (Blackbox Exporter chart $(cat "$SRC/kubernetes/monitoring/BLACKBOX_CHART_VERSION"))"
PUBLIC_IP=$(curl -sf -H Metadata-Flavor:Google http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip)
sed "s|NEXORA_DOMAIN|${DOMAIN:-nexora.invalid}|g" "$SRC/kubernetes/monitoring/blackbox-values.yaml" > "$state/blackbox-values.yaml"
helm upgrade --install prometheus-blackbox-exporter prometheus-community/prometheus-blackbox-exporter --namespace monitoring \
  --version "$(cat "$SRC/kubernetes/monitoring/BLACKBOX_CHART_VERSION")" -f "$state/blackbox-values.yaml" \
  --atomic --wait --timeout 5m >/dev/null
sed -e "s|NEXORA_DOMAIN|${DOMAIN:-nexora.invalid}|g" -e "s|NEXORA_PUBLIC_IP|${PUBLIC_IP:-127.0.0.1}|g" \
  "$SRC/kubernetes/monitoring/probes.yaml" | kubectl apply -f -
kubectl apply -f "$SRC/kubernetes/monitoring/operations-alerts.yaml" -f "$SRC/kubernetes/monitoring/operations-dashboard.yaml"

# In-cluster Ollama is the AI runtime here (no Mac): running, 7 of 8 vCPUs, 7B model memory.
sed -e 's/^  replicas: 0$/  replicas: 1/' \
    -e "s/cpu: '4'/cpu: '7'/" -e 's/memory: 6Gi/memory: 20Gi/' \
    -e "/OLLAMA_CONTEXT_LENGTH/{n;s/'4096'/'8192'/}" \
    -e "/OLLAMA_KEEP_ALIVE/{n;s/60s/30m/}" \
    -e 's/storage: 16Gi/storage: 30Gi/' \
    "$SRC/kubernetes/platform/ollama.yaml" | kubectl apply -f -
# Ownership proof right before the release write: a renewed Lease cannot be taken over for its whole duration.
python3 "$SRC/scripts/ci/platform_lease.py" renew "$holder"
changed=true
sed "s|PLATFORM_IMAGE|$PLATFORM_IMAGE|g" "$SRC/kubernetes/platform/platform.yaml" | kubectl apply -f -
# The generation this apply produced: a rollback applies only while the Deployments are still at it.
python3 "$SRC/scripts/ci/platform_release.py" applied "$state"
kubectl apply -f "$SRC/deploy/gcp/access.yaml"

echo "== rollout"
kubectl -n nexora rollout status deployment/ollama --timeout=10m
kubectl -n nexora exec deployment/ollama -- ollama show qwen2.5-coder:7b >/dev/null 2>&1 ||
  kubectl -n nexora exec deployment/ollama -- ollama pull qwen2.5-coder:7b >/dev/null
kubectl -n nexora rollout status deployment/nexora-backend --timeout=15m
# Index the runbooks for failure diagnosis; idempotent, and keeps the index in step with the code.
kubectl -n nexora exec deployment/nexora-backend -- python -m rag.ingest
kubectl -n nexora rollout status deployment/nexora-frontend --timeout=10m
python3 "$SRC/scripts/ci/verify_rollout.py" nexora-backend "$PLATFORM_IMAGE" api
python3 "$SRC/scripts/ci/verify_rollout.py" nexora-frontend "$PLATFORM_IMAGE" ui
# Both passed post-deploy verification: this revision is now the last verified release, the target of the next
# automatic rollback. A missing marker only leaves the older verified release as that target.
for pair in nexora-backend:api nexora-frontend:ui; do
  python3 "$SRC/scripts/ci/platform_release.py" mark-verified "${pair%%:*}" "${pair##*:}" "$PLATFORM_IMAGE" "$COMMIT_SHA" ||
    echo "WARNING ${pair%%:*}: last-verified marker not recorded; the verified release is unaffected" >&2
done
kubectl -n nexora get deployments -o wide || true
# CVE history: record this build's Trivy scans of the exact deployed digests. The operator token goes to the
# recorder on stdin, never on a command line. Best effort: a recording problem never fails the release.
scans=()
[ -f "$SRC/.ci-evidence/cloud-platform-trivy.json" ] && scans+=("$PLATFORM_IMAGE=$SRC/.ci-evidence/cloud-platform-trivy.json")
[ -f "$SRC/.ci-evidence/cloud-validation-trivy.json" ] && scans+=("$VALIDATION_IMAGE=$SRC/.ci-evidence/cloud-validation-trivy.json")
if [ "${#scans[@]}" -gt 0 ]; then
  api="http://$(kubectl -n nexora get svc nexora-backend -o jsonpath='{.spec.clusterIP}'):8000"
  kubectl -n nexora get secret nexora-settings -o jsonpath='{.data.ADMIN_TOKEN}' | base64 -d |
    python3 "$SRC/scripts/ci/record_scans.py" --api "$api" "${scans[@]}" ||
    echo 'CVE history not recorded; the verified release is unaffected' >&2
fi
# Bounded image retention, only after the release verified: drop cached NEXORA images that no workload
# references any more. Rollback targets (old ReplicaSets) stay; a cleanup problem never fails the release.
python3 "$SRC/deploy/gcp/prune_images.py" "$PLATFORM_IMAGE" "$VALIDATION_IMAGE" ||
  echo 'Image cleanup incomplete; the verified release is unaffected' >&2
echo "Deployed $PLATFORM_IMAGE"
