# NEXORA AI

A local development studio connecting application generation, source review, human-approved GitHub pull requests, Kubernetes releases and project monitoring.

The supported deployment is one Google Cloud free-trial VM (`nexora-vm`, c3-standard-8) running single-node K3s, provisioned with Terraform and deployed by an approval-gated Cloud Build trigger. See [Reference deployment](docs/REFERENCE_DEPLOYMENT.md) for installation, configuration, upgrades, backup, restore, monitoring and rollback, and [Google Cloud deployment](docs/GOOGLE_CLOUD_DEPLOYMENT.md) for the live resources. The local workspace below (K3s inside Lima on a Mac) is a development setup.

## Run the local Kubernetes workspace (development)

From your checkout:

```sh
.venv/bin/python -m scripts.workspace_control start
.venv/bin/python -m scripts.workspace_control models-on
```

Open [NEXORA Studio](http://127.0.0.1:8501). Use **Workspace access** to enter your workspace token before creating projects, running inference or changing state. All write routes require authentication, including the single-user admin-token setup. No token means no writes. Named roles additionally control developer and operator actions.

```sh
.venv/bin/python -m scripts.workspace_control models-off
.venv/bin/python -m scripts.workspace_control stop
```

The local workspace uses **K3s/containerd inside Lima**, with application services, Ollama, validation Jobs, Prometheus, Alertmanager and local Grafana in Kubernetes. Host processes only forward loopback ports. The deployed system runs the same services on K3s on the Google Cloud VM. Hosted GitHub Actions is external CI. Docker/Minikube instructions in `docs/history/` are historical alternatives.

## Connected workflow

1. **Create app:** choose a supported Python API or browser UI/API profile and an installed model. Approve the proposed scope or enter developer-authored JSON. Generation runs as a durable background job; download the complete project ZIP.
2. **Code review:** inspect source reports, independent runtime checks, developer explanations and conservative dead-code suggestions. Suggestions require human review; approved changes create GitHub branches and pull requests. They never merge automatically.
3. **Releases:** inspect exact-source CI evidence and explicitly approve the exact image. The controller checks preflight, holds a namespace Lease, verifies rollout and HTTP health, and verifies restoration when required.
4. **Monitoring:** inspect project-scoped resource/HTTP trends and separately labelled platform metrics. Missing samples are unavailable evidence, not zero values. Cloud metrics need an approved remote-write credential; signing in alone does not connect the feed.

Independent checks cover observed inputs and do not guarantee correctness for arbitrary applications. In-memory Tasks/Notes starters need one replica for consistent application state.

## Models and resource profiles

**AI runtime (local workspace).** On the Google Cloud VM the platform uses the in-cluster Ollama with `qwen2.5-coder:7b` (CPU). In the local workspace, by default the platform calls the Mac's Ollama (`OLLAMA_URL=http://host.lima.internal:11434`; Lima forwards that alias to the Mac's loopback only, so Ollama stays bound to `localhost`) with `qwen2.5-coder:7b`, a 16,384-token context and an 8,192-token output budget. Measured on a 16 GB Mac: about 5.2 GB peak, about 19 tokens/s, a full validated app in 78–116 s. The in-cluster Ollama (`kubernetes/platform/ollama.yaml`, 0.40.19, 4 CPUs / 6 GiB, `nexora-workload` AppArmor profile) remains available: set `OLLAMA_URL=http://ollama:11434`, `OLLAMA_MODEL=qwen2.5-coder:3b`, `OLLAMA_NUM_CTX=8192`, `OLLAMA_NUM_PREDICT=4096`, `OLLAMA_NUM_THREAD=4`, then `models-on`. Start/pause controls appear only for the in-cluster runtime. If Ollama stops a looping model, NEXORA retries once with light sampling; results are always validated.

General configuration uses a 16,384-token context and configurable output/timeout budgets. Each request reads the model's `/api/show` metadata and lowers the context so the KV cache stays within `OLLAMA_KV_CACHE_MB` (default 2048): Qwen2.5-Coder keeps 16,384 tokens, while Code Llama 7B (no grouped-query attention, ~0.5 MB per token) is capped at 4,096. Diagnosis, chat and planning use smaller output budgets than whole-project generation. Truncated output produces a specific error; reduce scope or adjust resources instead of repeatedly submitting the same job. Larger contexts and 7B models may exceed the light profile. Use one model at a time.

