> Historical setup snapshot. Use the root README and current run guide.

# NEXORA AI
**AI-Powered Cloud-Native Development, Deployment & Monitoring Platform**  
Build Smarter. Deploy Faster. Recover Intelligently.

An intermediate-level academic modular monolith: a Streamlit dashboard calls a FastAPI backend that stores projects and operational records in SQLite. Generate, review, publish, test, deploy, monitor, diagnose and recover using real integrations.

## Current verified runtime

As of 24 November 2026, the active installation runs NEXORA, Ollama, generated-code
validation and monitoring in **K3s with containerd**, using Lima on this Mac. Start
loopback access with `.venv/bin/python -m scripts.kubernetes_runtime start` and open
http://127.0.0.1:8501. See [observed verification and recovery](docs/KUBERNETES_VERIFICATION.md)
for Table V, actual model results and runtime boundaries. Older Compose/Minikube
sections below describe alternative historical setups, not the active installation.

## Problem and objectives
Developers often inspect generation, source quality, CI, cluster health and failure logs in separate tools. NEXORA AI connects these steps while keeping human review and deterministic deployment decisions explicit. Its goal is an understandable, reproducible local DevOps demonstration, without paid cloud services.

## Features and stack
- Three FastAPI templates: Hello World, Task Manager and Notes. LangChain + Ollama customizes application source and tests; trusted infrastructure stays outside LLM control.
- Nonexecuting AST analysis, Ruff and Bandit reports, exact-content approval, review-branch publishing and pull requests through the GitHub REST API.
- GitHub Actions checks, Docker build, Trivy scan, main-only GHCR publication and CD preparation with explicit local deployment approval.
- Official Kubernetes SDK reads, namespace RBAC, a cluster Lease for serialized mutations, readiness verification, previous-template restoration and SQLite recovery events.
- Prometheus instrumentation, Helm kube-prometheus-stack integration and a provisioned Grafana dashboard.
- Sentence Transformers + ChromaDB + LangChain retrieval, secret redaction, grounded Ollama diagnosis, reviewed file diffs and stale-patch rejection.
- Pydantic validation, SQLAlchemy/SQLite and Pytest. Python 3.13 is the verified local interpreter. Exact direct dependency versions are in component requirements; `requirements.lock` captures the resolved development environment.

## Architecture
```mermaid
flowchart TD
    UI[Streamlit] --> API[FastAPI modular monolith]
    API --> DB[(SQLite)]
    API --> GEN[LangChain + Ollama]
    GEN --> REVIEW[AST + human approval]
    REVIEW --> PR[GitHub review branch and PR]
    PR --> CI[Hosted CI: test, lint, scan, build]
    CI --> REG[GHCR immutable SHA tag]
    REG --> CD[CD preparation + local approval]
    CD --> K8S[Minikube deployment and readiness probes]
    K8S --> PROM[Prometheus and Grafana]
    K8S --> FAIL[Failed new rollout]
    FAIL --> RESTORE[Restore previous healthy template and verify]
    FAIL --> RAG[Redacted log + Chroma runbooks + Ollama]
    RAG --> PATCH[Reviewed diff, approval, PR and CI]
```
The LLM never makes health decisions. Generated source is stored as text and is never imported or executed by the backend. Only trusted scripts and static analyzers run locally.

## Folder map
`frontend/pages/` contains eight API-backed pages; `backend/api/` owns endpoints; `backend/services/` owns integrations; `backend/core/` owns database/config/security; `backend/models/` contains six tables; `backend/schemas/` validates requests. `templates/` holds three app templates. `rag/` indexes `knowledge_base/`. `kubernetes/`, `monitoring/`, `scripts/`, `tests/` and `.github/workflows/` contain deployment assets and verification.

## Prerequisites
Python 3.13, Git, a working Docker engine, Ollama with sufficient RAM for codellama, and internet access for Python dependencies and the initial embedding model download. Full deployment additionally needs kubectl, Minikube, Helm, a GitHub repository, GHCR access, and local administrator approval.

