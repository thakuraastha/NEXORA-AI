# Milestone checklist and handoff

Dependency order: foundation → generation/analysis → CI/CD → Kubernetes → monitoring → RAG → recovery → integrated demonstration.

| Phase | Implementation and changed files | Executed verification | Acceptance status and next dependency |
|---|---|---|---|
| 1 Foundation | `backend/main.py`, core config/database/security, six models, project CRUD routes; Streamlit client/navigation | Local HTTP health and project APIs; API CRUD/auth tests; frontend health and nine AppTest runs | Complete locally |
| 2 Generator / review | Three `templates/`, LangChain Ollama service, generator and AST services/routes, two frontend pages | Template/path/syntax tests, real Ruff/Bandit, live Ollama `/api/generate` 201 with eight files | Generation/review complete; generated source execution is reserved for isolated CI |
| 3 CI/CD | Two SHA-pinned GitHub workflows; GitHub service, publish/hash approval, selected-app build context, status persistence | Real private repository, runs API and GitHub integration test; fixed initial scan failures, then passed native and emulated architecture health/scan gates and published GHCR | CI accepted: both architectures tested, health-checked, scanned and published; protected automatic CD remains blocked by the account plan/runner |
| 4 Kubernetes | SDK reader/writer, restricted RBAC, probes/resources, Lease serialization, deployment history and UI | SDK serialization tests, real namespace RBAC checks, real cluster readiness and authorized API rollout | Local deployment/dashboard accepted: real scoped SDK reads and exact tested GHCR image healthy at revision 5; hosted runner still unconfigured |
| 5 Observability | Prometheus query API, instrumented templates, Helm values/chart pin, ServiceMonitor, eight-panel Grafana dashboard | Verified unavailable-service error state, then live Prometheus series and Grafana dashboard provisioning | Accepted locally: Helm stack ready, all eight real metric queries populated, Grafana dashboard has eight panels |
| 6 RAG / fixes | Five runbooks, Sentence Transformers embeddings, Chroma ingest/retrieval, grounded structured diagnosis, diffs and approval staging | 16 sections ingested; real relevance test passed; live diagnosis 200; actual syntax-fix proposal validated; mock staging/hash/stale-write tests | Complete for local generation/retrieval/review; external PR/CI flow awaits user source approval |
| 7 Recovery | Rollout controller, saved healthy template, automatic restoration, recovery verification, SQLite events and history UI | Mock failure/recovery edge cases plus actual controlled test rollout failure, verified restoration and SQLite event | Accepted locally: controlled failed image triggered real restoration; recovery verified at revision 3 and recorded in SQLite |
| 8 Final demo | README setup, Docker/Compose, sandbox runner, integration markers, verification evidence, demo walkthrough | Unit/API suite, real retrieval and GitHub tests, static checks, live UI/API probes | Partial only for generated-code human approval and hosted CD policy/runner; local sample lifecycle and 33 tests passed |

## Commands executed
`python3.13 -m venv .venv`; pinned package installation; `pip check`; `pytest -q -m 'not integration'`; real opted-in RAG and GitHub tests; `ruff check .`; `bandit -q -r backend rag scripts -lll`; `python scripts/ast_check.py`; `python -m rag.ingest`; Uvicorn/Streamlit servers and live HTTP requests; Streamlit AppTest; `gh repo create ... --private --push`; actual hosted CI inspection.

## Verified local infrastructure
Colima, Minikube, kubectl and Helm were installed. Docker image build/health, Minikube bootstrap, RBAC, exact tested GHCR release, Prometheus, Grafana and real rollback/recovery were verified. All 33 tests passed including real external integration checks. See VERIFICATION.md for image/revision/run evidence.

## Remaining acceptance limits
- Private-repository required environment reviewers were rejected by GitHub's billing-plan restriction (HTTP 422). Hosted CD stays blocked by its explicit approval-policy gate.
- Register an isolated `nexora-minikube` runner and configure its environment/API secrets only after required reviewers are available.
- Generated project 1 awaits the user's exact-content review/approval before publishing; it has not been automatically approved or merged.
- Backend/frontend Compose packaging has not been independently built; native services and sample image are verified.

Continuation verification: hosted CI for 44222df passed. A managed detached runtime now serves the API on localhost:18000 to preserve another app on port 8000. All five service endpoints were checked successfully. CD environment inspection now declares its required Actions read permission.
