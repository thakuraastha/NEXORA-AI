# Infrastructure recovery runbook (Terraform)

How to rebuild NEXORA's Google Cloud infrastructure from `deploy/terraform` after a loss, and how to bring
the platform and its data back afterwards. Written against `deploy/terraform` (`versions.tf`, `variables.tf`,
`main.tf`, `imports.tf`, `outputs.tf`, `bootstrap.sh`), `deploy/gcp` and `scripts/ci/terraform_plan.py` as
of commit `4633ccf`.

**What has and has not run live.** Only these parts of Terraform have run against the live project: the
import of the existing resources (30 Nov: 42 imported, then a second plan showed no changes), two approved
applies on 1 Dec (a targeted one that excluded the VM, and a 1-change update of the VM startup metadata), and
the read-only plan in CI. The nightly backup and its restore test run every night, but they restore only to a
scratch file. **No recovery in this runbook has ever been carried out live.** Every step marked
**[never run live]** is untested. Read it all the way through before you start, and stop at the first output
you did not expect.

## 0. Rules that apply to every step

1. **Approval comes before any change.** The platform owner must explicitly approve, in writing (for example
   on the issue or PR for the incident), the exact plan summary: each resource address and its action
   (import, create, update, delete, replace). You apply only the saved plan file that was approved. If the
   plan changes, run it again and get a new approval. Every `terraform apply`, `terraform import`,
   `terraform force-unlock`, state-object restore and VM replacement needs this approval. This is how every
   live apply so far has been done (G8, G10 and F5-5 in the audit).
2. **Destroy or replace needs separate approval and a backup first.** A plan that deletes or replaces anything
   (`-` or `-/+` in the text plan; `delete` or `replace` in the summary from section 3) is refused by default.
   CI refuses it too (`scripts/ci/terraform_plan.py` exits 1). Replacing `google_compute_instance.nexora`
   deletes its boot disk, which holds K3s, every PersistentVolume (database, vector store, model, Grafana)
   and the local backups. Approve it only for that one address, and only after section 5.1 has confirmed a
   verified off-VM backup.
3. **Never use** `terraform destroy`, `-auto-approve`, or an apply from CI. CI has no identity that could apply
   anyway: `nexora-tf-plan` is read-only, through keyless OIDC.
4. **No secret values belong in Terraform, the repository or this runbook.** Secret Manager *versions* are
   never managed by Terraform, so they never enter the state (`terraform.tfvars.example`). Do not print the
   workspace token, GitHub tokens or Kubernetes Secrets while you recover.
5. **Add no new paid resources.** A recovery recreates what `main.tf` declares, nothing more. If you are
   thinking about a disk snapshot or a second VM, that is a cost decision the owner makes, not a step here.

## 1. How the state is stored and secured

| Item | Where / how |
|---|---|
| Backend | `gcs` in `versions.tf`: bucket `gen-lang-client-0103573973-nexora-tfstate`, prefix `nexora/infrastructure`. The state object is `nexora/infrastructure/default.tfstate`; while a run holds the lock there is also `default.tflock`. |
| Bucket | Created once, outside Terraform, by `deploy/terraform/bootstrap.sh` (idempotent): region `asia-south1`, uniform bucket-level access, public access prevention, **object versioning on**. Terraform does not manage the bucket, so no Terraform run can delete it. |
| Who can read it | Project principals with Storage access through IAM, plus `nexora-tf-plan` (`roles/storage.objectViewer`, `google_storage_bucket_iam_member.tf_plan_state`) for the CI plan. CI plans use `-lock=false`, so they never write to the bucket and never hold the lock. |
| What it contains | Resource attributes such as names, IDs, IAM members, VM metadata (the startup script) and the *name* of the Cloud Build OAuth secret version. It holds no secret values. |
| Inputs | `terraform.tfvars` (git-ignored) holds `github_app_installation_id`, `github_oauth_token_secret_version` and `billing_account`. In CI they come from repository secrets (`TF_VAR_*`). Copy the file from `terraform.tfvars.example`; never commit it. |
| Versions | Terraform `>= 1.14.0`; CI pins `hashicorp/terraform:1.14.3` by digest. The provider is `hashicorp/google >= 6.30.0, < 8.0.0`, locked by the committed `.terraform.lock.hcl`. |

