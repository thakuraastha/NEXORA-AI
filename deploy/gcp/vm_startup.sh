#!/usr/bin/env bash
# Compute Engine startup script for the NEXORA VM: installs K3s and Helm once, then
# reloads the nexora-workload AppArmor profile on every boot. Idempotent.
set -euo pipefail

if ! command -v k3s >/dev/null; then
  # Official installer, stable channel. Traefik and the service load balancer are not
  # used: Studio and Grafana are reached only through an IAP tunnel to NodePorts.
  curl -sfL https://get.k3s.io | INSTALL_K3S_CHANNEL=stable sh -s - server \
    --disable traefik --disable servicelb --write-kubeconfig-mode 0600
fi

if ! command -v helm >/dev/null; then
  version=v3.17.3
  tmp=$(mktemp -d)
  curl -sfL "https://get.helm.sh/helm-${version}-linux-amd64.tar.gz" -o "$tmp/helm.tgz"
  curl -sfL "https://get.helm.sh/helm-${version}-linux-amd64.tar.gz.sha256sum" -o "$tmp/helm.sha256"
  (cd "$tmp" && echo "$(cut -d' ' -f1 helm.sha256)  helm.tgz" | sha256sum -c -)
  tar -xzf "$tmp/helm.tgz" -C "$tmp" && install -m 0755 "$tmp/linux-amd64/helm" /usr/local/bin/helm
  rm -rf "$tmp"
fi

if [ -f /etc/apparmor.d/nexora-workload ]; then
  apparmor_parser -r /etc/apparmor.d/nexora-workload
fi
