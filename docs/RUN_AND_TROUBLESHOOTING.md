# NEXORA: daily running, access and troubleshooting

This guide is for an existing installation; run every command from the root of
your NEXORA-AI checkout. The API, Studio, Ollama, application
previews, Prometheus, Alertmanager and local Grafana run in Kubernetes under
containerd. The Mac runs the Lima VM and owned loopback port forwards. GitHub-hosted
CI builds and scans images on GitHub runners; it is not an in-cluster CI service.
Do not launch a second native Uvicorn, Streamlit or Ollama server, or Docker Desktop,
to run this installation.

## 1. Choose a resource mode

| Mode | What runs | When to use it |
| --- | --- | --- |
| Daily / light | Studio, API, previews and monitoring; models paused | Review, ZIP downloads, GitHub, releases, dashboards |
| AI on demand | Light mode plus one Ollama server/model | Custom generation or developer chat |
| Fully stopped | The NEXORA VM and its owned port forwards are stopped | Finished working; reclaim VM resources |

The VM has **6 vCPUs, 10 GiB RAM and a 60 GiB disk** (raised on 28 Nov 2026 from 2 vCPUs / 6 GiB:
with the 3B model loaded, 6 GiB left about 300 MB free and VM-wide out-of-memory kills hit Ollama).
Ollama has a **4 CPU / 6 GiB** limit (6 GiB absorbs a brief overlap of two 3B runners) and NEXORA sends `OLLAMA_NUM_THREAD=4`, with
one loaded model, one concurrent inference and one generation thread. Application
AI requests go to the Mac's Ollama by default (`host.lima.internal:11434`, forwarded by Lima to
the Mac's loopback; `brew services` keeps it running, upgrade with `brew upgrade ollama`) using
`qwen2.5-coder:7b` at a 16384-token context. The in-cluster Ollama described here is the
alternative runtime: an 8192-token context (4096 output tokens) and a 60-second model keep-alive,
pinned to stable 0.40.19.

**AppArmor profile.** In this VM (Ubuntu 26.04, AppArmor 5.0.2) container processes run
under the stacked label `<profile>//&unconfined` because `allowPrivilegeEscalation: false`
sets no_new_privs, and containerd's default profile does not accept that label as a signal
peer. Without a fix, Ollama cannot stop expired runners (each leaks about 2.5 GiB), the
validation runner cannot stop its server and subprocess timeouts cannot kill their child.
Ollama, the backend and validation Jobs therefore use the Localhost profile
`nexora-workload` (`kubernetes/platform/apparmor/nexora-workload`): containerd's default
rules plus signal/ptrace-read for the stacked label. Pod Security stays `restricted`.
`scripts/workspace_control.py start` loads it if missing; install it manually with
`scripts/apparmor_profile.sh`. Check for regressions inside the VM with
`sudo dmesg | grep 'apparmor="DENIED".*signal'`. A model can remain
loaded briefly after a call; **Pause local models** stops the server and releases
its process memory. Model files remain on the PVC. A container memory limit is a
ceiling, not a reservation, and macOS swap may remain allocated after memory is freed.
On a 16 GB Mac, quit Docker Desktop while the workspace runs: its VM can claim up to its
own memory limit (7.8 GiB here) on top of this 10 GiB VM. To resize the VM: stop the
workspace, run `limactl edit nexora-k8s --cpus 6 --memory 10`, then start it again.

Unused ablation fixture Deployments are scaled to zero. Do not run image builds,
model benchmarks, fault experiments and custom generation together on this Mac.
Increasing CPU/context/model size may improve some tasks but consumes more resources;
none of these settings guarantees an arbitrary app in 2–5 seconds.

## 2. Start the existing workspace

Open Terminal:

```sh
cd path/to/NEXORA-AI  # your checkout
.venv/bin/python -m scripts.workspace_control start
```

This starts the named VM if necessary, waits for the API/Studio and restores owned
loopback forwards. A fresh start uses light mode. Repeating `start` while the VM is
already running preserves its current model state. The helper touches only the
`nexora-k8s` VM and NEXORA-owned forwards, not unrelated Mac applications.