## 2. Working set-up (operator workstation)

Run these from a checkout of `main`. You need your own Google identity with rights on the project; nothing is
stored in the repository.

```sh
cd deploy/terraform
gcloud auth application-default login          # your identity, for the provider and the gcs backend
cp terraform.tfvars.example terraform.tfvars    # git-ignored; fill in the three values (installation ID, secret version name, billing account)
terraform init -lockfile=readonly -input=false
```

Keep plan files **outside the checkout**: `.gitignore` does not cover `*.tfplan`, and a plan file contains
variable values. The examples use `PLAN=$HOME/nexora-recovery.tfplan`. Delete the file after the apply.

## 3. Checking that a plan destroys or replaces nothing (before any apply)

```sh
PLAN=$HOME/nexora-recovery.tfplan
terraform plan -input=false -out="$PLAN"                                   # never shows secret values
terraform show -no-color "$PLAN" | grep -E '^Plan:|must be replaced|will be destroyed|will be imported|will be created' || true
# Machine check with the same classification CI uses; exits 1 on any delete or replace:
terraform show -json "$PLAN" | (cd ../.. && python3 -c 'import json, sys; sys.path.insert(0, "scripts/ci"); from terraform_plan import summarize; s = summarize(json.load(sys.stdin)); print(json.dumps(s, indent=2)); sys.exit(1 if s["delete"] or s["replace"] else 0)')
```

Expected results:

- The `Plan:` line shows `0 to destroy`, and no resource *must be replaced*.
- `summarize` prints empty `delete` and `replace` lists and exits 0. (It lists creates and in-place updates
  for the reviewer. Imports are counted on the `Plan:` line.)
- Every create, update and import is one this recovery needs, and nothing else. Compare it with the latest
  CI plan (the GitHub Actions `terraform-plan` job; artifact `ci-evidence-terraform-plan`), which shows what
  the live project looked like before the incident.

As a second check that does not depend on your local tools, you can run the repository's own CI plan script.
It needs Docker and pulls the pinned Terraform image. It prints only addresses and actions, and fails on any
delete or replace:

```sh
cd ../..   # repository root
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) \
TF_VAR_github_app_installation_id=... TF_VAR_github_oauth_token_secret_version=... TF_VAR_billing_account=... \
python3 scripts/ci/terraform_plan.py
```

Then get the approval from section 0, and apply **only the saved file**:

```sh
terraform apply "$PLAN"     # applies exactly the approved plan; no new plan, no prompt bypass
rm -f "$PLAN"
terraform plan -input=false -detailed-exitcode   # exit 0 = "No changes": code and cloud agree again
```

## 4. Recovering the infrastructure

Pick the case that matches what was lost. Start every case with a read-only check of what still exists:

```sh
P=gen-lang-client-0103573973
gcloud compute instances describe nexora-vm --zone asia-south1-b --project $P --format='value(status)'
gcloud compute addresses describe nexora-ip --region asia-south1 --project $P --format='value(address)'
gcloud storage ls gs://$P-nexora-backups/nexora/ | tail -3     # newest off-VM backups
gcloud storage ls gs://$P-nexora-tfstate/nexora/infrastructure/
```

### 4.1 The VM is gone (deleted, or lost with its disk) [never run live]

`google_compute_instance.nexora` uses `auto_delete = true` on its boot disk, so deleting the VM also deletes
everything on it. The fixed IP, firewall rules, service accounts, registry, buckets and Cloud Build trigger are
separate resources and remain.

1. Section 2, then section 3. The expected plan is **`1 to add, 0 to change, 0 to destroy`**: only
   `google_compute_instance.nexora`, with `startup-script` from `deploy/gcp/vm_startup.sh` and the
   `nexora-domain` and `nexora-backup-bucket` metadata. If anything else shows up, stop and find out why first.
