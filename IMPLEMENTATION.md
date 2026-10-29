# Implementation milestones

- [ ] 1. Foundation: API, SQLite, Streamlit; verify HTTP and project round trip.
- [ ] 2. Generation: templates, LangChain, AST, Ruff and Bandit; validate source without executing it.
- [ ] 3. CI/CD: trusted main publication, GHCR, GitHub API; live acceptance requires configured repository.
- [ ] 4. Kubernetes: SDK, manifests, rollout verification; live acceptance requires Minikube and isolated runner.
- [ ] 5. Monitoring: metrics and Grafana; live acceptance requires Helm stack.
- [ ] 6. RAG: Sentence Transformers, Chroma, grounded diagnosis and reviewed patches.
- [ ] 7. Recovery: serialized deployment, previous healthy template, verified rollback and SQLite events.
- [ ] 8. Integration: tests, runbooks, setup, final demonstration evidence.

No external integration is considered operational until its real acceptance checks pass.
