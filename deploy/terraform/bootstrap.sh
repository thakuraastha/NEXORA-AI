#!/usr/bin/env bash
# One-time: the versioned, private state bucket Terraform's gcs backend uses. Idempotent.
set -euo pipefail
PROJECT=${PROJECT:-gen-lang-client-0103573973}
BUCKET="$PROJECT-nexora-tfstate"
if ! gcloud storage buckets describe "gs://$BUCKET" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://$BUCKET" --project "$PROJECT" --location asia-south1 \
    --uniform-bucket-level-access --public-access-prevention
fi
gcloud storage buckets update "gs://$BUCKET" --versioning >/dev/null
echo "State bucket gs://$BUCKET ready"
