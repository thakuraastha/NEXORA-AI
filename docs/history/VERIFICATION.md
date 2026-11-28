# Verification evidence — 30 October 2026

Source: `/Users/aasthathakur/classwork/NEXORA-AI`  
Private repository: https://github.com/thakuraastha/NEXORA-AI

## Executed successfully

- **33 Pytest tests passed** with `NEXORA_DOCKER_TEST=1 NEXORA_KUBE_TEST=1 NEXORA_GITHUB_TEST=1`: 29 unit/API tests plus four real integration tests for Docker, Kubernetes, GitHub and RAG.
- Ruff, AST CI validation, the configured HIGH-severity Bandit scan, `pip check`, shell syntax checks and Python compilation passed.
- Streamlit health responded; the landing page and all eight pages ran without exceptions in Streamlit AppTest.
- Live `/api/generate` returned 201 using actual Ollama, producing project 1 with eight template/application/test files. Python source was parsed and statically analyzed without backend execution.
- Sentence Transformers + Chroma ingestion indexed 16 runbook sections. Real retrieval ranked the ImagePullBackOff runbook first for a pull/authentication failure.
- Live `/api/diagnose` returned 200 with server-selected exact log evidence and four retrieved sources. Real Ollama fix generation returned a parseable before/after syntax correction, with a bounded repair attempt where necessary.
- GitHub CLI authorization was explicitly extended with `read:packages`. Private arm64 GHCR pulls then succeeded. Credentials were not committed or printed.
- Hosted CI run [40963428798](https://github.com/thakuraastha/NEXORA-AI/actions/runs/40963428798) passed source checks/tests, built both amd64 and arm64 images, verified container health for both, scanned both with Trivy and published the SHA-tagged multiarchitecture image.
- The exact tested image `ghcr.io/thakuraastha/nexora-ai:43e378d40c945379f9c06cad583aca4933a535b6` deployed through the authorized backend API. HTTP returned 200, Kubernetes observed the current generation with 1/1 ready/available/updated replicas, and deployment revision **5** is healthy. Its `/health` endpoint returned 200.
- Reader credentials were verified to allow pod listing and deny deployment patches. The backend uses an explicit read-only kubeconfig, with a separate mutation kubeconfig.
- A real controlled failing local image triggered automatic restoration. The controller recorded the failed rollout, restored the previous template, verified recovery and wrote SQLite rollback event 1 with status **recovered**, restored revision **3**. This local failure image was explicitly a test artifact, not a falsely labeled CI image.
- Retained actual Kubernetes BackOff event text from that failure was submitted to `/api/diagnose`, which returned 200 and retrieved the CrashLoopBackOff runbook among its references.
- Helm kube-prometheus-stack **92.16.0** installed successfully. Prometheus/Grafana pods are ready. All eight backend metric queries returned real series; the application scrape target is up. Grafana's dashboard API returned 200 and confirmed eight panels.

## Security failures found and repaired

Initial CI correctly withheld publication after Trivy found fixable OS-package vulnerabilities. Refreshing the digest-pinned Python base cleared those. The subsequent scan caught five vulnerabilities in unused vendored package-installer libraries; runtime images now remove pip and ensurepip after dependency installation. The successful scan policy still blocks fixable HIGH/CRITICAL vulnerabilities and explicitly ignores unfixed findings. Passing that policy is not a claim of zero vulnerabilities of all severities.

Live AI attempts initially rejected malformed output and invented evidence quotes. Structured JSON schemas, deterministic evidence extraction from model-selected log line numbers, and bounded syntax repair were added. Rechecks succeeded; invalid responses remain rejected.

## Running local endpoints

| Service | URL |
|---|---|
| Streamlit | http://127.0.0.1:8501 |
| FastAPI docs | http://127.0.0.1:18000/docs |
| Deployed Task Manager docs | http://127.0.0.1:18080/docs |
| Prometheus | http://127.0.0.1:19090 |
| Grafana dashboard | http://127.0.0.1:13000/d/nexora/nexora-ai |

Colima profile `nexora` uses 4 CPUs/6 GiB RAM with no host-directory mounts. Minikube profile `nexora` runs Kubernetes 1.37.0. Installed tools: Colima 0.10.3, Minikube 1.39.0, kubectl 1.37.1, Helm 4.3.1. The user's original Docker context was preserved; project commands use `DOCKER_CONFIG=data/docker` and `DOCKER_CONTEXT=colima-nexora`.

Services/forwards are managed detached development processes, not login-time services. Use `.venv/bin/python -m scripts.local_runtime start|status|stop`. The manager uses API port 18000 because port 8000 belongs to a separate existing application; that process is left untouched. Forwarding selects current pods; restart affected forwards after pod replacement. Namespace credentials expire after 24 hours and can be regenerated with the documented bootstrap script. Grafana/admin token retrieval commands are in README; plaintext credentials are intentionally absent here.

## Remaining acceptance limits

- The private repository's billing plan rejected required environment reviewers with HTTP 422. The `minikube` environment has a main-only branch policy, and hosted CD explicitly refuses to reach a self-hosted runner until a required-reviewer policy is configured. This guard was observed to block CD. No automatic hosted-to-local deployment is claimed.
- A dedicated isolated `nexora-minikube` runner and its API/environment secrets still need configuration after approval-policy support is available. Manual authorized API deployment was verified instead.
- Generated project 1 is a review-required draft. The user must review and approve its exact content before publishing a review branch/PR. It was not automatically approved or merged. The currently deployed app is the trusted Task Manager sample.
- Root backend/frontend Compose images are supplied but were not independently built in the local verification; native backend/UI and the generated/sample application container were tested.


## Final-source follow-up
Source revision `44222df2d5a6dc2e99f0ac4feb1cec8510431da5` also passed hosted CI [40965093247](https://github.com/thakuraastha/NEXORA-AI/actions/runs/40965093247). Its CD gate exposed a missing `actions: read` permission for environment inspection; that permission was added according to GitHub's environment API documentation, with separate messages for API-access failure and absent required reviewers. The private-plan reviewer restriction remains an external prerequisite.