2. Get the approval, then `terraform apply "$PLAN"`. The new VM boots Ubuntu 24.04 LTS
   (`ubuntu-os-cloud/ubuntu-2404-lts-amd64`; later image changes are ignored by `lifecycle`). The startup
   script pins the K3s node name, installs K3s `v1.37.2+k3s1` and Helm `v3.17.3` (checksum-verified), and
   sets up Caddy for `https://<ip-with-dashes>.sslip.io`.
3. Wait for K3s:
   `gcloud compute ssh nexora-vm --zone asia-south1-b --tunnel-through-iap --project $P --command 'sudo k3s kubectl get nodes'`.
   SSH works only through IAP (`nexora-allow-iap`) with OS Login.
4. Continue with section 5 (platform, then data).

The VM keeps its schedule (`nexora-daily-hours`: runs 08:00 to 02:00 IST). A deploy outside those hours is
refused by the Cloud Build `deploy` step.

### 4.2 The VM exists but is broken beyond repair [never run live]

Terraform can only replace the VM, which destroys its disk (rule 0.2). Do these steps in order:

1. Section 5.1: confirm that the newest off-VM backup is `verified`. If the VM still boots, run one more
   backup first (`sudo systemctl start nexora-backup.service`; its result is in
   `journalctl -u nexora-backup -n 5`).
2. Plan the replacement explicitly and save it:
   `terraform plan -input=false -replace=google_compute_instance.nexora -out="$PLAN"`.
   Section 3 must show exactly one replace (that address) and nothing else. The machine check exits 1 here,
   as it should: this is the one destructive change, and it needs its own written approval.
3. `terraform apply "$PLAN"`, then steps 3 and 4 of 4.1.

### 4.3 The state is damaged or deleted, but the resources exist [never run live]

The infrastructure has not changed; only Terraform's record of it has. Recover the state, then check it with
a plan. Running a plan with broken state would try to *create* resources that already exist.

1. **Restore an earlier state version.** The bucket is versioned:
   ```sh
   gcloud storage ls -a gs://$P-nexora-tfstate/nexora/infrastructure/default.tfstate   # every generation, oldest first
   gcloud storage cp "gs://$P-nexora-tfstate/nexora/infrastructure/default.tfstate#GENERATION" \
     gs://$P-nexora-tfstate/nexora/infrastructure/default.tfstate                       # needs approval
   ```
   This writes a new live version and keeps every older one. Then run section 3. The expected result is
   **No changes** (or only the changes the latest CI plan already showed).
2. **A stale lock** (`Error acquiring the state lock`). First confirm that nobody is running Terraform: CI
   plans never take the lock. Then, with approval, run `terraform force-unlock LOCK_ID`, using the ID from the
   error message.
