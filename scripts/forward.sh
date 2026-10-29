#!/usr/bin/env bash
# Run from the repository root; restart after app/Prometheus pod replacement.
set -euo pipefail
export KUBECONFIG="${NEXORA_ADMIN_KUBECONFIG:-$(pwd)/data/admin-kubeconfig}"
pids=()
cleanup() { for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null || true; done; }
trap cleanup EXIT INT TERM
kubectl -n nexora port-forward --address 127.0.0.1 service/nexora-app 18080:8000 &
pids+=("$!")
kubectl -n monitoring port-forward --address 127.0.0.1 service/nexora-monitoring-kube-pro-prometheus 19090:9090 &
pids+=("$!")
kubectl -n monitoring port-forward --address 127.0.0.1 service/nexora-monitoring-grafana 13000:80 &
pids+=("$!")
wait
