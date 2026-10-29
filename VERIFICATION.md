# Verification evidence — 30 October 2026

Repository location: `/Users/aasthathakur/classwork/NEXORA-AI`.

## Executed locally
- Python 3.13 virtualenv installed; `pip check` reported no broken dependencies.
- 26 unit/API tests passed with external infrastructure mocked.
- Ruff, AST CI validation and configured HIGH-severity Bandit scan passed.
- Live Uvicorn `/health`, project list and rollback history responded successfully.
- Live Streamlit health endpoint responded; all eight pages and the landing page completed without exceptions in Streamlit AppTest.
- Sentence Transformers downloaded and Chroma ingestion indexed 16 runbook sections.
- Real retrieval relevance test passed; ImagePullBackOff runbook was the highest-ranked result for a pull/authentication failure.
- Local Ollama connectivity and a grounded diagnosis completed successfully. A full task app generation returned syntax-validated source and tests, without execution.
- Additional live API generation/diagnosis attempts correctly rejected malformed model output. Structured JSON schemas and server-selected evidence quotes were added; their live recheck is pending.

## Not yet accepted
Docker's daemon is unavailable; Docker Desktop/another local engine is not installed. Minikube, kubectl and Helm are absent. Container build/health, Kubernetes rollout/recovery, Prometheus and Grafana have not been verified locally. No successful deployment is claimed.

Private GitHub repository creation and first hosted CI run are pending at the time of this initial record. Protected environment, required reviewers, a dedicated runner and cluster bootstrap remain required before CD can run.