3. **No usable version is left: adopt the resources again.** `imports.tf` still holds import blocks for the
   resources that existed before Terraform. They do nothing while the state is intact, and they adopt the
   resources again into empty state. The ten resources added by the 1 Dec apply have **no** import blocks.
   Without them, the plan would try to create these, and they already exist:
   `google_project_service.apis["sts.googleapis.com"]`, `google_iam_workload_identity_pool.github`,
   `google_iam_workload_identity_pool_provider.github`, `google_service_account.tf_plan`,
   `google_service_account_iam_member.tf_plan_federation`, `google_project_iam_member.tf_plan` (three roles),
   `google_billing_account_iam_member.tf_plan_budget_reader[0]` and `google_storage_bucket_iam_member.tf_plan_state`.
   Add a temporary `deploy/terraform/recovery_imports.tf` (do not commit it). It uses the same ID formats as
   `imports.tf`. It has not been checked with `terraform validate`; run that first.
   ```hcl
   locals { tf_plan_email = "nexora-tf-plan@${var.project}.iam.gserviceaccount.com" }
   import {
     to = google_project_service.apis["sts.googleapis.com"]
     id = "${local.p}/sts.googleapis.com"
   }
   import {
     to = google_iam_workload_identity_pool.github
     id = "projects/${local.p}/locations/global/workloadIdentityPools/nexora-github"
   }
   import {
     to = google_iam_workload_identity_pool_provider.github
     id = "projects/${local.p}/locations/global/workloadIdentityPools/nexora-github/providers/nexora-ci"
   }
   import {
     to = google_service_account.tf_plan
     id = "projects/${local.p}/serviceAccounts/${local.tf_plan_email}"
   }
   import {
     to = google_service_account_iam_member.tf_plan_federation
     id = "projects/${local.p}/serviceAccounts/${local.tf_plan_email} roles/iam.workloadIdentityUser principalSet://iam.googleapis.com/projects/${data.google_project.current.number}/locations/global/workloadIdentityPools/nexora-github/attribute.repository/${var.github_ci_repository}"
   }
   import {
     for_each = toset(["roles/viewer", "roles/iam.securityReviewer", "roles/serviceusage.serviceUsageConsumer"])
     to       = google_project_iam_member.tf_plan[each.value]
     id       = "${local.p} ${each.value} serviceAccount:${local.tf_plan_email}"
   }
   import {
     for_each = var.billing_account == "" ? toset([]) : toset(["reader"])
     to       = google_billing_account_iam_member.tf_plan_budget_reader[0]
     id       = "${var.billing_account} roles/billing.viewer serviceAccount:${local.tf_plan_email}"
   }
   import {
     to = google_storage_bucket_iam_member.tf_plan_state
     id = "b/${local.p}-nexora-tfstate roles/storage.objectViewer serviceAccount:${local.tf_plan_email}"
   }
   ```
   Two IDs are hard-coded in `imports.tf`: the Cloud Build trigger (`de6c22a6-...`) and the budget
   (`45768416-...`). If either object was recreated outside Terraform, find its current ID
   (`gcloud builds triggers list --region asia-south1 --project $P`;
   `gcloud billing budgets list --billing-account ACCOUNT`) and correct the import block before planning.
   Section 3 must then show **only imports**: `N to import, 0 to add, 0 to change, 0 to destroy`, apart from
   in-place updates you can explain. Apply with approval, delete `recovery_imports.tf`, and confirm that a
   new plan shows "No changes".

### 4.4 The whole project is lost [never run live, and mostly out of scope]

`main.tf` says `terraform apply` on an empty project recreates the footprint, but this has never been tried,
and it needs manual work that Terraform cannot do:

- create or choose a project and billing account, change `var.project`, and the hard-coded backend bucket in
  `versions.tf`;
- run `bootstrap.sh` (the state bucket must exist before `terraform init`);
- delete `imports.tf`, as its own header says: on an empty project there is nothing to import;
- install the Cloud Build GitHub App and authorize the `nexora-github` connection, which produces the
  installation ID and OAuth secret version used as inputs;
- add secret values: the workspace token (as `deploy/gcp/setup_project.sh` does: generated, never printed)
  and the `nexora-github-token` value (by hand);
- set the GitHub Actions variables for the read-only plan (`GCP_WORKLOAD_IDENTITY_PROVIDER`,
  `GCP_TF_PLAN_SERVICE_ACCOUNT` from `terraform output`).

The fixed IP and its `sslip.io` name would change. The data **cannot be recovered**, because the backup bucket
is in the same project (see section 7).

## 5. Restoring the platform afterwards

### 5.1 Choose the backup first

`deploy/gcp/backup.sh` runs every night at 01:30 IST (`nexora-backup.timer`; `Persistent=true` runs a missed
backup at the next boot). It writes `gs://gen-lang-client-0103573973-nexora-backups/nexora/<UTC stamp>/` with
`nexora.sqlite`, `chroma.tgz` and `backup.json` (`id`, `sha256`), and it reports `"backup":"verified"` only
after the uploaded copy has been downloaded again, checksum- and integrity-checked, and restored to a scratch
file. Objects are deleted after 30 days. Choose the newest stamp that has all three objects:

```sh
gcloud storage ls gs://$P-nexora-backups/nexora/ | tail -5
gcloud storage ls gs://$P-nexora-backups/nexora/STAMP/
```

On the old VM, if it still boots, `journalctl -u nexora-backup` shows which run reported `verified`. The
backend also records each backup as a heartbeat (Workspace operations).

