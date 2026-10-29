# Verification evidence — 30 October 2026

Repository location: `/Users/aasthathakur/classwork/NEXORA-AI`.

## Executed locally
- Python 3.13 virtualenv installed; `pip check` reported no broken dependencies.
- 29 unit/API tests passed with external infrastructure mocked.
- Ruff, AST CI validation and configured HIGH-severity Bandit scan passed.
- Live Uvicorn `/health`, project list and rollback history responded successfully.
- Live Streamlit health endpoint responded; all eight pages and the landing page completed without exceptions in Streamlit AppTest.
- Sentence Transformers downloaded and Chroma ingestion indexed 16 runbook sections.
- Real retrieval relevance test passed; ImagePullBackOff runbook was the highest-ranked result for a pull/authentication failure.
- Local Ollama connectivity and a grounded diagnosis completed successfully. A full task app generation returned syntax-validated source and tests, without execution.
- Additional live API generation/diagnosis attempts correctly rejected malformed model output. Structured JSON schemas and server-selected evidence quotes were added. Live recheck passed: `/api/generate` returned 201 with project 1 and eight files; `/api/diagnose` returned 200 with exact-log evidence and four retrieved sources. A real Ollama syntax-fix proposal produced a parseable before/after diff after bounded validation/repair.

## Not yet accepted
Docker's daemon is unavailable; Docker Desktop/another local engine is not installed. Minikube, kubectl and Helm are absent. Container build/health, Kubernetes rollout/recovery, Prometheus and Grafana have not been verified locally. No successful deployment is claimed.

Private repository https://github.com/thakuraastha/NEXORA-AI was created and source pushed. The real GitHub integration test passed and `/api/pipelines` returned actual workflow metadata. Initial hosted CI run 40961879130 passed AST, Ruff, Pytest, Bandit and Docker build, then failed Trivy on fixable Debian package vulnerabilities. Image publication was correctly skipped. The Docker base was updated to the current 3.13.18-slim image pinned by registry digest; the next scan cleared the OS findings but caught five fixable vulnerabilities in vendored package-installer libraries. Runtime images now remove pip and ensurepip after dependency installation; the final scan is pending.

The `minikube` environment exists with main-only branch policy. GitHub rejected required reviewers with HTTP 422 because the account's private-repository plan does not support them. CD now includes a hosted gate that refuses to reach a self-hosted runner without required reviewers. A supported reviewer policy, a dedicated runner and cluster bootstrap remain required before automatic CD can run.
