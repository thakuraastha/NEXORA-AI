# Google Cloud deployment readiness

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