### 5.2 Deploy the platform [the deploy runs on every release; on a fresh VM it has never run live]

Platform deploys go through the existing gated Cloud Build trigger. There is no other route.

```sh
gcloud builds triggers run nexora-deploy --region asia-south1 --branch main --project $P
```

The build waits for an operator's **approval** (`approval_config`; approve it in Cloud Build → History). It
deploys only the current `main` commit that passed CI (`github_gate.py`). It refuses if the VM is not
`RUNNING`. Then `deploy_on_vm.sh` does the rest under its flock and Lease: it pulls the digest-pinned images,
installs monitoring, Kyverno, Argo Rollouts and Argo CD, applies the manifests, pulls the 7B model, rolls back
automatically if verification fails, and installs and enables `nexora-backup.timer`.

On a fresh VM the deploy also recreates, from Secret Manager, what lived only in the old cluster:

- `nexora-settings`, with `ADMIN_TOKEN` from `nexora-admin-token`. `ACCESS_USERS_JSON` is reset to `{}` and
  `GITHUB_TOKEN` is empty.
- The Argo CD repository credential and the CI-read token, from `nexora-github-token`.
- A **new** alert-webhook token, and an **empty** `nexora-github-connections` Secret.

### 5.3 Restore the database and vector store into the new cluster [never run live]

Do this right after 5.2, before anyone uses the new installation; anything written before the restore is
moved aside. Run it on the VM as root (`gcloud compute ssh nexora-vm --zone asia-south1-b --tunnel-through-iap --project $P`,
then `sudo -i`). Nothing here prints a credential. The access token goes straight into curl, the same way
`backup.sh` uses it.

```sh
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
P=gen-lang-client-0103573973 BUCKET=gen-lang-client-0103573973-nexora-backups STAMP=REPLACE_WITH_CHOSEN_STAMP
token() { curl -sf -H Metadata-Flavor:Google http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token | python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])'; }
work=$(mktemp -d /var/tmp/nexora-restore.XXXXXX)
for f in backup.json nexora.sqlite chroma.tgz; do
  curl -sf -H "Authorization: Bearer $(token)" -o "$work/$f" \
    "https://storage.googleapis.com/storage/v1/b/$BUCKET/o/nexora%2F$STAMP%2F$f?alt=media"
done
# Same checks as backup.sh: checksum, SQLite integrity, archive readable; restore to a NEW file.
sha=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["sha256"])' "$work/backup.json")
echo "$sha  $work/nexora.sqlite" | sha256sum -c -
python3 - "$work/nexora.sqlite" "$work/nexora-restored.db" <<'PY'
import sqlite3, sys
with sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True) as source:
    assert source.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "integrity check failed"
    with sqlite3.connect(sys.argv[2]) as target:
        source.backup(target)
PY
tar tzf "$work/chroma.tgz" >/dev/null

# Stop the only database writer, then find the nexora-data volume on the node (K3s local-path).
kubectl -n nexora scale deployment/nexora-backend --replicas=0
kubectl -n nexora wait --for=delete pod -l app=nexora-backend --timeout=180s
PV=$(kubectl -n nexora get pvc nexora-data -o jsonpath='{.spec.volumeName}')
DATA=$(kubectl get pv "$PV" -o jsonpath='{.spec.hostPath.path}{.spec.local.path}')
ls -la "$DATA"      # expect nexora.db (and -wal/-shm), chroma/, backups/
# Move the fresh database and index aside (never delete them), then put the restored copies in place.
mkdir "$DATA/pre-restore-$STAMP"
mv "$DATA"/nexora.db "$DATA"/nexora.db-wal "$DATA"/nexora.db-shm "$DATA/chroma" "$DATA/pre-restore-$STAMP/" 2>/dev/null || true
install -o 10001 -g 10001 -m 0600 "$work/nexora-restored.db" "$DATA/nexora.db"
tar xzf "$work/chroma.tgz" -C "$DATA" && chown -R 10001:10001 "$DATA/chroma"
kubectl -n nexora scale deployment/nexora-backend --replicas=1
kubectl -n nexora rollout status deployment/nexora-backend --timeout=15m
# Same post-deploy verification the deploy uses (digest, readiness, HTTP, functional self-test):
REL=$(ls -1dt /opt/nexora/releases/*/ | head -1)
python3 "$REL/scripts/ci/verify_rollout.py" nexora-backend "$(kubectl -n nexora get deployment nexora-backend -o jsonpath='{.spec.template.spec.containers[0].image}')" api
kubectl -n nexora exec deployment/nexora-backend -- python -m rag.ingest   # refresh the runbook index, as every deploy does
rm -rf "$work"
```

