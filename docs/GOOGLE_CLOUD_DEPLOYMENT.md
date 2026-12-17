# Google Cloud deployment

## Live deployment (29 November 2026)

NEXORA runs on Google Cloud as a public website. Every push to `main` on GitHub builds and deploys it.

| Site | Address |
|---|---|
| Studio | **https://8-231-85-15.sslip.io** |
| Grafana | **https://grafana.8-231-85-15.sslip.io** (Grafana's own login) |

The site is open from 08:00 to 02:00 IST.

**Cost:** the billing account is a **free-trial account**, which Google does not charge unless it is upgraded manually. The deployment uses its welcome credit (₹28,531, valid until 3 Feb 2027).

| Safeguard | Setting |
|---|---|
| Upgrading the account | Never. When the credit runs out or expires, resources stop. |
| Website hours | The VM starts at 08:00 and stops at 02:00 IST (resource policy `nexora-daily-hours`). |
| Budget alert | `nexora-credit-burn`: alerts at 50%, 90% and 100% of ₹5,000 gross usage. |
| VM cost | About ₹35 per running hour (about ₹630 a day for 18 hours), taken from the credit. That is roughly 45 days of website hours. |

**Project:** `gen-lang-client-0103573973` (Gemini Project). The account's limit on new projects was reached, so NEXORA shares this project. Region `asia-south1`, zone `asia-south1-b`.

**Resources:**

| Piece | Resource |
|---|---|
| VM | `nexora-vm`: c3-standard-8 (8 vCPU, 32 GB), Ubuntu 24.04, 100 GB pd-balanced. It runs K3s (stable channel) with the `nexora-workload` AppArmor profile, set up by `deploy/gcp/vm_startup.sh`. |
| Services on the VM | Backend, Studio, in-cluster Ollama with `qwen2.5-coder:7b` (CPU, 8,192 context), restricted validation Jobs, Prometheus, Grafana and Alertmanager (kube-prometheus-stack 92.16.0) |
| Images | Artifact Registry `asia-south1-docker.pkg.dev/gen-lang-client-0103573973/nexora/{platform,validation}`, deployed by digest |
| GitHub link | Cloud Build connection `nexora-github` → repository `NEXORA-AI` → trigger `nexora-deploy` on `^main$` (pushes that change only `docs/**` or `*.md` are skipped), running `deploy/gcp/cloudbuild.yaml` as `nexora-deployer` |
| Deploy step | Copies `kubernetes/`, `monitoring/` and `deploy/gcp/` to the VM over IAP SSH, then runs `deploy/gcp/deploy_on_vm.sh` with the exact digests. That script pulls the images with the VM's short-lived token, upgrades monitoring, applies the manifests, pulls the model if missing, indexes the runbooks and waits for every rollout. |
| Rollback and release history | Before changing anything, `deploy_on_vm.sh` chooses each rollback target with `scripts/ci/platform_release.py plan`: the **last verified release**, named by the `nexora.ai/verified-revision` annotation on `nexora-backend` and `nexora-frontend` (the same marker the lab's self-healing uses), read from the ReplicaSet Kubernetes keeps for it. If there is no marker, or that ReplicaSet is gone, it falls back to the template running before the deploy and logs a `WARNING ... falls back to the previous release` line. After both Deployments pass `verify_rollout.py` (digest, readiness, HTTP, functional self-test), `mark-verified` records that revision, image digest and commit as the new last verified release (annotation only; no rollout). A restored release that passes verification is marked again. Every run that held the deployment lease records its outcome (commit SHA, image digest, start and finish, `success` / `rolled_back` / `failed`, rollback target) in `/var/lib/nexora/platform-releases.jsonl` on the VM and sends it to the backend from inside the backend pod (`POST /api/platform-releases`, using the pod's own token). Entries the backend missed are resent by the next deploy. The history appears under **Recovery and rollback history** (`GET /api/platform-releases`, `/api/deployment-history?environment=platform`, `/api/rollback-history`). Recording is best effort and never changes the deploy's result. Runs refused by the lease or the host lock are not recorded; they remain in the Cloud Build log only. |
| Secrets | The workspace token is in Secret Manager (`nexora-admin-token`). Only the VM's service account can read it, and it is never printed. GitHub API access (CI/CD and Releases pages) is not configured; connect it from Studio with a fine-grained token. |
| Network | The fixed IP `nexora-ip` (8.231.85.15) has a free `sslip.io` name. Caddy on the VM (set up by `vm_startup.sh` from the `nexora-domain` metadata) serves Studio and Grafana over HTTPS with automatically renewed Let's Encrypt certificates, and redirects HTTP to HTTPS. `nexora-allow-web` opens only ports 80 and 443 to the internet. The backend API, Ollama and Prometheus are not reachable from outside (checked: 8000, 11434, 9090 and 30501 are closed). The NodePorts stay reachable only through IAP tunnels (`nexora-allow-iap`). The project's default `default-allow-ssh` rule still allows SSH from anywhere, protected by OS Login keys. |
| Who can do what | Anyone can open the site and read its pages. Creating projects, running the AI and every other change need the workspace token. |

