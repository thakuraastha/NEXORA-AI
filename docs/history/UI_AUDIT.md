# NEXORA AI page audit — 30 October 2026

All eight sidebar pages plus the landing page were exercised in a real browser. API documentation and Grafana's login route were also checked. No user projects were deleted, no generated source was approved or published, and no live deployment/rollback was triggered during this audit.

## Fixed flows

| Page | Fixes and verification |
|---|---|
| Landing | Checks the backend's service identity; a different app responding on port 8000 no longer looks like a connected NEXORA backend. |
| Overview | Validates names before submitting, retains operational snapshots on later clicks, scopes description drafts and delete confirmation to the selected project, and prevents sensitive actions with no token. |
| AI Generator | Preserves generation inputs, reloads saved files for current static review, shows findings summaries, refreshes approval metadata, blocks stale source/unfinished analyzer approval, prevents reserved review branches and duplicate publication clicks. |
| AST Review | Correct multiline default sample; reports real syntax/findings, keeps findings while filtering, warns when the source changes, and explains empty result filters. |
| CI/CD | Loads actual runs, retains job details across reruns, distinguishes historical CD failures from application health, and disables dispatch without an admin token. |
| Kubernetes | Live replica/image/condition views, retained pod details/history, current timestamps, full-SHA image validation, protected release controls, and refresh after operations. |
| Monitoring | Eight readable metric cards in wider two-column rows with units, explicit no-data states, retained stale data after failed refresh, raw series access, and separate Grafana-login guidance. |
| AI Diagnostics | Blank-log validation, structured diagnosis/evidence/sources/uncertainty, preserved log input, proposals bound to log/project/file/source, stale-proposal rejection, no-op staging prevention, and reviewed project-only staging. |
| Rollback History | Retained/refreshable history; deployment-name/reason validation, per-deployment confirmation, token gating, and verified recovery status rather than inferred success. |

## Shared behavior

- An empty token omits the Authorization header; pasted token whitespace is trimmed. Invalid multiline/non-ASCII header input produces a token-free explanation.
- Admin-token widget state persists across page navigation using Streamlit's session persistence.
- Readable backend validation/authentication/network/timeout errors. No failed request is rendered as an invalid JSON widget. Failed release and rollback errors remain visible after refreshing status/history; regression tests verify authentication failures create no operation records.
- Retrieved snapshots carry successful retrieval times and are explicitly marked stale after a failed refresh.
- Deprecated dataframe sizing arguments were replaced.
- Model text is rendered as text for diagnostic evidence and corrective advice; no automatic source application or privileged configuration edits were added.

## Executed verification

`NEXORA_DOCKER_TEST=1 NEXORA_KUBE_TEST=1 NEXORA_GITHUB_TEST=1 .venv/bin/pytest -q`: **62 passed**.

This includes **28 new frontend interaction regressions**, 30 existing unit/API tests, and four real Docker/Kubernetes/GitHub/RAG integration tests. Protected UI write flows use an isolated test database and mocked external systems. The tests check displayed errors and returned data, not just Python exceptions.

Ruff, configured Bandit checks, AST checks, and dependency consistency passed. Hosted CI now installs the pinned Streamlit version and runs the interaction suite too.

Real browser checks included loading/reanalyzing saved source, analyzing the corrected AST example, reading actual CI jobs and pods, viewing all eight Prometheus values, a real local RAG response to a clearly supplied representative error log, and reading existing recovery history. Swagger rendered the full endpoint list. Grafana returned its normal login page; authenticated dashboard API verification confirmed eight panels and a healthy Prometheus data source.

## CD approval update

The user selected free local approval while retaining the private repository. The original GitHub environment-reviewer restriction is no longer a prerequisite: hosted CD prepares a pending request; an authenticated local administrator approves the exact tested SHA through CI CD. Actual rollout and recovery results are recorded locally and reported back to GitHub. Historical blocked runs remain visible. See README for the replacement flow.