## Source map

- `frontend/views/`: 11 page modules registered through `frontend/app.py`.
- `backend/api/`, `backend/services/`, `backend/core/`, `backend/models/`: routes, integrations, security/configuration and 22 application tables.
- `migrations/`: Alembic schema revisions, applied before workers/requests. SQLite upgrades create a restricted-permission backup before the first schema change.
- `templates/`: four trusted API/browser starters.
- `rag/` and `knowledge_base/`: local embeddings and curated operational runbooks.
- `kubernetes/`, `monitoring/`: workload manifests, scoped RBAC, validation isolation, dashboards and alerts. `monitoring/grafana/dashboards/nexora.json` is the only hand-edited dashboard; regenerate its ConfigMap with `.venv/bin/python -m scripts.render_dashboard`.
- `diagrams/`: system architecture, guarded release workflow and the lease-guarded deploy/rollback algorithm.

## Guides and operational entry points

- [Reference deployment (Google Cloud VM, K3s)](docs/REFERENCE_DEPLOYMENT.md)
- [Run and troubleshoot](docs/RUN_AND_TROUBLESHOOTING.md)
- [Workspace and GitHub credentials](docs/ACCESS_GUIDE.md)
- [Architecture and technical rationale](docs/NEXORA_TECHNICAL_GUIDE.md)
- [Observed experiments and reporting limits](docs/OBSERVED_RESULTS.md)
- [Recovery procedures](docs/OPERATIONS.md)
- [Infrastructure recovery runbook (Terraform, Google Cloud)](docs/TERRAFORM_RECOVERY_RUNBOOK.md)
- [Remediation report: issues, fixes, verification and remaining manual actions](docs/NEXORA_REMEDIATION_REPORT.md)

`scripts/workspace_control.py` is the daily launcher. `scripts/rollout_platform.py` builds, imports and rolls out the platform image and verifies each pod's image ID (log: `data/rollouts.jsonl`). `scripts/release.py` is an explicit-kubeconfig operator fallback. `scripts/create_project_preview.py` creates operator-authorized previews after source/runtime approval. `scripts/deploy_kubernetes_platform.py` is a one-time migration, not a restart command. `scripts/bootstrap_release_target.py` seeds only an empty release target. `scripts/benchmark_models.py` records optional controlled experiments and must not be run merely to open the UI. Legacy `deploy.sh`/`forward.sh` are alternatives retained for reproducibility.

`kubernetes/platform/Containerfile` builds the platform and `validation.Containerfile` builds its isolated runner. `generated-network.yaml` is the generated-app network boundary. `monitoring/prometheus/k3s-values.yaml` configures the local monitoring profile. These assets are operational entry points, not dead code just because Python does not import them.

## Verification and CI

| Check | Command |
| --- | --- |
| Unit tests (default, no cluster needed) | `.venv/bin/pytest -q` |
| Integration tests (live cluster, Ollama, GitHub) | `.venv/bin/pytest -m integration -q` |
| Integration tests CI runs (Docker; tests marked `live` excluded) | `NEXORA_DOCKER_TEST=1 .venv/bin/pytest -m 'integration and not live' -q` |
| Full suite | `.venv/bin/pytest -m "integration or not integration" -q` |
| Static analysis | `.venv/bin/ruff check .` and `.venv/bin/bandit -q -r backend scripts rag` |
| Secret scan (local hook) | `pre-commit run gitleaks --all-files` |
| Kubernetes manifests vs. namespace policy | `kubectl --kubeconfig=data/k3s-kubeconfig apply --dry-run=server -f kubernetes/platform/ollama.yaml` |

Plain pytest excludes infrastructure-dependent tests through the `integration` marker; they are not removed and stay runnable explicitly.

GitHub workflow runs are read with `GET /api/pipelines` (no side effects); recording them in history is the explicit, authenticated `POST /api/pipelines/sync`. Unit tests block unmocked external network requests. CI checks application code/tests, container startup and image policy, separately builds/scans platform recipes, and scans history for secrets with redacted output. Package publication has a separate push-to-main-only job and starts only after the checks pass. Pull-request jobs have no package-write permission.

Install the optional local secret hook with `pre-commit install`; `.pre-commit-config.yaml` pins Gitleaks. Never place real tokens in `.env.example`. Store workspace/GitHub credentials in the configured Kubernetes Secrets and keep access local unless a wider deployment is explicitly secured.