**Verified on the VM (29 November 2026):**

| Check | Result |
|---|---|
| GitHub-triggered deploys | `215610a` (manual run) and `18605b1` (started by the push to `main`): build, push and deploy all succeeded; the first took 9 minutes |
| Pods | 13 running across `nexora`, `monitoring` and `kube-system` |
| Studio and Grafana | 200 through the IAP tunnels; Studio pages load without exceptions |
| Prometheus | 14 of 14 targets up |
| Backend routes | `/health` returns 200. GET routes: 13 return 200, 8 return 401 without a token, and 2 return 503 because GitHub isn't configured (`/api/pipelines`, `/api/deliveries`). |
| Write routes | All 43 reject requests without a token |
| AI runtime | In-cluster Ollama `qwen2.5-coder:7b` |
| API app | Generated in 182 s; passed restricted Kubernetes validation in 6 s |
| Browser app | Generated in 641 s (2 attempts); passed validation in 6 s |
| Failure diagnosis | 74 s |
| AI fix | 54 s (removed the bad import) |

CPU-only inference makes the AI steps about 2–4 times slower than on the Mac. The free trial allows no GPUs.

**One-time setup** (already done; idempotent): `deploy/gcp/setup_project.sh PROJECT BILLING_ACCOUNT`.

**CI on Google Cloud while GitHub Actions cannot run.** GitHub Actions is blocked on this account until 1 January
(its jobs end with 0 steps executed), so Cloud Build runs the same checks:

| Trigger | When | Runs | Identity |
|---|---|---|---|
| `nexora-deploy` | push to `main` (approval required) | `scripts/ci/cloud_ci.sh` when GitHub started no CI job, then image builds, scans and the VM deploy | `nexora-deployer` |
| `nexora-pr-ci` | pull request to `main` | `scripts/ci/cloud_ci.sh` (exceptions check, AST, Ruff, pytest, Bandit) and Gitleaks; builds and deploys nothing | `nexora-pr-ci` (log writing only) |

Both post their result to the commit as a GitHub check. Studio's **Latest CI on main** and the Cloud Build list on
Pipelines read those checks; GitHub runs that executed no step are left out of the CI lists rather than shown as
failed tests. External contributors' pull requests run `nexora-pr-ci` only after an owner comments `/gcbrun`.
The pull-request build configuration is inline in the trigger (`gcloud builds triggers describe nexora-pr-ci
--region asia-south1`).

**Infrastructure recovery:** if the VM, the Terraform state or the project is lost, follow the
[infrastructure recovery runbook](TERRAFORM_RECOVERY_RUNBOOK.md). It covers how state is stored, rebuilding the
VM from `deploy/terraform`, importing again, checking a plan for destroy/replace, the approval rule, redeploying
and restoring the nightly verified backup. Its recovery steps have never been run live.

**Open the site:** https://8-231-85-15.sslip.io. Enter the workspace token under **Workspace access** to make changes.

**Private access (optional):** the IAP tunnels still work.

```sh
gcloud compute start-iap-tunnel nexora-vm 30501 --local-host-port=localhost:18501 --zone asia-south1-b --project gen-lang-client-0103573973
```

To get the workspace token (it prints to your terminal only):

```sh
gcloud secrets versions access latest --secret nexora-admin-token --project gen-lang-client-0103573973
```

The Grafana `admin` password is in the `monitoring/nexora-monitoring-grafana` Secret on the VM.

**Start and stop the VM:**

```sh
gcloud compute instances start nexora-vm --zone asia-south1-b --project gen-lang-client-0103573973
gcloud compute instances stop nexora-vm --zone asia-south1-b --project gen-lang-client-0103573973
```

Starting it brings every service and the website back from its disks. The daily schedule does this automatically at 08:00 IST.

---

The sections below are the earlier readiness notes, kept for reference.


Prepared 29 November 2026 (IST). No Google Cloud resources have been created.

## Current cloud account check

The selected project is **My First Project**, ID `project-3d4acef8-fe89-4e4a-9dc`.
After the user's billing setup, the console labels the account **Paid account**.
Its Credits page says **No credits to display**, while a banner says trial
prepayment may take up to 24 hours to appear. Treat trial funding as unverified.
The user's last explicit spending limit is zero; no paid resources may be
provisioned until a revised limit is supplied or usable trial funding is verified.

## Complete service inventory for migration

Observed from the running cluster on 29 November 2026:

