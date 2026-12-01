#!/usr/bin/env bash
# Compute Engine startup script for the NEXORA VM: installs K3s and Helm once, then
# reloads the nexora-workload AppArmor profile on every boot. Idempotent.
set -euo pipefail

# Pin the K3s node name before K3s first starts. GCE may report the short or the full
# hostname at boot; a renamed node strands every local volume pinned to the old name
# (backend data, the model and Grafana then stay Pending).
mkdir -p /etc/rancher/k3s
if [ ! -s /etc/rancher/k3s/config.yaml ]; then
  printf 'node-name: %s\n' "$(curl -sf -H Metadata-Flavor:Google \
    http://metadata.google.internal/computeMetadata/v1/instance/hostname)" > /etc/rancher/k3s/config.yaml
fi

# Bounded container logs on the shared disk: the kubelet rotates each container log at 10 MiB and
# keeps 3 files. Read when K3s starts, i.e. on the next boot (the VM restarts daily on its schedule).
if ! grep -q container-log-max-size /etc/rancher/k3s/config.yaml; then
  printf 'kubelet-arg:\n  - "container-log-max-size=10Mi"\n  - "container-log-max-files=3"\n' >> /etc/rancher/k3s/config.yaml
fi

if ! command -v k3s >/dev/null; then
  # Official installer, pinned to the version observed on the current cloud node. Traefik and the service load balancer are not
  # used: Studio and Grafana are reached only through an IAP tunnel to NodePorts.
  curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=v1.37.2+k3s1 sh -s - server \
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

# Public HTTPS website: Caddy obtains and renews a free Let's Encrypt certificate for the
# domain in the instance metadata (nexora-domain) and proxies Studio and Grafana. Of the
# backend API only the account routes are published (register, tokens, whoami, logout and
# GitHub linking, used by the `nexora` CLI); the rest of the API, Prometheus and Ollama stay
# internal and are reached through Studio.
meta() { curl -sf -H Metadata-Flavor:Google "http://metadata.google.internal/computeMetadata/v1/instance/$1"; }
DOMAIN=$(meta attributes/nexora-domain || true)
if [ -n "$DOMAIN" ]; then
  command -v caddy >/dev/null || { apt-get update -q && apt-get install -y -q caddy; }
  NODE_IP=$(meta network-interfaces/0/ip)
  cat > /etc/caddy/Caddyfile <<CADDY
$DOMAIN {
	encode gzip
	header Strict-Transport-Security "max-age=31536000"
	@account path /api/auth/* /api/github/account /api/github/account/*
	handle @account {
		reverse_proxy $NODE_IP:30800
	}
	handle {
		reverse_proxy $NODE_IP:30501
	}
}

grafana.$DOMAIN {
	encode gzip
	header Strict-Transport-Security "max-age=31536000"
	reverse_proxy $NODE_IP:30300
}
CADDY
  systemctl enable caddy >/dev/null 2>&1
  systemctl reload-or-restart caddy
fi