Open [NEXORA Studio](http://127.0.0.1:8501). Check status with:

```sh
.venv/bin/python -m scripts.workspace_control status
```

Existing prerequisites are `limactl`, `kubectl` and the repository's `.venv`.
If `.venv` or the named VM is missing, this is not a normal restart: recover the
existing environment or perform a deliberate fresh installation. Do not use the
legacy `scripts/setup.sh` to start native servers over this Kubernetes installation.
Do not run the one-time migration helper over a live workspace.

### Local addresses

| Service | Address |
| --- | --- |
| Studio | http://127.0.0.1:8501 |
| Backend health | http://127.0.0.1:18000/health |
| Backend API docs | http://127.0.0.1:18000/docs |
| Verified browser starter preview, project 15 | http://127.0.0.1:18081 |
| Earlier API preview, project 14 | http://127.0.0.1:18080 |
| Local Grafana | http://127.0.0.1:13000 |
| Prometheus targets | http://127.0.0.1:19090/targets |
| Ollama, when started | http://127.0.0.1:11435 |

These are local forwards, not public hosting addresses. A preview is distinct from
a merged, CI-tested and explicitly approved release. Existing previews contain
approved, validated source; starting the workspace does not approve a new release.

## 3. Unlock actions and use models only when needed

Expand **Workspace access** in the sidebar and enter the NEXORA workspace token.
Click **Check workspace access**; the verified actor and role should appear. This
is not your GitHub token, Grafana password or college account password.

An existing local operator can copy the live workspace token without printing it:

```sh
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora get secret nexora-settings \
  -o jsonpath='{.data.ADMIN_TOKEN}' | base64 --decode | pbcopy
```

Paste only into NEXORA's password field. Keep password visibility off and collapse
Workspace access before sharing a screenshot. See [Access guide](ACCESS_GUIDE.md)
for named roles and credential boundaries.

For AI, use **Create app → Start local models**, then **Refresh models** after the
server starts. Operator access is required for model power controls. Alternatively:

```sh
.venv/bin/python -m scripts.workspace_control models-on
```

Select one installed model. The three Qwen2.5-Coder sizes (0.5B, 1.5B, 3B) have
recorded microtask observations and hardware-fit explanations. Qwen3.5 2B is an
additional newer local evaluation choice; no best-model ranking or successful
full-stack benchmark is inferred from its availability. Larger weights and longer
contexts cost memory and CPU. In light mode, Instant starter works without a model.

### Code Llama 7B on the persistent Kubernetes volume

Restore the explicit 7B tag through the existing in-cluster Ollama server:

```sh
.venv/bin/python -m scripts.workspace_control models-on
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora exec deployment/ollama -- ollama pull codellama:7b
```

The model is stored on `nexora/ollama-models`, mounted at `/models` (model blobs at `/models/models`).
In **Create app**, click **Refresh models**, then choose `codellama:7b`.
Discovery uses the Ollama server's installed models; it does not need a host Ollama
installation or an application rebuild. The approximately 3.8 GB download is a
legacy code-generation/discussion option, not a newly measured quality ranking.
Its presence does not extend the earlier three-model experiment.

NEXORA reads Code Llama's metadata and caps its context at about 4,096 tokens with the default
`OLLAMA_KV_CACHE_MB=2048`; at 16,384 tokens its KV cache alone would need about 8 GB.

Downloading does not load the weights into memory. The light profile keeps the
Ollama container limited to 6 GiB inside a 10 GiB VM. A 7B inference session may
need more memory than that profile provides; if Ollama reports insufficient
memory, use a smaller installed model or intentionally provision a larger runtime
before inference. Do not repeatedly retry a memory-bound generation. Saved
weights survive model pauses and VM restarts.

After AI work, choose **Pause local models** in Create app or Workspace tools:

```sh
.venv/bin/python -m scripts.workspace_control models-off
```

The power endpoint refuses to pause while generation is queued/running/saving.
Finish or cancel it first. Cancellation prevents saving remaining results; pausing
Ollama then stops the remaining inference process. Downloaded model files survive.
A read-only developer assistant cannot approve or publish code.

## 4. Follow one project through the four connected stages

1. **Create app:** choose a profile, name, model and specific request. Browser mode
   supports HTML/CSS/JavaScript plus FastAPI; API profiles support Python/FastAPI.
   Other native/framework runtimes require another supported profile. Use concrete
   request/response examples. Review an AI plan or choose **Developer JSON** to
   write the scope directly. Check optional additions individually. Changed inputs
   require a new plan. Scope approval grants generation only.
2. **Generation:** keep the job URL to resume after refresh. It reports durable
   stages, not invented completion percentages. One bounded model-contract repair
   may run under the same scope. A correct-looking file is still a candidate.
   Instant starter explicitly returns an unchanged trusted template.
3. **Code review:** Source & validation, Developer assistant, Dead-code review and
   GitHub changes use the selected project. Inspect source and static tool results.
   Approve the exact source version, then authorize restricted Kubernetes tests,
   startup, JavaScript syntax, local asset and independent HTTP example checks.
   Download the full ZIP here or in Create app. You may stop with the ZIP.
4. **Dead code:** inspect candidates, graph coverage, unresolved references and
   limitations. No candidate does not prove no dead code exists. Review an exact
   removal diff before applying it. A changed project needs fresh review/runtime
   evidence. Named private-repository scans can publish an approved diff into a
   PR; they never merge automatically.
5. **Releases:** optionally publish approved, validated source to a review branch
   and PR. Review CI on GitHub and merge deliberately. Successful trusted main CI
   publishes the commit image; CD prepares an awaiting-approval delivery. Select
   its exact SHA and run preflight before approving deployment. A green PR CI run
   is not a production release, and a green CD preparation run is not deployment.
6. **Monitoring:** verify the selected workload and source/preview relationship.
   Use time trends, thresholds, active alerts, traces/log links and Grafana. Empty
   metrics mean unavailable/no matching samples, not zero latency or zero errors.
   Project preview metrics and platform-wide model/API metrics are labeled separately.

The browser starter's form sends a real POST `/api/greet` and displays its response.
It has passed a browser interaction and restricted runtime checks. This observation
is not a claim that every custom prompt produces a working full-stack app.

## 5. Private GitHub and CI/CD

Use **GitHub workspace** or **Code review → GitHub changes**. Connect the actual
private URL with the configured credential or a separately supplied PAT, load an
exact branch snapshot and inspect source. Proposed changes show before/after diffs
and require exact-hash approval. Stale base commits require a fresh proposal.
Changes go into a new branch and PR; there is no automatic default-branch merge.

For source/PR access, fine-grained PATs generally need the selected repository,
Contents read/write and Pull requests read/write; workflow reads need Actions read.
Organization approval/SSO may be required. Private GHCR pulls need package access
and the configured image-pull Secret, separate from merely reading source.
Never put tokens in a repository URL, prompt, source file, screenshot or Git commit.
The [access guide](ACCESS_GUIDE.md) explains permissions and where each credential belongs.

The implementation PR is [PR 1](https://github.com/thakuraastha/NEXORA-AI/pull/1).
Inspect the run for its current head, not an older successful SHA. The UI links
[CI](https://github.com/thakuraastha/NEXORA-AI/actions/workflows/ci.yml),
[CD](https://github.com/thakuraastha/NEXORA-AI/actions/workflows/deploy.yml),
source PRs and exact-image release evidence. This private repository uses explicit
local approval because required GitHub environment reviewers are plan-restricted.
Do not bypass a scanner or approval gate to turn a workflow green.

## 6. Grafana accounts and alerts

Local Grafana is the Kubernetes instance at port 13000. Your Grafana Cloud stack
is https://patientpumpkin3514.grafana.net, signed in through the BMU account
aastha.thakur.23cse@bmu.edu.in. The provisioned Prometheus datasource UID is
`grafanacloud-prom`, tenant `3800856`. Cloud sign-in and datasource presence have
been verified. Metrics ingestion is pending approval and installation of a
metrics-write-only access token; it is not yet a verified cloud monitoring feed.
Do not reuse the workspace token or GitHub PAT as a Grafana password.

Connecting a cloud dashboard link does not configure its Prometheus datasource or
ship local metrics. That requires the actual stack URL and an explicitly configured
datasource/remote-write connection. Keep the local dashboard until that connection
has been verified. No cloud connection or external alert notification is claimed
solely because an account exists.

Cloud assets are `monitoring/grafana/cloud-dashboard.json` (datasource UID
`grafanacloud-prom`) and `monitoring/prometheus/grafana-cloud.yaml`, which sends a
filtered set of series to `https://prometheus-prod-43-prod-ap-south-1.grafana.net/api/prom/push`
as tenant `3800856`. `deploy/gcp/deploy_on_vm.sh` enables it only when the Secret
Manager secret `nexora-grafana-cloud-token` exists: it writes the token to the
Kubernetes Secret `monitoring/nexora-grafana-cloud` on stdin and adds the values
file to the monitoring install. Without the secret the deploy is unchanged.

Create a metrics-write token on the stack's Prometheus page, then store it (the
token is typed at a hidden prompt and never echoed) and let the VM read it:

```sh
read -rs GC_TOKEN && printf %s "$GC_TOKEN" | gcloud secrets create nexora-grafana-cloud-token \
  --replication-policy automatic --data-file - --project gen-lang-client-0103573973; unset GC_TOKEN
gcloud secrets add-iam-policy-binding nexora-grafana-cloud-token --project gen-lang-client-0103573973 \
  --member serviceAccount:nexora-vm@gen-lang-client-0103573973.iam.gserviceaccount.com \
  --role roles/secretmanager.secretAccessor
```

To rotate, add a new version with `gcloud secrets versions add nexora-grafana-cloud-token
--data-file -` the same way and redeploy. Token expiry stops ingestion.
Verify fresh NEXORA samples in Cloud Explore before changing the application
Grafana link or pausing local Grafana. Keep Prometheus and Alertmanager running.
The filter sends NEXORA application/namespace metrics, node memory/disk,
up and alerts; it excludes prompts, source files and application logs.

Alertmanager runs locally; external notification delivery still needs a receiver
and a test. Watchdog is intentionally firing as a monitoring heartbeat. Deliberately
paused workloads are not unhealthy production releases. Controlled rejection Jobs
in `nexora-validation` may appear in cluster-wide Job alerts; check namespace,
expected fixture outcome and saved evidence before treating one as a production
incident. Never hide a real failed release or failed recovery.

## 7. Troubleshooting by symptom

| Symptom | Check and fix |
| --- | --- |
| Studio cannot be reached | Run `workspace_control status`, then `workspace_control start`. Check `http://127.0.0.1:18000/health` and `data/runtime/k8s-frontend.log`. |
| A page loses its backend after an update | Run `python -m scripts.kubernetes_runtime start` again. It replaces owned dead forwards; do not kill unrelated processes occupying a port. |
| Local port is occupied | Inspect `lsof -nP -iTCP:8501 -sTCP:LISTEN` (or the affected port). Stop the old NEXORA process only if you recognize it. Do not start a duplicate native service. |
| Models say paused | Normal light mode. Use Start local models, then Refresh models. |
| Generation or chat is slow | Use one small model, one job, compact scope and concrete examples. Avoid simultaneous builds/benchmarks. Monitor actual timing; 2–5 seconds is not guaranteed for custom inference. |
| Model pod restarts / OOMKilled | Inspect pod events and `kubectl top pods -n nexora`. Pause models, select a smaller one and keep context bounded. Do not delete the model PVC to resolve RAM pressure. |
| Model contract needs revision | Read the specific source/route/dependency error. Correct scope or retry with a better-fitting model. One repair is bounded; unsafe/incomplete artifacts cannot be approved. |
| A job is recoverable (interrupted) | The server restarted during inference; nothing was saved. Retry it from Create app (at most twice) or submit a new plan; no automatic replay is assumed. |
| Static checks unavailable | Refresh review. Ruff uses `--no-cache` on the read-only image. Verify tool presence inside the backend image; rebuild through the source/image process rather than installing packages into a running pod. |
| Workspace action returns 401/403 | Enter the live workspace token, Check workspace access, and confirm role. Operator is needed for power, release, recovery and backup controls. |
| Private GitHub returns 404/403 | Verify owner/repo, selected repositories, token expiry, Contents/PR/Actions permissions, organization approval and SSO. A URL alone grants no access. |
| A proposed GitHub diff is stale | Reload the branch snapshot, inspect the new exact base and create a new proposal. Do not approve an old diff for a changed branch. |
| CI is green but no delivery exists | PR runs do not publish main images. Merge deliberately, inspect the trusted main CI and CD run, then refresh Releases. |
| ImagePullBackOff | Read pod events. Check the exact image/tag, manifest availability, private GHCR package permissions and imagePullSecrets. Manifest access alone does not prove the node can pull. |
| Pending / unschedulable pod | Check node memory/disk/CPU headroom and events. Pause models and experiments before adding replicas. Do not lower readiness/security gates to force a rollout. |
| Metrics are unavailable | Check Prometheus targets, the selected project/workload and service monitor. Backend metrics are scraped directly; the old host Pushgateway bridge is not required. |
| Local Grafana works but cloud is empty | Verify the actual Grafana stack and its datasource. An email/login does not automatically connect this cluster's metrics. |
| A release was interrupted | The release request is `recoverable` after the restart and its Idempotency-Key replays 409. Refresh history and use Releases → Reconcile actual cluster result. It verifies exact image/health and does not repeat a mutation; release again with a new request if needed. |
| A stale Lease blocks release | Use Recovery → inspect operation lock. Reconcile the matching lock identity and expected healthy image; do not blindly delete Leases. |
| Mac feels overloaded | Cancel your active AI test, pause models, close unused preview tabs and stop NEXORA completely when finished. Do not run fault/benchmark suites during normal use. |

Useful read-only diagnostics:

```sh
kubectl --kubeconfig=data/k3s-kubeconfig get nodes
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora get deployments,pods
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora get events --sort-by=.metadata.creationTimestamp
kubectl --kubeconfig=data/k3s-kubeconfig top pods -A
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora logs deployment/nexora-backend --tail=60
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora logs deployment/nexora-frontend --tail=40
```

Inspect logs locally; review and redact them before sharing. Do not print Kubernetes
Secrets, kubeconfig credentials or `.env` files as a troubleshooting shortcut.

## 8. Backup and safe restore

**On the Google Cloud VM (the supported deployment)** backups and restores do not
follow this section:

- **Backup:** `deploy/gcp/backup.sh` runs every night at 01:30 IST
  (`nexora-backup.timer`). It takes a verified online SQLite snapshot through the
  backend, archives the Chroma vector store, uploads both with `backup.json` to the
  `gen-lang-client-0103573973-nexora-backups` bucket, downloads the SQLite copy again,
  checks its SHA-256 and integrity and restores it to a scratch file. It reports
  `"backup":"verified"` only after that check. It does not cover Kubernetes Secrets,
  model weights, Prometheus history or the cluster itself
  ([runbook section 7](TERRAFORM_RECOVERY_RUNBOOK.md#7-not-covered)).
- **Restore:** follow
  [TERRAFORM_RECOVERY_RUNBOOK.md section 5.3](TERRAFORM_RECOVERY_RUNBOOK.md#53-restore-the-database-and-vector-store-into-the-new-cluster-never-run-live).
  It restores to `/app/data/nexora.db`, the path in the `nexora-settings`
  ConfigMap, and **never overrides `DATABASE_URL`**: the deploy's active-generation
  check reads the default path. That in-cluster restore has never been carried out
  live; only the nightly scratch-file restore test runs.

The rest of this section is for the **local Lima workspace** only.

**Backup:** Workspace tools → Create verified database backup → Prepare backup
download. Retain the reported SHA-256 with the private backup. It includes SQLite
source, reviews, jobs and deployment/audit history. This manual backup does not
include Kubernetes Secrets, model weights, Chroma vectors or the entire cluster
(the VM's nightly backup above does include Chroma). Keep credential backups
separately under your private operator policy.

**Restore is maintenance, not a normal restart.** Never overwrite the live database.
First validate the chosen backup and restore to a NEW local file:

```sh
.venv/bin/python -m scripts.restore_backup /absolute/path/backup.sqlite \
  /absolute/path/nexora-restored.db --sha256 REPLACE_WITH_RECORDED_SHA256
```

For the local Lima workspace, restoring only a host `data/nexora.db` does
not update the PVC. An operator must (the `DATABASE_URL` override below is for
the local workspace only; never use it on the VM):

1. Keep the current PVC and its database/WAL/SHM files intact; stop the backend
   writer with `kubectl --kubeconfig=data/k3s-kubeconfig -n nexora scale deployment/nexora-backend --replicas=0`.
2. Mount the existing `nexora-data` PVC in a temporary maintenance Pod using the
   current pinned platform image, no service-account token and the same data-file
   UID as the platform. Copy the verified restored file to a **new** PVC filename,
   for example `/app/data/nexora-restored-20261125.db`. Do not delete or replace the
   existing database or PVC.
3. Point the backend to that new file:
   `kubectl --kubeconfig=data/k3s-kubeconfig -n nexora set env deployment/nexora-backend DATABASE_URL=sqlite:////app/data/nexora-restored-20261125.db`.
4. Remove the temporary maintenance Pod (retain the PVC), scale the backend to one
   replica, wait for rollout, restore forwards and verify project/source/history.
   Reconcile interrupted releases explicitly. Do not auto-replay cluster changes.
5. Retain the old database until verification is complete. To return to the original
   ConfigMap database URL, remove the explicit Deployment override with
   `kubectl --kubeconfig=data/k3s-kubeconfig -n nexora set env deployment/nexora-backend DATABASE_URL-`, then restart/verify the one backend replica.

Example maintenance Pod for this installation (UID 10001), after step 1 and after
all backend pods have stopped. These are restore instructions, not commands to run
as part of normal startup:

```sh
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora wait --for=delete pod \
  -l app=nexora-backend --timeout=90s
PLATFORM_IMAGE=$(kubectl --kubeconfig=data/k3s-kubeconfig -n nexora get deployment nexora-backend -o jsonpath='{.spec.template.spec.containers[0].image}')
cat > data/restore-maintenance.yaml <<YAML
apiVersion: v1
kind: Pod
metadata: {name: restore-workspace, namespace: nexora}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext: {runAsNonRoot: true, runAsUser: 10001, runAsGroup: 10001, fsGroup: 10001}
  containers:
  - name: maintenance
    image: ${PLATFORM_IMAGE}
    imagePullPolicy: IfNotPresent
    command: [python, -c, "from time import sleep; sleep(1800)"]
    securityContext:
      allowPrivilegeEscalation: false
      readOnlyRootFilesystem: true
      capabilities: {drop: [ALL]}
    resources: {requests: {cpu: 10m, memory: 32Mi}, limits: {cpu: 100m, memory: 128Mi}}
    volumeMounts: [{name: data, mountPath: /app/data}]
  volumes: [{name: data, persistentVolumeClaim: {claimName: nexora-data}}]
YAML
kubectl --kubeconfig=data/k3s-kubeconfig apply -f data/restore-maintenance.yaml
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora wait --for=condition=Ready pod/restore-workspace --timeout=90s
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora cp /absolute/path/nexora-restored.db \
  restore-workspace:/app/data/nexora-restored-20261125.db
```

Use a new destination filename that does not already exist. Then perform steps 3–4:

```sh
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora set env deployment/nexora-backend DATABASE_URL=sqlite:////app/data/nexora-restored-20261125.db
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora delete pod restore-workspace
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora scale deployment/nexora-backend --replicas=1
kubectl --kubeconfig=data/k3s-kubeconfig -n nexora rollout status deployment/nexora-backend --timeout=120s
.venv/bin/python -m scripts.kubernetes_runtime start
```

The maintenance copy is intentionally an operator procedure; select the actual
backup and inspect the PVC before performing it. `python -m scripts.restore_backup`
refuses an existing destination and checks SHA-256 plus SQLite integrity.

## 9. Stop everything when finished

```sh
cd path/to/NEXORA-AI  # your checkout
.venv/bin/python -m scripts.workspace_control models-off
.venv/bin/python -m scripts.workspace_control stop
```

If a generation is still active, cancel it first. `stop` shuts down the VM and can
interrupt work, so save/download current results before using it. It preserves
persistent volumes and repository files. The Studio will be unreachable until the
next `start`; this is expected. Never use `limactl delete`, delete PVCs, or rerun
migration as a way to stop the application.

## 10. Development and evidence checks

Use lightweight checks during editing; use CI for the complete suite while keeping
this Mac light. Targeted local checks can run at lower priority with `nice -n 10`.
The real restricted Kubernetes runtime suite is `tests/test_artifact_runtime.py`
with `VALIDATION_KUBECONFIG` and the pinned `VALIDATION_IMAGE`. It includes intentional
rejection fixtures, so successful testing can create failed validation Jobs.
Do not run ablations or `measure_rollout_trials.py` casually: they inject faults
into the dedicated experiment namespace and are separate from daily operation.

Read [technical guide](NEXORA_TECHNICAL_GUIDE.md) for architecture and reasons,
[observed results](OBSERVED_RESULTS.md) for denominators and measurement limits,
and [Kubernetes verification](KUBERNETES_VERIFICATION.md) for the earlier experiment
configuration. The 24 November experiments used 4 CPUs/8 GiB; today's lighter
2 CPU/6 GiB profile is a different operating configuration, not a rerun of those results.