| Component | Current workloads | Cloud migration requirement |
| --- | --- | --- |
| Studio and API | `nexora-frontend`, `nexora-backend` | Remote-build platform image; authenticated UI; internal API |
| AI generation | `ollama` (paused locally; active inference uses the Mac) | Start cloud Kubernetes Ollama with its model PVC; measure inference there |
| Released application | `nexora-app` | Publish its bootstrap image to the cloud registry; preserve release identity and source |
| Generated applications | `project-14-preview`, `project-15-preview` | Rebuild/publish both exact sources, preserve hashes and runtime isolation |
| Validation | Restricted Jobs in `nexora-validation` | Cloud-pullable validation image, RBAC, quotas and deny-all networking |
| Metrics | Prometheus StatefulSet, Operator, kube-state-metrics, node-exporter DaemonSet | Cloud-compatible Helm configuration, durable metrics storage, target discovery |
| Alerts | Alertmanager StatefulSet | Durable configuration and an explicitly configured notification receiver |
| Dashboards | Grafana Deployment and dashboard sidecars | Migrate dashboards and data sources; authenticated access |
| Workspace data | `nexora-data` PVC, 8 GiB requested | Consistent SQLite/source/history backup and restore |
| Model cache | `ollama-models` PVC, 16 GiB requested | Transfer approved model data or download models inside the cloud cluster |
| Dashboard state | Grafana PVC, 1 GiB requested | Backup/restore dashboard state or recreate from versioned provisioning |

The renderer covers core platform/model infrastructure; it is not by itself a
complete migration of application images, live data or the Helm monitoring stack.
Existing `localhost/nexora-*` images cannot be pulled by Google Cloud nodes.
Completed benchmark and seed Jobs are historical evidence, not always-running
services; preserve their results without replaying fault experiments in production.
GitHub Actions and the existing Grafana Cloud account remain external integrations.
When the Secret Manager secret `nexora-grafana-cloud-token` exists, each deploy also sends a filtered set of
metrics to Grafana Cloud (`monitoring/prometheus/grafana-cloud.yaml`); see `docs/RUN_AND_TROUBLESHOOTING.md`, section 6.

## Observed local health

- API `/health`: HTTP 200, service reports `ok`.
- Existing unit/application suite: 282 passed, 12 infrastructure tests deselected, 30.62 seconds.
- Cloud bundle checks: four passed; renderer and its tests pass Ruff.
- Five application/platform Deployments ready. Backend/frontend have zero restarts since their latest rollout.
- Prometheus: 16 of 16 targets up. Grafana `/api/health`: database `ok`.
- Only firing alert was the intentional Watchdog heartbeat.
- Projects → Code review → Releases → Monitoring preserves project 15 and source `94cb12f7e210` in the browser. Source approval and Kubernetes validation evidence are displayed; publication/deployment remain explicit human choices.
- Latest CI run: https://github.com/thakuraastha/NEXORA-AI/actions/runs/46190890181 (success).
- Unauthenticated project creation, generation-job submission and analysis return HTTP 401.

This is a bounded readiness check, not a guarantee of flawless behavior. Generation was not rerun during this check to avoid loading the Mac. The existing generation measurements and their sample limitations are in `OBSERVED_RESULTS.md` and `NEXORA_REMEDIATION_REPORT.md`.

The selected preview's CPU/memory cards have no matching container series even though pod-level cAdvisor data exists and its application metrics work. The UI correctly shows “No data.” Historical preview restart counts are not current restart incidents. Confirm resource telemetry after migration; do not replace missing measurements with zeroes. Grafana Cloud remote ingestion has not been established by these local checks.

## Inputs required before provisioning

1. Google Cloud project ID, permitted region and monthly spending limit.
2. Access to the intended project with billing enabled and permission to manage GKE/Artifact Registry. Use interactive Google sign-in; do not paste passwords or service-account keys into chat.
3. Whether an existing cluster can be reused. Prefer this to creating a second billed cluster.
4. For public access: hostname and the Google identities allowed through Identity-Aware Proxy (IAP). Keep the initial deployment private until HTTPS and access controls pass.

GKE nodes, persistent disks, load balancing, outbound traffic and any GPU inference incur separate charges. A budget alert does not enforce a spending cap. Choose node capacity and model size against the approved limit before creation. The rendered model profile uses CPU inference with 3B, not the Mac's 7B Metal performance; cloud latency must be measured separately.

## Prepared private manifest renderer

Run from the repository with the environment's Python:

```sh
.venv/bin/python -m scripts.render_gke \
  --platform-image REGION-docker.pkg.dev/PROJECT/REPOSITORY/platform@sha256:ACTUAL_DIGEST \
  --validation-image REGION-docker.pkg.dev/PROJECT/REPOSITORY/validation@sha256:ACTUAL_DIGEST \
  --grafana-url https://YOUR_AUTHENTICATED_GRAFANA/d/nexora/nexora-ai \
  --output data/gke-reviewed.yaml
```

