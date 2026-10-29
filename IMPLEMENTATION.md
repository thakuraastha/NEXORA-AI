# Milestone checklist and handoff

Dependency order: foundation → generation/analysis → CI/CD → Kubernetes → monitoring → RAG → recovery → integrated demonstration.

| Phase | Implementation and changed files | Executed verification | Acceptance status and next dependency |
|---|---|---|---|
| 1 Foundation | `backend/main.py`, core config/database/security, six models, project CRUD routes; Streamlit client/navigation | Local HTTP health and project APIs; API CRUD/auth tests; frontend health and nine AppTest runs | Complete locally |
| 2 Generator / review | Three `templates/`, LangChain Ollama service, generator and AST services/routes, two frontend pages | Template/path/syntax tests, real Ruff/Bandit, live Ollama `/api/generate` 201 with eight files | Generation/review complete; generated source execution is reserved for isolated CI |
| 3 CI/CD | Two SHA-pinned GitHub workflows; GitHub service, publish/hash approval, selected-app build context, status persistence | Real private repository, pushed source, real runs API and GitHub integration test. Initial hosted tests/build passed; Trivy stopped publication. Base image refreshed and replacement CI started | Pending successful scanned GHCR publication; check linked Actions runs |
| 4 Kubernetes | SDK reader/writer, restricted RBAC, probes/resources, Lease serialization, deployment history and UI | SDK model serialization/content type checks and mocked status tests | Live acceptance blocked: no local engine, kubectl/Minikube or runner |
| 5 Observability | Prometheus query API, instrumented templates, Helm values/chart pin, ServiceMonitor, eight-panel Grafana dashboard | Backend reports 503 for unavailable real Prometheus; UI handles empty/stale/error states | Live acceptance blocked by cluster and Helm stack |
| 6 RAG / fixes | Five runbooks, Sentence Transformers embeddings, Chroma ingest/retrieval, grounded structured diagnosis, diffs and approval staging | 16 sections ingested; real relevance test passed; live diagnosis 200; actual syntax-fix proposal validated; mock staging/hash/stale-write tests | Complete for local generation/retrieval/review; external PR/CI flow awaits user source approval |
| 7 Recovery | Rollout controller, saved healthy template, automatic restoration, recovery verification, SQLite events and history UI | Mock new-release failure, verified restoration, failed recovery, unhealthy-baseline rejection, auth/lock handling | Live acceptance blocked by healthy baseline cluster and approved release |
| 8 Final demo | README setup, Docker/Compose, sandbox runner, integration markers, verification evidence, demo walkthrough | Unit/API suite, real retrieval and GitHub tests, static checks, live UI/API probes | Partial: end-to-end deployment demonstration awaits infrastructure and reviewer-policy support |

## Commands executed
`python3.13 -m venv .venv`; pinned package installation; `pip check`; `pytest -q -m 'not integration'`; real opted-in RAG and GitHub tests; `ruff check .`; `bandit -q -r backend rag scripts -lll`; `python scripts/ast_check.py`; `python -m rag.ingest`; Uvicorn/Streamlit servers and live HTTP requests; Streamlit AppTest; `gh repo create ... --private --push`; actual hosted CI inspection.

## Remaining blockers
- Docker CLI is installed but no working engine is available. Docker Desktop/Colima/Podman were not present.
- Minikube, kubectl and Helm are absent. No live deployment/recovery/monitoring success is claimed.
- The private GitHub repository's plan rejected required environment reviewers (HTTP 422). A hosted CD gate blocks reaching the privileged runner until this policy exists.
- Register an isolated `nexora-minikube` runner, bootstrap a healthy deployment, create read-only/deployer kubeconfigs, and configure CD API/token secrets after approval controls are available.
- Generated project 1 is awaiting human source review and approval. It has not been published or merged.
