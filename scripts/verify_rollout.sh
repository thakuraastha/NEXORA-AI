#!/usr/bin/env bash
set -euo pipefail
name="${1:-nexora-app}"
namespace="${2:-nexora}"
kubectl -n "$namespace" rollout status "deployment/$name" --timeout=120s
kubectl -n "$namespace" get "deployment/$name" -o json | python3 -c '
import json,sys
x=json.load(sys.stdin); s=x.get("status",{}); n=x["spec"].get("replicas",1)
assert n>0 and s.get("observedGeneration",0)>=x["metadata"]["generation"]
assert all(s.get(k,0)==n for k in ("replicas","updatedReplicas","readyReplicas","availableReplicas"))
print("Rollout and readiness verified")'