Replace every placeholder; the renderer rejects non-digest image references. It makes no cloud or cluster calls, never reads credentials and refuses to overwrite an existing reviewed bundle. It includes RBAC, validation isolation, platform/model PVCs, Services and monitoring discovery. It deliberately excludes all Secret objects to avoid resetting credentials on re-application.

Differences from the local setup:

- Ollama uses `http://ollama:11434` inside Kubernetes. No Mac hostname or loopback inference dependency.
- GKE Persistent Disk CSI `standard-rwo` storage. Backend stays single-replica with Recreate because SQLite and workspace files are on one RWO disk.
- RuntimeDefault AppArmor replaces the Lima-only `nexora-workload` profile; nonroot, seccomp and dropped capabilities remain. Validate model-runner termination and generated-test server cleanup on the actual GKE node image before accepting this profile.
- Ollama starts paused. Start it only after capacity checks, pull the selected model into its PVC, then verify an actual generation and unload cycle. GPU use requires a separately reviewed resource/node configuration.
- Services stay ClusterIP. No external IP, public API or public model port is created.
- Empty credential-store Secret and populated settings Secret must be initialized separately. Settings require a nonempty `ACCESS_USERS_JSON` with named users to protect API reads as well as writes. Generate fresh workspace tokens for cloud use. Never commit rendered secrets.

## Deployment sequence after project and budget are supplied

1. Authenticate `gcloud` to the selected account and explicitly select the approved project. Inventory clusters, billing and quotas before enabling APIs or creating resources.
2. Select a supported GKE cluster with network-policy enforcement, PD CSI and adequate capacity. Keep an explicit cloud kubeconfig distinct from `data/k3s-kubeconfig`; pass it on every kubectl command. Never run the local migration/rollout scripts against cloud.
3. Build Linux images for the node architecture remotely, scan them, publish to Artifact Registry and capture digests. Do not upload `.env`, local databases, model volumes, tokens or kubeconfigs as build context. Grant the node service account only the required registry read access.
4. Install a pinned, reviewed kube-prometheus-stack release named `nexora-monitoring` in `monitoring` before applying the ServiceMonitor. Use the generic monitoring values as a starting point, not Lima's custom AppArmor values. Provision retained Prometheus storage and alert delivery; install the existing dashboard and rules.
5. Create namespaces, the authenticated workspace settings and an initially empty GitHub-connection Secret through a secure channel. Keep GitHub permissions scoped to the selected private repository; do not migrate an entire personal CLI login by default.
6. Render the bundle, run server-side dry-run with the explicit cloud kubeconfig, review admission results, then apply it. Confirm UID ownership and writable PVCs before starting the backend.
7. Migrate a consistent backup using the documented backup/restore procedure. Verify database integrity, project source hashes and deployment-history records. Back up any existing destination first. Never copy a live SQLite file directly or overwrite local originals.
8. Start Ollama, install the selected model and verify actual inference, cancellation, unload, refreshed-job recovery, denied unauthorized writes and private-repository reads. Run restricted validation Jobs and inspect startup, termination, network-denial and OOM evidence.
9. Configure authenticated HTTPS access to the UI. IAP must cover the UI's pages and WebSocket connection. Backend, Prometheus and Ollama remain internal. Verify unauthenticated access is denied and an authorized user can complete the browser journey before sharing a URL.
10. Test a disposable full-stack app: plan → approved generation → ZIP → code/dead-code review → explicitly approved PR → CI → approved release → preflight → rollout → smoke checks → monitoring. Preserve image digests, run links and timestamps. Test backup restoration and interrupted-release recovery on a disposable target.
11. Only after cloud acceptance, decide which local workloads to pause to reduce Mac load. Keep a recoverable local backup until cloud restore and data checks pass.

## Recovery and completion criteria

ImagePullBackOff: inspect Pod events, exact digest, architecture and node service-account registry access. Pending PVC: inspect the StorageClass, CSI controller and zone constraints. Pending Pods: inspect scheduling events, requests and quota before enlarging nodes. Model timeouts/OOM: inspect runner logs and memory; do not silently raise resource costs. Authorization failures: verify the selected project/account and scoped IAM, rather than weakening auth.

Do not announce cloud deployment complete without observed Ready workloads, tested HTTPS/authentication, working in-cluster inference, restored source/history, validated release and usable monitoring. Do not destroy a cluster as a recovery shortcut; assess retained disks, backups, ongoing billable resources and user data first.

Reference: [GKE pricing](https://cloud.google.com/kubernetes-engine/pricing), [Artifact Registry with GKE](https://docs.cloud.google.com/artifact-registry/docs/integrate-gke), [IAP for GKE](https://docs.cloud.google.com/chrome-enterprise-premium/docs/securing-kubernetes-engine).
