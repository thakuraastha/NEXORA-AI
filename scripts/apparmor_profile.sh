#!/usr/bin/env bash
# Install or refresh the nexora-workload AppArmor profile in the Lima VM node.
# Idempotent; the profile is stored in /etc/apparmor.d so it loads again at boot,
# before k3s starts pods that reference it.
set -euo pipefail
cd "$(dirname "$0")/.."
VM="${NEXORA_VM:-nexora-k8s}"
limactl shell "$VM" -- sudo tee /etc/apparmor.d/nexora-workload >/dev/null < kubernetes/platform/apparmor/nexora-workload
limactl shell "$VM" -- sudo apparmor_parser --replace --write-cache /etc/apparmor.d/nexora-workload
limactl shell "$VM" -- sh -c 'sudo grep "^nexora-workload " /sys/kernel/security/apparmor/profiles'