macOS (Homebrew already installed):
```bash
brew install python@3.13 git ollama kubectl minikube helm
brew install --cask docker
open -a Docker
ollama serve   # separate terminal; skip if already running
ollama pull codellama:latest
```
Linux: see [the Ubuntu setup commands](docs/LINUX_SETUP.md), including a uv-managed Python option when system Python 3.13 is unavailable. Alternatively install Python 3.13 using your distribution's supported package source (including its venv package). Install Docker Engine from Docker's distribution-specific instructions, kubectl/Minikube from the Kubernetes projects and Helm from its supported package repository. For Ubuntu with Python 3.13 available:
```bash
sudo apt-get update
sudo apt-get install -y python3.13 python3.13-venv git curl
sudo systemctl enable --now docker   # after installing Docker Engine
ollama serve                        # after installing Ollama, separate terminal
ollama pull codellama:latest
```
Do not run a self-hosted runner as root. Docker access itself grants powerful host access; dedicate the runner machine/VM to this project. Exact infrastructure versions should be recorded after installing on your OS; this repository does not silently install privileged host services.

## Local development
```bash
cd /Users/aasthathakur/classwork/NEXORA-AI   # use your checkout path on Linux
bash scripts/setup.sh
source .venv/bin/activate
uvicorn backend.main:app --host 127.0.0.1 --port 8000
# another terminal from repository root:
.venv/bin/streamlit run frontend/app.py --server.address 127.0.0.1 --server.port 8501
```
Open [Dashboard](http://127.0.0.1:8501) and [API docs](http://127.0.0.1:8000/docs). `setup.sh` creates `.env` with a random `ADMIN_TOKEN` if `.env` does not exist. Read it locally and enter the token in Streamlit's sidebar. Keep `.env` private. Existing `.env` files are preserved. In the provided workspace the development virtualenv is already installed.

The schema is initialized idempotently with `Base.metadata.create_all()` at startup, or `python -c 'from backend.core.database import initialize; initialize()'`. This initial schema has no automatic upgrade migration: back up `data/nexora.db` before model changes, then add a proper migration or explicitly recreate only disposable development data.

## Environment variables
Copy `.env.example` to `.env` (or use setup). All settings are read from repository-root `.env`.

| Variable | Purpose |
|---|---|
| `ADMIN_TOKEN` | Single-user bearer token for approval, publishing, dispatch, patch staging and cluster mutations |
| `GITHUB_AUTH_MODE` | `token` by default; explicit `cli` uses the local authenticated GitHub CLI |
| `GITHUB_TOKEN` | Fine-grained token with repository contents write, pull requests write, actions read/write; workflow permission if publishing workflow files |
| `GITHUB_REPOSITORY` | Existing initialized `owner/repository` with a `main` branch |
| `OLLAMA_URL`, `OLLAMA_MODEL` | Default local Ollama and `codellama:latest` |
| `GENERATION_MODE` | `llm` by default; explicit `template` mode returns trusted templates and labels its output |
| `EMBEDDING_MODEL`, `CHROMA_PATH` | Sentence Transformers model and local vector storage |
| `DATABASE_URL` | Defaults to repository `data/nexora.db` |
| `KUBE_NAMESPACE` | `nexora` |
| `KUBE_READ_CONFIG` | Explicit read-only dashboard kubeconfig; `KUBECONFIG` remains a compatibility fallback |
| `KUBE_WRITE_CONFIG` | Separately authorized deployer kubeconfig; required for mutations |
| `PROMETHEUS_URL` | Default `http://localhost:9090` |
| `GRAFANA_URL` | Default `http://localhost:3000/d/nexora/nexora-ai` |
| `ROLLOUT_TIMEOUT` | Readiness verification deadline, default 120 seconds |
| `BACKEND_URL` | Streamlit process environment; default `http://127.0.0.1:8000` |

The prototype token is local single-user authorization, not production authentication. Bind administration to localhost. Do not expose the API or dashboard publicly. Read endpoints are intentionally local and unauthenticated.

## Generation and code review
Create app → Code review → Releases → Monitoring share the selected project and version. Review and approve the requested scope and any optional additions before model generation. Code review includes dead-code suggestions, source inspection, a source-grounded developer assistant, complete ZIP downloads, and explicit source approval. Isolated tests, live startup checks and approved HTTP response examples must pass for the exact source hash before GitHub publication. Changing source invalidates earlier approval and test evidence. No generated code runs as part of generation. See [the connected workflow guide](docs/CONNECTED_WORKFLOW.md) for the full flow, latency limits and recovery behavior.

Task/Notes templates intentionally use process memory. Run one replica for a consistent demonstration; records reset on restart. This limitation is shown in each generated README. Add a database before scaling CRUD instances. The Hello World template can be scaled independently.

To run trusted template tests in a resource-limited container:
```bash
docker build -t nexora-test-runner:local -f scripts/test-runner.Dockerfile .
bash scripts/test_generated.sh templates/fastapi-tasks
```
Only test reviewed generated code on a dedicated disposable Docker host. The runner disables networking, mounts source read-only, drops capabilities and limits RAM, CPU and processes. Do not mount the host Docker socket into applications. CI uses disposable GitHub-hosted workers for build/test; self-hosted CD never receives untrusted PR jobs.

## NEXORA Studio interface

The sidebar groups pages into Workspace, Delivery, and Insights. Home provides a clear entry point; Projects shows saved project cards. Workspace access in the sidebar contains the local admin token and connection information. Protected approval and deployment controls remain locked until the token is entered.

**Create app** offers starter ideas, a friendly template selector, generation progress, a file preview selector and file download. **Generation model** lists installed local Ollama completion models using the backend `GET /api/models` catalog. Embedding-only models and models reporting a remote host are excluded. Refresh models after installing another model in Ollama. An empty/offline catalog leaves saved-source review available and explains how to reconnect. Hosted providers are not enabled, as selected by the user.

`POST /api/generate` accepts an optional `model` name. Explicit choices must match the backend's current local model catalog and apply only to that request; they never overwrite the workspace default. The response includes `provider` and `model_used`. Model generation requires a matching `plan_id` from `POST /api/generation-plans` and `scope_approved=true`; optional additions require their stored IDs. The durable UI uses `/api/generation-jobs`. Unchanged trusted starter mode has a separate fast path and does not claim custom prompt implementation.

## Link your GitHub account
Each NEXORA user can link their own GitHub account instead of sharing the workspace `GITHUB_TOKEN`. Open **GitHub workspace** (or the sidebar link **Connect your GitHub account**), enter the workspace token, then paste a GitHub personal access token: fine-grained with Contents and Pull requests read/write (add Workflows to publish CI files), or classic with the `repo` scope. NEXORA verifies it with `GET /user`, shows `Connected as @login` with a profile link, and lets you:

- **Load my repositories**, pick one and **Connect this repository**. It then appears under *Connected repository* and can be bound to a generated project's source PR.
- **Create a new GitHub repository**. It is created with `auto_init`, so `main` exists immediately, and is connected automatically.
- **Disconnect GitHub account**. This deletes the stored token. Repositories connected through it stay listed and work again after you relink.

The token is never stored in SQLite or returned by the API. Inside Kubernetes it is stored in the `nexora-github-connections` Secret. In a plain local `uvicorn` run it is stored in `data/github-credentials.json` with mode 0600 (override with `GITHUB_CREDENTIALS_FILE`), the same trust level as `.env`. Accounts and repository connections are private to the user who created them; operators can see all connections. API: `GET/POST/DELETE /api/github/account`, `GET/POST /api/github/account/repositories`, `POST /api/github/account/repositories/connect`.

### Working on a connected repository
Pick a connected repository and click **Load repository snapshot**. This pins an exact commit. Three tabs then cover the developer workflow; nothing reaches GitHub until you approve an exact diff.

- **Understand code.** **Show file outline** lists classes, functions and methods with line ranges, signatures, FastAPI routes, docstrings and the calls each one makes. It needs no model; Python is parsed with `ast` and never imported or executed, and other languages are scanned for definition keywords. **Ask local AI about this file** answers a question about the file using its source and outline. The answer is read-only, and long files are truncated with a notice.
- **Make changes.** Edit, add or delete files (the AI suggestion helper is available while editing). Every staged change becomes one proposal. **Prepare exact diff for review** shows added, modified and deleted counts plus the unified diff. Approval creates a new branch and pull request; it never merges. The backend rejects deleting missing files, adding over a directory, Python that does not compile, `.env` and `.github/workflows/` files, and added credentials.
- **Dead code.** The dead-code review opens with this repository preselected. You scan it, confirm candidates, and get a deterministic removal patch, which is checked by syntax, ruff, format and bandit. An approved patch is published as a pull request. Scans can only use repository connections you can see.

API: `GET /api/repositories/connections/{id}/outline`, `POST …/explain`, and `POST …/changes`, where in `files` a `null` value deletes a path.

## GitHub CI/CD configuration
1. Create/choose an initialized repository with default branch `main`. In the platform repository, publishing adds app files under `generated_projects/<name>/` and a reviewed `.nexora/project.json` selector; platform source and workflows are preserved. In a standalone initialized app repository, publishing adds app files and trusted infrastructure at its root.
2. Set `GITHUB_REPOSITORY` and a suitably scoped `GITHUB_TOKEN` in `.env`. Restart the backend after changes. Alternatively set `GITHUB_AUTH_MODE=cli` to explicitly use the existing `gh auth login` session; no credential is copied to source files. This workspace is configured in CLI mode for `thakuraastha/NEXORA-AI`. Docker images should use a scoped token instead because the GitHub CLI is not installed in the backend image.
3. Publish validated, approved source from Code review. Use a unique review branch name. The API creates blobs/tree/commit, a new branch and a pull request. It never merges automatically. Opening a PR with a personal token triggers CI.
4. Protect `main`: require passing `NEXORA CI` and a reviewer. Workflows pin checkout/setup-python actions to commit SHAs. Review and update those pins deliberately.
5. CI executes AST → Ruff → Pytest → Bandit → Docker build → resource-limited container health check → Trivy HIGH/CRITICAL scan → publish. A failing command stops the job. Trivy ignores unfixed vulnerabilities; this is an explicit academic policy, not a claim of zero vulnerabilities.
6. CI uses a minimal pinned `requirements-ci.txt` in the platform repository; embedding/model tests are separately opted in. Both amd64 and arm64 images are built, health-checked and scanned, then combined into a SHA-tagged manifest for Linux and Apple Silicon Minikube. Only a trusted `push` to `main` publishes `ghcr.io/owner/repository:<40-character-sha>`. Manual dispatch verifies but does not publish. PRs cannot publish or prepare a local deployment.
7. Set GHCR visibility to public for the simple cluster demo, or provision an `imagePullSecret` with a restricted read-packages credential outside generated source.
8. **Private-repository CD uses explicit local approval.** GitHub's hosted CD workflow verifies successful CI from this repository, a push to main, the exact SHA and trusted workflow path. It creates a `minikube-local` deployment request with state `pending`. A successful CD preparation job means delivery is ready for approval, not that Kubernetes has changed. This free mode replaces the original paid protected-environment/self-hosted-runner design at the user's request.
9. Keep the backend on localhost with its existing private `ADMIN_TOKEN`, GitHub credentials and restricted `KUBE_WRITE_CONFIG`. No local admin token, kubeconfig, inbound tunnel or self-hosted runner is supplied to GitHub Actions. Keep GHCR private using the existing read-packages pull secret.
10. Open **CI CD → Local delivery approval**, refresh requests, inspect the full tested image and CI link, enter the local admin token and check approval for that exact delivery. **Approve and deploy locally** revalidates both successful CI and CD preparation, repository, branch, events and SHA. The API records a durable approval receipt, performs the release under the Kubernetes Lease, verifies rollout and attempts recovery on failure. GitHub deployment state becomes `success` only after actual readiness verification; failed releases remain failures even after successful recovery. Approvals are per request/SHA, never automatic. Repeated attempts are rejected, including after server restarts or GitHub-reporting failures. Inspect local history for a stuck `in_progress`/`operation_error` receipt; do not blindly retry it.

The read-only delivery list shows the latest 20 requests. GitHub delivery state and local operation state are shown separately so network/reporting failures remain visible. Older `approval-policy` workflow failures are historical and stay in the run list. The standalone `scripts/release.py` is a CLI fallback and does not write platform SQLite history; use local approval/API mode for the complete demonstration.

Root-repository CI tests the platform and builds/tests the selected reviewed generated app, or the trusted Task Manager sample before any generated app is merged. Standalone generated-app repositories test and build their root app. The platform's own Docker image is built using the root Dockerfile/Compose. Runtime images remove pip and ensurepip after installing dependencies, so package installation is a build-time operation and vulnerable unused vendored installer libraries do not ship.

## Docker application packaging
```bash
cp .env.example .env   # only if you have not configured it already
# Set ADMIN_TOKEN and other required integration settings in .env
docker info
docker compose build
docker compose up -d
curl --fail http://127.0.0.1:8000/health
docker compose logs --tail=100
```
Compose binds both services to localhost and does not mount the Docker socket. Ollama uses `host.docker.internal` (host-gateway on Linux). Cluster integration from Compose additionally requires explicit read-only kubeconfig mounts and reachable certificate/server paths; local Python processes are simpler for Minikube. Models/downloads require storage and RAM; the full backend image includes ML dependencies and is larger than generated sample images.

## Minikube bootstrap
```bash
minikube start --driver=docker --cpus=4 --memory=6144
kubectl apply -f kubernetes/namespace.yaml
kubectl apply -f kubernetes/rbac.yaml
# Bootstrap a trusted sample, before exercising failed-release recovery:
docker build -t nexora-bootstrap:local templates/fastapi-tasks
minikube image load nexora-bootstrap:local
kubectl apply -f kubernetes/deployment.yaml -f kubernetes/service.yaml
bash scripts/verify_rollout.sh nexora-app nexora
kubectl -n nexora port-forward service/nexora-app 8080:8000
curl --fail http://127.0.0.1:8080/health
```
The deployment has one CRUD replica, restricted pod settings, readiness/liveness probes, CPU/memory limits and revision history. Bootstrap resources require a cluster administrator; ongoing dashboard/deployment credentials are scoped.

Generate expiring read-only and deployer kubeconfigs from your Minikube administrator context:
```bash
bash scripts/kubeconfigs.sh
# Set absolute paths printed by the script as KUBE_READ_CONFIG and KUBE_WRITE_CONFIG in .env
# Restart backend; tokens default to 24-hour expiration and need regeneration.
```
Do not give the ordinary dashboard Minikube's administrator config. The deployer role can mutate only `nexora-app` and manage the operation Lease. Dashboard credentials cannot deploy/rollback. A process crash can leave the Lease behind: inspect active operations before an administrator runs `kubectl -n nexora delete lease nexora-operation-lock`. No operation steals a potentially active lock.

## Prometheus and Grafana
```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
helm upgrade --install nexora-monitoring prometheus-community/kube-prometheus-stack \
  --version CHART_VERSION_FROM_INFRASTRUCTURE_FILE \
  --namespace monitoring --create-namespace -f monitoring/prometheus/values.yaml
kubectl apply -f kubernetes/monitoring/servicemonitor.yaml
kubectl apply -f kubernetes/monitoring/dashboard.yaml
kubectl -n monitoring port-forward service/nexora-monitoring-kube-pro-prometheus 9090:9090
# separate terminal:
kubectl -n monitoring port-forward service/nexora-monitoring-grafana 3000:80
# retrieve Grafana's generated administrator password locally:
kubectl -n monitoring get secret nexora-monitoring-grafana -o jsonpath='{.data.admin-password}' | base64 --decode
```
The exact chart pin is stored in `monitoring/CHART_VERSION`; use `--version "$(cat monitoring/CHART_VERSION)"` instead of the explanatory marker above. First Helm installation requires network access and sufficient cluster memory. Verify resource names with `kubectl -n monitoring get services` if upstream chart naming changes.

Open Grafana and the provisioned **NEXORA AI — Kubernetes & Application Monitoring** dashboard. Generate requests through the app's port-forward and inspect `/metrics/`. Select the actual Prometheus data source if needed. CPU, memory, ready pods, restarts, requests, error rate, latency and deployment availability are real queries. Empty time series are displayed as missing data, not zeros. The Monitoring page records the last successful retrieval time and visibly labels stale results after errors.

## RAG ingestion and AI diagnostics
```bash
source .venv/bin/activate
python -m rag.ingest
pytest -q -m integration tests/test_rag.py
```
The first ingestion downloads `sentence-transformers/all-MiniLM-L6-v2`. The index contains section-sized documents from five Markdown runbooks; deterministic IDs make re-ingestion idempotent. Chroma persists in `data/chroma`. Changing embedding models requires rebuilding a fresh collection/directory. Downloaded model revisions and Ollama model digests should be recorded for exact model-output reproducibility; inference itself is not a deterministic test oracle.

Submit an error log on AI Diagnostics. Secrets are redacted before embeddings and model invocation. Logs and retrieved documents are untrusted data. Responses must contain tentative causes, exact-log evidence, checks, actions, uncertainty and server-attached runbook sources. Responses with invented evidence are rejected. Sources demonstrate retrieved context, not proof that a possible cause is confirmed.

Select an existing project/file to request a fix. Only app source, tests, requirements and README are editable. Review the before/after diff; authorize staging, then reload the project in the generator, review/approve its new hash and publish a unique review branch. Staging never modifies deployed files. Python patches must parse, stale before-text is rejected, and no proposal can modify Docker, CI or Kubernetes infrastructure.

## API
OpenAPI is at `/docs`. Core routes:

| Method | Route | Purpose |
|---|---|---|
| GET | `/health` | Backend availability |
| POST / GET | `/api/projects` | Create/list projects |
| GET | `/api/projects/{id}` | Project source and review hash |
| PATCH / DELETE | `/api/projects/{id}` | Authorized metadata edit/deletion, preserving unlinked history |
| POST | `/api/generate` | LLM or explicitly labeled template generation |
| POST | `/api/analyze` | Nonexecuting AST + Ruff/Bandit review |
| POST | `/api/projects/{id}/approve` | Authorize reviewed content hash |
| POST | `/api/projects/{id}/publish` | Review branch and PR |
| GET | `/api/pipelines` | Actual GitHub runs |
| POST | `/api/pipelines/trigger` | Request CI dispatch |
| GET | `/api/pipelines/{id}` | Actual jobs and run metadata |
| GET | `/api/deployments` | Live Kubernetes deployments |
| GET | `/api/deployments/{name}` | Replica/condition/image summary |
| GET | `/api/deployments/{name}/pods` | Pod/container/restart information |
| POST | `/api/deployments/{name}/release` | Authorized tested-image rollout and recovery |
| POST | `/api/deployments/{name}/rollback` | Explicit manual restoration |
| GET | `/api/deployment-history`, `/api/rollback-history` | SQLite events |
| GET | `/api/monitoring` | Prometheus queries and Grafana link |
| POST | `/api/diagnose` | Grounded RAG response |
| POST | `/api/fixes/suggest` | Reviewed single-file diff |
| POST | `/api/fixes/{id}/apply` | Authorized project staging only |

Missing credentials/connectivity return 503; unavailable upstream requests return 502; invalid inputs return 422; stale approvals/conflicts return 409. An accepted workflow dispatch never means a workflow succeeded.

## Tests and verification
```bash
source .venv/bin/activate
pip check
ruff check .
python scripts/ast_check.py
bandit -q -r backend rag scripts -lll
pytest -q -m 'not integration'
# External tests are opt-in; never infer their results from unit tests:
pytest -q -m integration tests/test_rag.py
NEXORA_DOCKER_TEST=1 pytest -q -m integration tests/test_integration.py -k container
NEXORA_KUBE_TEST=1 pytest -q -m integration tests/test_integration.py -k cluster
NEXORA_GITHUB_TEST=1 pytest -q -m integration tests/test_integration.py -k github
```
Unit tests mock integrations and exercise validation, syntax/rules, rejected infrastructure changes, grounded evidence, failure exit behavior, deployment status parsing, release failure/restoration and recovery failure. The marked Docker test builds and verifies a real container. The marked Kubernetes test queries real readiness. See `VERIFICATION.md` for results actually executed in this workspace.

## Troubleshooting
- Backend offline: start Uvicorn from the repository root and check `/health` and `.env`.
- 401/503 sensitive action: set `ADMIN_TOKEN`, restart the backend, and enter the same value in Streamlit.
- LLM unavailable: check `ollama list`, URL, model name, memory and timeout. Invalid or unsafe model output is rejected. `GENERATION_MODE=template` is an explicit alternative for a deterministic template demo.
- Empty RAG index: run `python -m rag.ingest`; check model download/network and writable storage.
- Docker socket unavailable: start Docker Desktop/Engine and verify `docker info` before any build.
- Cluster unavailable: verify `minikube status`, reachable kubeconfig, namespace RBAC and token expiration.
- No Grafana series: check ServiceMonitor selection, metrics endpoint, namespace labels, request traffic and scrape targets. Wait for a few scrape intervals.
- Failed GitHub branch creation: choose a new branch. API write failures are surfaced; an external branch may remain if PR creation fails. Inspect it before retrying.
- SQLite changes: schema creation does not migrate existing tables; back up before altering the model.

## Final demonstration
1. Start backend/frontend; create or generate a Task Manager project using Ollama.
2. Inspect source, AST/Ruff/Bandit findings and exact hash; approve.
3. Publish a unique review branch to your configured app repository. Show the real PR and Actions jobs.
4. Merge only after checks/review. Show the main SHA-tagged GHCR image.
5. Approve the exact prepared delivery in the local CI CD page; verify rollout and actual dashboard pods.
6. Send application requests, open Grafana and inspect real request/latency/resource series.
7. For a controlled **test namespace only** failure, create a separately reviewed source PR that deliberately returns HTTP 503 from `/health` when `KUBERNETES_SERVICE_HOST` is present in the process environment. Retain the normal healthy response outside Kubernetes. Unit tests and isolated CI container checks pass outside Kubernetes, while the release intentionally fails readiness in the test cluster. Clearly label this temporary test fault in the PR and remove it in a reviewed follow-up. Never merge that fault into a real production project.
8. After passing CI publishes that test SHA and local approval starts deployment, readiness fails. The controller records the failure, restores the saved healthy template, waits for recovery and records the verified result. CD still fails because the requested release failed.
9. Collect pod events/logs before failed pods disappear, submit redacted logs to Diagnostics, and inspect retrieved references and a suggested fix. A manually supplied error log is labeled as input, not represented as an automatically collected live event.
10. Show Rollback History and real pod readiness. If recovery fails, report `rollback_failed`; never claim restoration without verification.

Live GitHub, Docker, cluster and monitoring acceptance requires those systems to be configured. Files and unit tests alone do not demonstrate deployment success.

## Upstream references
Implementation references: [LangChain Ollama integration](https://reference.langchain.com/python/langchain-ollama/langchain_ollama), [GitHub workflow events and workflow_run security](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows), [Kubernetes Python client](https://github.com/kubernetes-client/python), [Chroma](https://docs.trychroma.com/).


## Current workspace runtime (verified on this Mac)
The project is installed in `/Users/aasthathakur/classwork/NEXORA-AI`. Colima profile `nexora` uses four CPUs, 6 GiB RAM and no host-directory mounts. Minikube profile `nexora` uses Kubernetes 1.37.0 with a 4608 MiB budget. The default Docker context was preserved; project commands use an explicit context:
```bash
cd /Users/aasthathakur/classwork/NEXORA-AI
export DOCKER_CONFIG="$PWD/data/docker"
export DOCKER_CONTEXT=colima-nexora
export MINIKUBE_HOME="$PWD/data/minikube"
# After a reboot, if the VM/cluster are stopped:
colima start nexora --activate=false --cpus 4 --memory 6 --disk 24 --mount none --ssh-config=false
KUBECONFIG="$PWD/data/admin-kubeconfig" minikube start -p nexora --driver=docker --cpus=4 --memory=4608
# Start the API, UI and forwards as detached development processes:
.venv/bin/python -m scripts.local_runtime start
.venv/bin/python -m scripts.local_runtime status
```
The helper uses backend port **18000** and sets the UI backend URL explicitly, keeping another local app on port 8000 untouched. The running local URLs are [Streamlit](http://127.0.0.1:8501), [API docs](http://127.0.0.1:18000/docs), [sample app](http://127.0.0.1:18080/docs), [Prometheus](http://127.0.0.1:19090) and [Grafana](http://127.0.0.1:13000/d/nexora/nexora-ai). `.env` points monitoring to ports 19090/13000, avoiding other local apps. After a deployment changes the selected pod, restart managed forwarding with `local_runtime stop` then `local_runtime start`. Do not run duplicate forwards while these ports are already in use.

Reader/deployer kubeconfigs are under ignored `data/kubeconfigs/`. Reader credentials were verified to allow pod listing and deny deployment patches. A private GHCR pull secret is installed in the local test namespace after explicitly authorized GitHub `read:packages` login. Its contents are never committed or embedded in logs. For a durable setup, replace the broad existing CLI credential with a repository/package-scoped read credential and rotate it when needed.

A real controlled test release restored the healthy local image and recorded recovered revision 3. The exact dual-architecture tested GHCR image `ghcr.io/thakuraastha/nexora-ai:43e378d40c945379f9c06cad583aca4933a535b6` then deployed through the admin API and verified healthy. This is the trusted Task Manager sample; generated project 1 is still awaiting the user's own source review/approval before publication.

For an explicitly authorized repeat of the controlled local rollback smoke test, build `nexora-controlled-failure:local` from a Dockerfile based on `nexora-bootstrap:local` whose only change is `CMD ["python", "-c", "raise SystemExit('NEXORA controlled test failure')"]`; load it with `minikube -p nexora image load nexora-controlled-failure:local`, then run:
```bash
.venv/bin/python -m scripts.smoke_rollback --confirm-test-namespace
```
This test uses the real scoped deployer credential and real SQLite history. It is restricted to the dedicated `nexora` namespace, waits for a deliberately failing rollout, restores the actual previous template, and fails unless recovery is verified. The failure image's code executes only inside Kubernetes.

To release resources after the demo:
```bash
KUBECONFIG="$PWD/data/admin-kubeconfig" minikube stop -p nexora
colima stop nexora
```
Stop managed development processes with `.venv/bin/python -m scripts.local_runtime stop`. The manager records process start times and leaves unrelated processes untouched. No login-time service was installed.


## Reliability and operations upgrade

See [the operations guide](docs/OPERATIONS.md) for generation jobs, latency targets, tracing, monitoring installation, release preflight/reconciliation, lock recovery, role configuration, backups and offline restore. Workspace tools now provides backup/audit/request investigation; Monitoring includes 12 application/platform metrics, 30-minute trends and active-alert inspection. The sidebar routes keep their original URLs; implementation files now live under `frontend/views` so fresh deep links initialize the grouped navigation correctly.
