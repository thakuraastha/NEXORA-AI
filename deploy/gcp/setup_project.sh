#!/usr/bin/env bash
# One-time Google Cloud setup for NEXORA on a free-trial billing account. Idempotent.
# Usage: deploy/gcp/setup_project.sh PROJECT_ID BILLING_ACCOUNT_ID
# Creates: Artifact Registry repo, two least-privilege service accounts, the workspace
# token in Secret Manager (never printed), IAP and HTTPS firewall rules, a fixed IP, website hours
# schedule, a budget alert and the c3-standard-8 VM. Only Studio and Grafana are public, over HTTPS.
set -euo pipefail
PROJECT=$1
BILLING=$2
REGION=asia-south1
ZONE=asia-south1-b
VM=nexora-vm
NUMBER=$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')
VM_SA=nexora-vm@$PROJECT.iam.gserviceaccount.com
DEPLOYER=nexora-deployer@$PROJECT.iam.gserviceaccount.com
HERE=$(cd "$(dirname "$0")" && pwd)
g() { gcloud --project "$PROJECT" --quiet "$@"; }
exists() { "$@" >/dev/null 2>&1; }

g services enable compute.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
  iap.googleapis.com secretmanager.googleapis.com oslogin.googleapis.com billingbudgets.googleapis.com

exists g artifacts repositories describe nexora --location "$REGION" ||
  g artifacts repositories create nexora --location "$REGION" --repository-format docker \
    --description "NEXORA platform and validation images"

for account in nexora-vm nexora-deployer; do
  exists g iam service-accounts describe "$account@$PROJECT.iam.gserviceaccount.com" ||
    g iam service-accounts create "$account" --display-name "$account"
done
sleep 5

# VM: pull images, read its one secret, write logs and metrics.
g artifacts repositories add-iam-policy-binding nexora --location "$REGION" \
  --member "serviceAccount:$VM_SA" --role roles/artifactregistry.reader >/dev/null
for role in roles/logging.logWriter roles/monitoring.metricWriter; do
  g projects add-iam-policy-binding "$PROJECT" --member "serviceAccount:$VM_SA" --role "$role" --condition None >/dev/null
done

if ! exists g secrets describe nexora-admin-token; then
  python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")' |
    g secrets create nexora-admin-token --replication-policy automatic --data-file -
fi
g secrets add-iam-policy-binding nexora-admin-token \
  --member "serviceAccount:$VM_SA" --role roles/secretmanager.secretAccessor >/dev/null

# Cloud Build's exact-commit admission step reads only the existing GitHub CI credential.
# No key is created or copied into the build context; only that step receives secretEnv.
if exists g secrets describe nexora-github-token; then
  g secrets add-iam-policy-binding nexora-github-token \
    --member "serviceAccount:$DEPLOYER" --role roles/secretmanager.secretAccessor >/dev/null
else
  echo 'Configure nexora-github-token securely before enabling cloud CI-gated deployment.' >&2
fi

# Deployer (Cloud Build): push images, SSH to the VM through IAP only, write build logs.
g artifacts repositories add-iam-policy-binding nexora --location "$REGION" \
  --member "serviceAccount:$DEPLOYER" --role roles/artifactregistry.writer >/dev/null
for role in roles/logging.logWriter roles/compute.osAdminLogin roles/compute.viewer roles/iap.tunnelResourceAccessor; do
  g projects add-iam-policy-binding "$PROJECT" --member "serviceAccount:$DEPLOYER" --role "$role" --condition None >/dev/null
done
g iam service-accounts add-iam-policy-binding "$VM_SA" \
  --member "serviceAccount:$DEPLOYER" --role roles/iam.serviceAccountUser >/dev/null

# Only Google's IAP range reaches SSH, Studio and Grafana.
exists g compute firewall-rules describe nexora-allow-iap ||
  g compute firewall-rules create nexora-allow-iap --network default --direction INGRESS \
    --source-ranges 35.235.240.0/20 --allow tcp:22,tcp:30501,tcp:30300 --target-tags nexora

# Public website: only HTTPS (and HTTP for certificate checks and redirects) is open to all.
exists g compute firewall-rules describe nexora-allow-web ||
  g compute firewall-rules create nexora-allow-web --network default --direction INGRESS \
    --source-ranges 0.0.0.0/0 --allow tcp:80,tcp:443 --target-tags nexora

# Website hours 08:00-02:00 IST stretch the free-trial credit.
exists g compute resource-policies describe nexora-daily-hours --region "$REGION" ||
  g compute resource-policies create instance-schedule nexora-daily-hours --region "$REGION" \
    --vm-start-schedule "0 8 * * *" --vm-stop-schedule "0 2 * * *" --timezone Asia/Kolkata
g projects add-iam-policy-binding "$PROJECT" \
  --member "serviceAccount:service-$NUMBER@compute-system.iam.gserviceaccount.com" \
  --role roles/compute.instanceAdmin.v1 --condition None >/dev/null

# A fixed public IP; the free sslip.io name for it is the website's domain.
exists g compute addresses describe nexora-ip --region "$REGION" ||
  g compute addresses create nexora-ip --region "$REGION"
IP=$(g compute addresses describe nexora-ip --region "$REGION" --format='value(address)')

if ! exists g compute instances describe "$VM" --zone "$ZONE"; then
  g compute instances create "$VM" --zone "$ZONE" --machine-type c3-standard-8 \
    --image-family ubuntu-2404-lts-amd64 --image-project ubuntu-os-cloud \
    --boot-disk-size 100GB --boot-disk-type pd-balanced \
    --service-account "$VM_SA" --scopes cloud-platform --tags nexora \
    --address nexora-ip --metadata enable-oslogin=TRUE --metadata-from-file startup-script="$HERE/vm_startup.sh" \
    --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring \
    --resource-policies nexora-daily-hours
fi

# Alert on gross usage (credits excluded) so credit burn is visible early.
if ! gcloud billing budgets list --billing-account "$BILLING" --format='value(displayName)' | grep -qx nexora-credit-burn; then
  gcloud billing budgets create --billing-account "$BILLING" --display-name nexora-credit-burn \
    --budget-amount 5000INR --filter-projects "projects/$PROJECT" \
    --credit-types-treatment exclude-all-credits \
    --threshold-rule percent=0.5 --threshold-rule percent=0.9 --threshold-rule percent=1.0
fi
# Off-VM backups: private bucket, no public access, copies age out after 30 days.
BACKUPS="$PROJECT-nexora-backups"
if ! exists gcloud storage buckets describe "gs://$BACKUPS" --project "$PROJECT"; then
  gcloud storage buckets create "gs://$BACKUPS" --project "$PROJECT" --location "$REGION" \
    --default-storage-class STANDARD --uniform-bucket-level-access --public-access-prevention >/dev/null
fi
printf '{"rule":[{"action":{"type":"Delete"},"condition":{"age":30}}]}' > /tmp/nexora-lifecycle.json
gcloud storage buckets update "gs://$BACKUPS" --lifecycle-file /tmp/nexora-lifecycle.json >/dev/null
for role in roles/storage.objectCreator roles/storage.objectViewer; do
  gcloud storage buckets add-iam-policy-binding "gs://$BACKUPS" --member "serviceAccount:$VM_SA" --role "$role" >/dev/null
done
g compute instances add-metadata "$VM" --zone "$ZONE" \
  --metadata "nexora-domain=${IP//./-}.sslip.io,nexora-backup-bucket=$BACKUPS" >/dev/null
echo "Website: https://${IP//./-}.sslip.io"
echo "Project $PROJECT ready: VM $VM in $ZONE"
