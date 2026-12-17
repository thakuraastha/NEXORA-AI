# Reference deployment: Google Cloud free-trial VM with K3s

NEXORA supports **one** deployment environment: a single Google Cloud VM (`nexora-vm`, c3-standard-8, 8 vCPU,
32 GiB, Ubuntu 24.04, zone `asia-south1-b`) running single-node K3s, in project `gen-lang-client-0103573973`,
paid from the billing account's free-trial credit. Everything else (the local Lima workspace on a Mac, the GKE
plan, Docker Compose) is a development setup or history, not a supported deployment.

This page is the operator's index. It links to the documents that hold the detail rather than repeating them,
and says for every item whether it has been **exercised live** on this VM or **not exercised live**. As of
17 December 2026.

| Item | Status | Detail |
| --- | --- | --- |
| [Installation](#installation) | Terraform import and approved applies: exercised live. Building the VM from nothing with Terraform: not exercised live | [GOOGLE_CLOUD_DEPLOYMENT.md](GOOGLE_CLOUD_DEPLOYMENT.md), [TERRAFORM_RECOVERY_RUNBOOK.md](TERRAFORM_RECOVERY_RUNBOOK.md) |
| [Configuration](#configuration) | Exercised live (applied by every deploy) | `deploy/gcp/deploy_on_vm.sh` |
| [Secret management](#secret-management) | Exercised live (workspace and GitHub tokens). Grafana Cloud token: not configured | [GOOGLE_CLOUD_DEPLOYMENT.md](GOOGLE_CLOUD_DEPLOYMENT.md) |
| [Database initialization and migrations](#database-initialization-and-migrations) | Exercised live (migrated to `0013_job_lifecycle` on 16 Dec) | `backend/core/migrations.py`, `migrations/` |
| [Upgrade procedure](#upgrade-procedure) | Exercised live (every platform release) | [GOOGLE_CLOUD_DEPLOYMENT.md](GOOGLE_CLOUD_DEPLOYMENT.md) |
| [Backup](#backup) | Exercised live (nightly, verified) | [RUN_AND_TROUBLESHOOTING.md §8](RUN_AND_TROUBLESHOOTING.md#8-backup-and-safe-restore) |
| [Restoration](#restoration) | Scratch-file restore test: exercised live nightly. Restore into the cluster: **not exercised live** | [TERRAFORM_RECOVERY_RUNBOOK.md §5.3](TERRAFORM_RECOVERY_RUNBOOK.md#53-restore-the-database-and-vector-store-into-the-new-cluster-never-run-live) |
| [Monitoring](#monitoring) | Prometheus, Grafana, Alertmanager: exercised live. Grafana Cloud remote write and external alert receivers: not configured | [OBSERVABILITY.md](OBSERVABILITY.md) |
| [Troubleshooting](#troubleshooting) | — | below |
| [Rollback](#rollback) | Rollback target selection: exercised live. An automatic platform rollback: **not exercised live**. Manual `kubectl rollout undo`: not exercised live | [KUBERNETES_VERIFICATION.md](KUBERNETES_VERIFICATION.md#fenced-writes-recovery-outcomes-and-interrupted-operations) |
| [Disaster recovery](#disaster-recovery) | **Not exercised live** | [TERRAFORM_RECOVERY_RUNBOOK.md](TERRAFORM_RECOVERY_RUNBOOK.md) |

## Zero-cost constraint

The billing account is a free trial; Google does not charge it unless it is upgraded by hand, and it is never
upgraded. When the credit runs out or expires, resources stop. The VM runs only 08:00 to 02:00 IST (resource
policy `nexora-daily-hours`) and a budget alert (`nexora-credit-burn`) watches the credit. A recovery or upgrade
adds no paid resource: anything beyond what `deploy/terraform/main.tf` declares is a cost decision for the owner.
Figures: [GOOGLE_CLOUD_DEPLOYMENT.md](GOOGLE_CLOUD_DEPLOYMENT.md), "Cost".

## Prerequisites

- A Google identity with rights on the project, `gcloud` signed in, and IAP SSH access to the VM (OS Login).
- Terraform `>= 1.14.0` and the inputs in `deploy/terraform/terraform.tfvars.example` (installation ID, Cloud
  Build OAuth secret version name, billing account), copied to the git-ignored `terraform.tfvars`.
- The Cloud Build GitHub connection `nexora-github` and the `nexora-deploy` trigger (in Terraform).
- Secret Manager secrets `nexora-admin-token` and `nexora-github-token` readable by the VM's service account.

## Installation

*Terraform import (30 Nov, 42 resources) and approved applies (1 Dec): exercised live. A fresh VM from Terraform:
not exercised live.*

1. One-time project setup: `deploy/gcp/setup_project.sh PROJECT BILLING_ACCOUNT` (idempotent; already done).
2. Terraform state bucket: `deploy/terraform/bootstrap.sh` (versioned, public access prevented; outside
   Terraform).
3. Infrastructure: `deploy/terraform` (VM, firewall, service accounts, IAM, buckets, static IP, schedule, trigger,
   budget). Apply only an approved saved plan, never `-auto-approve` or `destroy`
   ([runbook §0 and §3](TERRAFORM_RECOVERY_RUNBOOK.md#0-rules-that-apply-to-every-step)).
4. The VM's startup script `deploy/gcp/vm_startup.sh` installs K3s `v1.37.2+k3s1`, Helm `v3.17.3`, the
   `nexora-workload` AppArmor profile and Caddy (HTTPS for Studio and Grafana).
5. The first platform deploy (the [upgrade procedure](#upgrade-procedure)) installs everything in the cluster.

## Configuration

*Exercised live: every deploy applies it.*

`deploy/gcp/deploy_on_vm.sh` writes the backend and Studio settings; edit them there, not on the VM. Key names
only (values are in the script or in Secret Manager):

- **ConfigMap `nexora/nexora-settings`** (re-applied by every deploy): `DATABASE_URL`, `GITHUB_AUTH_MODE`,
  `GITHUB_REPOSITORY`, `GITHUB_OAUTH_CLIENT_ID`, `GRAFANA_LOGS_URL`, `OLLAMA_URL`, `OLLAMA_MODEL`, `OLLAMA_NUM_CTX`,
  `OLLAMA_NUM_PREDICT`, `OLLAMA_KEEP_ALIVE`, `VALIDATION_APPARMOR_PROFILE`, `GENERATION_MODE`, `KUBE_NAMESPACE`,
  `PROMETHEUS_URL`, `GRAFANA_URL`, `CHROMA_PATH`, `HF_HOME`, `VALIDATION_NAMESPACE`, `HEALING_NAMESPACES`,
  `VALIDATION_IMAGE`.
- **Secret `nexora/nexora-settings`** (created once; later deploys patch only the last two keys): `ADMIN_TOKEN`,
  `ACCESS_USERS_JSON`, `GITHUB_TOKEN`, `HEALING_WEBHOOK_TOKEN`, `GITHUB_CI_READ_TOKEN`.
- Other Secrets the deploy creates once and never overwrites: `nexora/nexora-github-connections` (stored GitHub
  connections), `monitoring/nexora-alert-webhook`.

Settings the backend reads, with defaults: `backend/core/config.py`. Release verification deadlines (startup 90 s,
readiness 15 s, stability 15 s) are settings too; see
[KUBERNETES_VERIFICATION.md](KUBERNETES_VERIFICATION.md#release-verification-phases-deadlines-and-failure-classes).

## Secret management

*Exercised live for `nexora-admin-token` and `nexora-github-token`. `nexora-grafana-cloud-token` does not exist.*

- Secret values live in Secret Manager, never in Git, Terraform state or `terraform.tfvars`.
- The deploy reads them with the VM's short-lived metadata token and pipes them on stdin into Kubernetes Secrets;
  they are never printed, passed as arguments or written to disk.
- `nexora-admin-token` becomes `ADMIN_TOKEN`; `nexora-github-token` becomes the Argo CD repository credential and
  `GITHUB_CI_READ_TOKEN`; `nexora-grafana-cloud-token` (optional) enables Grafana Cloud remote write.
- Never print a value while operating. To create or rotate a secret, type it at a hidden prompt as shown in
  [RUN_AND_TROUBLESHOOTING.md §6](RUN_AND_TROUBLESHOOTING.md#6-grafana-accounts-and-alerts), then redeploy.
- Exposure: only Studio and Grafana are reachable from the internet (ports 80 and 443 through Caddy). The backend
  API is internal; on its internal port `GET /api/projects` and `GET /api/validation-runs/{id}` answer without a
  token (existing design); every write route needs one.

## Database initialization and migrations

*Exercised live: the 16 Dec deploys migrated the database to `0013_job_lifecycle`.*

The backend runs pending Alembic migrations (`migrations/`) automatically at startup, before it serves requests
or starts workers (`backend/core/migrations.py`; current head `0013_job_lifecycle`). Before upgrading an existing
SQLite file it copies it to `/app/data/backups/schema-<UTC>.sqlite`. Going back to an older schema means restoring
a backup taken before the upgrade. The database is SQLite at `/app/data/nexora.db` on the `nexora-data` volume.

## Upgrade procedure

*Exercised live: every platform release, most recently `665eb7d` (revision 35), `57bf0db` (revision 36) and
`51eb642` on 16–17 Dec.*

1. Merge a PR into `main`. A push that changes only `docs/**` or `*.md` does not start a build.
2. The `nexora-deploy` Cloud Build build **waits for an operator's approval** (Cloud Build → History). Approve
   only the build of the commit you mean to ship.
3. The build (`deploy/gcp/cloudbuild.yaml`) admits only a `main` commit whose CI passed; while GitHub Actions
   cannot start jobs it runs the same checks itself (`scripts/ci/cloud_ci.sh`). It builds the images, scans them
   with Trivy (HIGH and CRITICAL with a fix fail the build), pushes them by digest, checks it is still the newest
   deployable commit, and runs `deploy/gcp/deploy_on_vm.sh` on the VM over IAP SSH.
4. `deploy_on_vm.sh` takes a host lock and the `nexora-operation-lock` Lease, claims fence tokens on
   `nexora-backend` and `nexora-frontend`, chooses the rollback target, journals a `started` entry, applies the
   manifests, verifies the rollout (digest, readiness, HTTP, functional self-test), and marks the new release as
   the last verified one. Outcomes appear under **Recovery and rollback history** (`GET /api/platform-releases`).
5. If the deploy fails outside the scheduled hours (VM stopped), it says so and changes nothing; re-run the build.

**When the image scan fails on a fixed HIGH CVE in a Debian package,** move the Debian snapshot date
(`ARG DEBIAN_SNAPSHOT` in every Containerfile; all recipes move together) to a snapshot that has the fixed
package, through a normal PR. This has happened three times: snapshots of 11 Dec (#68, glibc and OpenSSL),
15 Dec (#74, Chromium) and 16 Dec (#79, `shadow`, CVE-2026-150246).

## Backup

*Exercised live: nightly; `"backup":"verified"` first recorded 30 Nov (audit section 4).*

`deploy/gcp/backup.sh`, run at 01:30 IST by `nexora-backup.timer` (a missed run happens at the next boot):
verified SQLite snapshot plus the Chroma vector store to the `gen-lang-client-0103573973-nexora-backups` bucket,
then the uploaded SQLite copy is downloaded, checksum- and integrity-checked and restored to a scratch file. Each
run reports a heartbeat to the watchdog (26 h deadline). Objects are deleted after 30 days; seven local snapshots
are kept. What it does not cover: [runbook §7](TERRAFORM_RECOVERY_RUNBOOK.md#7-not-covered).

## Restoration

*The nightly scratch-file restore test is exercised live. Restoring into the cluster has **not been exercised
live**.*

Follow [TERRAFORM_RECOVERY_RUNBOOK.md §5.1 and §5.3](TERRAFORM_RECOVERY_RUNBOOK.md#5-restoring-the-platform-afterwards):
choose a verified backup, stop the backend, move the current database and index aside (never delete them), put
the restored copies at `/app/data/nexora.db` and `/app/data/chroma`, scale back up and verify. Do **not** restore
under another file name and override `DATABASE_URL` (that local-workspace procedure breaks the deploy's
active-generation check on the VM). Rehearse it before relying on it.

## Monitoring

*Prometheus, Grafana, Alertmanager, Blackbox probes and the watchdog: exercised live. Grafana Cloud remote write:
not configured. External alert notification: not configured.*

- kube-prometheus-stack (chart version in `monitoring/CHART_VERSION`) in namespace `monitoring`; Grafana is public
  at the `grafana.` subdomain with its own login. Dashboards, alerts, ownership and limits:
  [OBSERVABILITY.md](OBSERVABILITY.md).
- Grafana Cloud remote write turns on only when the Secret Manager secret `nexora-grafana-cloud-token` exists;
  it does not, so the deploy log says "Grafana Cloud remote write not configured". Setup:
  [RUN_AND_TROUBLESHOOTING.md §6](RUN_AND_TROUBLESHOOTING.md#6-grafana-accounts-and-alerts).
- All monitoring runs on the VM it watches: a full VM outage cannot be reported by this stack.

## Troubleshooting

- Open a shell: `gcloud compute ssh nexora-vm --zone asia-south1-b --tunnel-through-iap`, then
  `sudo k3s kubectl -n nexora get pods`.
- **Deploy stopped at `scan-built-images`:** a fixed HIGH or CRITICAL CVE; bump the Debian snapshot (see
  [Upgrade procedure](#upgrade-procedure)).
- **Deploy stopped at `trusted-ci`:** read the failing step in the Cloud Build log. The Cloud Build worker is a
  freshly booted Linux machine; #78 (a Lease renewal skipped because `time.monotonic()` was compared with 0) was
  found there and not on a developer machine.
- **Deploy says the VM is not RUNNING:** outside 08:00 to 02:00 IST; re-run after 08:00.
- **Deploy refused by the Lease or host lock:** another operation holds it; see the Lease and lock steps in
  [OPERATIONS.md](OPERATIONS.md#deployments) and never delete a Lease blindly.
- **Backup missing:** `journalctl -u nexora-backup -n 20` on the VM and the backup heartbeat in Studio.
- Symptom-by-symptom checks for the application and Studio:
  [RUN_AND_TROUBLESHOOTING.md §7](RUN_AND_TROUBLESHOOTING.md#7-troubleshooting-by-symptom) (written for the local
  workspace; replace `--kubeconfig=data/k3s-kubeconfig` with `sudo k3s kubectl` on the VM).

## Rollback

*Choosing the last verified release as the target: exercised live in the 16–17 Dec deploys. An automatic
rollback of the platform: **not exercised live** (it has never been triggered). Manual `kubectl rollout undo`: not
exercised live.*

- **Automatic.** If verification fails, `deploy_on_vm.sh` restores, under its fence, the last verified release
  (`nexora.ai/verified-revision` on `nexora-backend` and `nexora-frontend`), or the template that ran before the
  deploy if there is no marker, verifies the restored release and records the outcome (`rolled_back`, or a
  `rollback_failed` recovery).
  Details: [GOOGLE_CLOUD_DEPLOYMENT.md](GOOGLE_CLOUD_DEPLOYMENT.md) ("Rollback and release history") and
  [KUBERNETES_VERIFICATION.md](KUBERNETES_VERIFICATION.md#fenced-writes-recovery-outcomes-and-interrupted-operations).
- **Manual fallback**, only when no deploy is running (check the Lease first):
  `sudo k3s kubectl -n nexora rollout undo deployment/nexora-backend` (and `nexora-frontend`), or
  `--to-revision=<N>` with the revision named in the `nexora.ai/verified-revision` annotation. Then wait for
  `rollout status` and check `/health`. A manual undo is not recorded in the platform release history; record it
  as an operations event. The next deploy reapplies `main`, so fix forward through a PR.
- Application releases (generated apps) have their own verified rollback through Studio; the 17 Dec rollout
  trials measured its verifier and restore on a fixture:
  [docs/research/rollout-trials/README.md](research/rollout-trials/README.md).

## Disaster recovery

*Not exercised live: no step of the runbook has ever been carried out.*

[TERRAFORM_RECOVERY_RUNBOOK.md](TERRAFORM_RECOVERY_RUNBOOK.md) covers a lost VM, a broken VM, damaged Terraform
state and a lost project, then redeploying and restoring the nightly backup. Recovery point: up to about one day
(last backup 01:30 IST). Recovery time: never measured end to end. Backups live in the same project and region;
there is no copy elsewhere.
