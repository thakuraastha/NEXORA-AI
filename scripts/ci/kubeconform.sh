#!/usr/bin/env bash
# Schema validation of every Kubernetes manifest in kubernetes/ (plus any rendered manifests given as
# arguments), shared by .github/workflows/ci.yml and the Cloud Build fallback (scripts/ci/cloud_ci.sh).
# -strict rejects unknown and duplicate fields; a kind without a schema fails (no -ignore-missing-schemas).
# Core schemas are for the K3s version deploy/gcp/vm_startup.sh installs; CRD schemas (Argo CD/Rollouts,
# Prometheus Operator, Kyverno) come from the community catalogue. Both schema sources are pinned to a
# commit, so a schema can change only through a reviewed edit here. Helm values files are not manifests.
# Usage: bash scripts/ci/kubeconform.sh KUBECONFORM_BINARY [RENDERED_MANIFEST...]
set -euo pipefail
binary=${1:?usage: kubeconform.sh KUBECONFORM_BINARY [RENDERED_MANIFEST...]}
shift
KUBERNETES_VERSION=1.37.2
CORE_SCHEMAS='https://raw.githubusercontent.com/yannh/kubernetes-json-schema/8f3a9bddccbbf525cf0ec3580f752659011e1fa8/{{.NormalizedKubernetesVersion}}-standalone{{.StrictSuffix}}/{{.ResourceKind}}{{.KindSuffix}}.json'
CRD_SCHEMAS='https://raw.githubusercontent.com/datreeio/CRDs-catalog/c8d113b36f975e6aa942b34a80a2074d242dea08/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
cache=.ci-bin/kubeconform-cache
mkdir -p "$cache"
manifests=()
while IFS= read -r -d '' file; do manifests+=("$file"); done < <(find kubernetes -name '*.yaml' ! -name '*values.yaml' -print0 | sort -z)
exec "$binary" -strict -summary -output text -kubernetes-version "$KUBERNETES_VERSION" -cache "$cache" \
  -schema-location "$CORE_SCHEMAS" -schema-location "$CRD_SCHEMAS" "${manifests[@]}" "$@"