Notes:

- The database is restored to `/app/data/nexora.db`, the path `DATABASE_URL` points to. Restoring under
  another file name and overriding `DATABASE_URL` (the local procedure in
  [RUN_AND_TROUBLESHOOTING.md](RUN_AND_TROUBLESHOOTING.md#8-backup-and-safe-restore)) would leave the
  deploy's active-generation check reading the empty file at the default path.
- The backend runs any pending schema migrations at startup. It takes its own pre-migration copy under
  `/app/data/backups/` first.
- `chroma.tgz` is copied while the backend runs, so it is only crash-consistent, and the nightly check only
  lists the archive (`tar tzf`). If the backend fails to read it, move `chroma` aside again and rerun
  `python -m rag.ingest`. That rebuilds the runbook index. Whether the incident-memory vectors can be rebuilt
  from the database has not been verified.

### 5.4 Prove the recovery

1. Studio opens at the `website` output (`terraform output website`), and Grafana at the `grafana` output.
2. With the workspace token, projects, release history (**Recovery and rollback history**) and the audit log
   show the data from before the loss, up to the backup's time stamp.
3. Run one backup by hand and check that it reaches `verified`:
   `sudo systemctl start nexora-backup.service && journalctl -u nexora-backup -n 5`.
4. `terraform plan -detailed-exitcode` exits 0, and the next CI `terraform-plan` job passes.
5. Record what was done, the plan summaries, the approvals and the backup stamp, as an operations event.

## 6. Recovery point and time

- **Data:** up to about one day is lost. The last backup is at 01:30 IST and the VM stops at 02:00.
  Everything written after the chosen backup is gone.
- **Time:** never measured end to end. On record: a full first deploy took about 9 minutes (29 Nov), on top
  of VM boot and K3s installation, plus the download of the 7B model.

## 7. Not covered

- **Losing the project, or the backup bucket.** Backups live in the same project
  (`gen-lang-client-0103573973-nexora-backups`); there is no copy in another project or region, and objects
  are deleted after 30 days.
- **Kubernetes Secrets and in-cluster state that is not in the backup:** stored GitHub connections
  (`nexora-github-connections`; users must connect again), named users in `ACCESS_USERS_JSON`, the
  alert-webhook token (regenerated), the Grafana admin password (regenerated by the chart), Prometheus and
  Alertmanager history, and Argo CD and Argo Rollouts history. (Projects, release and rollback history, the
  audit log, personal tokens and the CVE history are in the SQLite backup.)
- **Cloud Build build history and logs, Artifact Registry images** (kept by the cleanup policy only: the
  newest 10, plus anything younger than 7 days), **Cloud Logging**, and the budget's past alerts.
- **Resources outside Terraform:** the state bucket (`bootstrap.sh`), secret *values*, the Cloud Build GitHub
  App installation and its OAuth authorization, GitHub repository settings (Actions variables and secrets),
  the project's own `default` network and its `default-allow-ssh` rule, and OS Login users.
- **Application releases** in the `nexora` and `nexora-staging` namespaces (`nexora-app`, previews). They are
  not recreated by the platform deploy. Their release records come back with the database, but the
  workloads must be released again through NEXORA.
- **Rolling the infrastructure code back** (a bad Terraform change). Revert the commit through a PR and plan
  again. This runbook does not cover partial rollbacks of an apply.
- **The commands in 4.1 to 4.4 and 5.3 have never been run live,** and the temporary import file in 4.3 has
  not been validated. Rehearse them before relying on them.
