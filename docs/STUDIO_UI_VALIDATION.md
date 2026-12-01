# NEXORA STUDIO interface enhancement

Implementation started 1 December 2026 (IST). Production deployment validation is pending.

## Design and scope

This remains Streamlit plus FastAPI on the existing Google Cloud VM and K3s cluster. No frontend framework, paid dependency, VM, service or model was added. The original NEXORA logo, Segoe UI typography, dark navy surfaces, champagne accent and Workspace Access are retained. The promotional landing banner was replaced with a compact operational dashboard. All old public page paths remain registered.

The sidebar has exactly nine primary entries: Dashboard, Development, CI/CD, Infrastructure, Security, Observability, Reliability, Intelligence and Administration. Dashboard opens directly. Native Streamlit expanders persist their state on reruns, and navigation automatically opens the selected page's parent. Streamlit retains its own collapse control. Generation progress includes actual persisted update age, operation age and configured watchdog deadlines; it does not assert the watchdog worker is alive merely because deadlines are configured. The active project follows Create app, Code review, Security, Pipelines, Releases, Deployments, Monitoring and the read-only assistant.

## Functionality preservation matrix

| Existing or new feature | Previous location | New location | Backend integration | Test result | Status |
|---|---|---|---|---|---|
| Dashboard | Promotional Home | Dashboard | Actual projects, runs, deployments, health, models, operator incident overview | Page loading; wrong-backend rejection; identity cache separation | Local verified; live pending |
| Projects | Projects | Development / Projects | `/api/projects` | Page-load regression; backend auth where required | Local verified; live pending |
| Create app | Create app | Development / Create app | `/api/generation-plans; /api/generation-jobs; /api/models` | Page-load regression; backend auth where required | Local verified; live pending |
| Code review | Code review | Development / Code review | `/api/projects/{id}/review, /approve, /validate, /publish; /api/dead-code/*; repository changes` | Page-load regression; backend auth where required | Local verified; live pending |
| Developer assistant | Code review / Developer assistant | Development / Developer assistant | `/api/projects/{id}/chat (read-only)` | Page-load regression; backend auth where required | Local verified; live pending |
| GitHub workspace | GitHub workspace | CI/CD / GitHub workspace | `/api/github/account; /api/repositories/*` | Page-load regression; backend auth where required | Local verified; live pending |
| Pipelines | Releases / workflow evidence | CI/CD / Pipelines | `/api/pipelines; /api/pipelines/{id}; /api/pipelines/trigger` | Page-load regression; backend auth where required | Local verified; live pending |
| Releases | Releases | CI/CD / Releases | `/api/deliveries; /api/deliveries/{id}/approve; /api/projects/{id}/journey` | Page-load regression; backend auth where required | Local verified; live pending |
| Deployments | Deployments | Infrastructure / Deployments | `/api/deployments; /api/deployment-history` | Page-load regression; backend auth where required | Local verified; live pending |
| GitOps | Monitoring / drift | Infrastructure / GitOps | `/api/gitops/status` | Page-load regression; backend auth where required | Local verified; live pending |
| Rollouts | New dedicated view of existing capabilities | Infrastructure / Rollouts | `/api/studio/integrations/rollouts` | Page-load regression; backend auth where required | Local verified; live pending |
| Terraform | New dedicated view of existing capabilities | Infrastructure / Terraform | `/api/studio/integrations/terraform` | Page-load regression; backend auth where required | Local verified; live pending |
| Security scans | New dedicated view of existing capabilities | Security / Security scans | `/api/projects/{id}/review; /api/pipelines/{id}` | Page-load regression; backend auth where required | Local verified; live pending |
| Vulnerabilities | New dedicated view of existing capabilities | Security / Vulnerabilities | `Actual Trivy workflow artifacts; /api/pipelines/{id}` | Page-load regression; backend auth where required | Local verified; live pending |
| Policies | New dedicated view of existing capabilities | Security / Policies | `/api/studio/integrations/policies` | Page-load regression; backend auth where required | Local verified; live pending |
| Monitoring | Monitoring | Observability / Monitoring | `/api/monitoring; /api/monitoring/history; /api/operations/topology` | Page-load regression; backend auth where required | Local verified; live pending |
| Watchdog | Operations | Observability / Watchdog | `/api/operations/overview; /api/selftest` | Page-load regression; backend auth where required | Local verified; live pending |
| Logs & alerts | New dedicated view of existing capabilities | Observability / Logs & alerts | `/api/monitoring/alerts; /api/traces; /api/traces/{id}/logs` | Page-load regression; backend auth where required | Local verified; live pending |
| Incidents | Incident memory | Reliability / Incidents | `/api/incidents` | Page-load regression; backend auth where required | Local verified; live pending |
| Troubleshoot | Troubleshoot | Reliability / Troubleshoot | `/api/diagnose; /api/fixes/suggest; /api/fixes/{id}/apply` | Page-load regression; backend auth where required | Local verified; live pending |
| Recovery | Recovery | Reliability / Recovery | `/api/rollback-history; /api/deployments/{name}/rollback; operation-lock recovery` | Page-load regression; backend auth where required | Local verified; live pending |
| Chaos engineering | New dedicated view of existing capabilities | Reliability / Chaos engineering | `/api/healing/runs; existing explicit operator CLI for fault injection` | Page-load regression; backend auth where required | Local verified; live pending |
| Self-healing | Self-healing | Reliability / Self-healing | `/api/healing/runs; exact-plan approve/reject` | Page-load regression; backend auth where required | Local verified; live pending |
| Knowledge base | New dedicated view of existing capabilities | Intelligence / Knowledge base | `/api/studio/knowledge; cited /api/diagnose retrieval` | Page-load regression; backend auth where required | Local verified; live pending |
| Benchmarks | Workspace tools / Table V | Intelligence / Benchmarks | `/api/experiments/latest` | Page-load regression; backend auth where required | Local verified; live pending |
| AI models | Create app | Intelligence / AI models | `/api/models; power controls stay in Create app` | Page-load regression; backend auth where required | Local verified; live pending |
| Workspace tools | New dedicated view of existing capabilities | Administration / Workspace tools | `/api/backups; /api/traces; /api/operations/topology` | Page-load regression; backend auth where required | Local verified; live pending |
| Audit logs | Workspace tools | Administration / Audit logs | `/api/audit` | Page-load regression; backend auth where required | Local verified; live pending |
| Configuration | New dedicated view of existing capabilities | Administration / Configuration | `/api/studio/configuration` | Page-load regression; backend auth where required | Local verified; live pending |
| Workspace Access | Shared sidebar | Bottom of sidebar, globally available | /api/access; original password token control and actor/role verification | Cross-page token preservation and protected mutation regressions | Local verified; live pending |

## Preserved controls

Source hash approval, scope approval, optional additions, dead-code review, exact GitHub diff/PR approval, runtime acceptance checks, release image verification, operation Leases, rollback and healing approval remain in the existing services. The assistant component is shared by its dedicated page and the original Code review tab. Its model narrative is emoji-free at presentation time; source, user messages and cited evidence remain unchanged. The global model instruction requests professional emoji-free explanations without modifying original code or quoted evidence.

Cache entries are keyed by the workspace token fingerprint. Changing or clearing a token cannot reuse another identity's cached response. Existing server authorization remains authoritative. The four new Studio GET routes require an operator on the backend; they expose no mutation API or credential values. Read-only RBAC permits only get/list of Argo Rollouts in nexora-delivery and Kyverno ValidatingPolicy resources. It does not permit create, patch, promote, sync or policy changes.

## Honest integration states

Rollouts and Policies retrieve actual Kubernetes custom resources, including degraded status. Missing CRDs are reported as Not configured; permission/connectivity failures as Unavailable. Terraform displays the committed configuration packaged in the backend image, excluding variable values and state. There is no new Terraform apply API. Nagios is explicitly Not configured because this backend has no Nagios connection. Prometheus, Blackbox, Grafana, existing alerts and watchdog remain available. Argo CD sync and canary promotion remain with their existing owners; Studio does not create a competing controller.

Vulnerability details stay linked to real Trivy workflow artifacts. No unqueried CVE count is displayed as zero. Runbooks on disk are not described as an inspected vector index; actual diagnosis supplies retrieval citations. Benchmarks display recorded experiment evidence only. Chaos injection remains the existing explicit operator CLI in its isolated namespace, with approval and validation reviewed in Self-healing. No automatic production fault injection or infrastructure apply button was added.

## Implementation inventory

- Shared shell: frontend/app.py, navigation.py, client.py, style.css, home.py.
- Shared read-only assistant: frontend/assistant.py; Code review delegates to it.
- Reusable evidence workspaces: frontend/workspaces.py and views/15_Assistant.py through views/29_Configuration.py.
- Existing Projects, Code review, Releases, Monitoring, Troubleshoot and Workspace tools are updated in place.
- Backend: backend/api/studio.py, recorded job timestamps and watchdog deadlines in backend/api/generator.py, router registration in backend/main.py, professional explanation instruction in llm_service.py.
- Packaging: Dockerfile and platform Containerfile include only Terraform .tf configuration, not state or tfvars. Existing deployment applies the read-only Studio role definitions after creating the delivery namespace.
- Regression: tests/test_frontend.py and tests/test_studio.py. Existing behavior tests remain; the expected Code review title now matches the concise approved label.

## Verification evidence

Local validation: 412 passed, six Linux-only controls skipped on macOS, 12 existing infrastructure integration tests deselected. AST, Ruff, Bandit, shell syntax and diff whitespace checks pass. The expanded suite includes operator page/API contract checks, deadline reporting, identity-scoped caching, and browsing-mode inference restrictions. Final CI and live browser verification are pending. A static control inventory is recorded in docs/ui/control-inventory.json. The local suite currently validates all registered pages, navigation state, shared project/token persistence, source approval, stale source restrictions, generated ZIP downloads, GitHub PR protections, monitoring missing/stale data, diagnosis and patch staging, rollback reason/confirmation, unavailable backend, exact job provenance and controlled security/deployment failures. External systems are mocked in unit/UI integration tests; those tests are not represented as live cloud observations.

Static audit finds no literal emoji/decorative symbol in frontend Python copy. Platform narratives are filtered at presentation boundaries while original code, user text and raw operational evidence are deliberately preserved. An original source file or log may itself contain a symbol; that is evidence, not a rewritten platform message.

## Deployment and recovery

Publish through the existing reviewed GitHub workflow, retain all scans and tests, and let the exact-main-SHA Cloud Build admission gate authorize the existing deployment path. Both backend and frontend must use the new image: the new pages depend on the new GET routes. Verify readiness, immutable runtime digests, public Streamlit WebSocket rendering, every navigation category, project persistence and operator evidence. Existing deployment rollback remains responsible for restoring previous templates if a rollout fails.

## Limits

HTTP 200 alone does not demonstrate feature correctness. A successful UI smoke test cannot establish universal application-generation correctness, zero future vulnerabilities, permanent cloud availability or a measured two-second generation latency. Unsupported integrations are visible with their actual state rather than completed-looking placeholder actions. No claim of perfect or complete production verification is made until evidence below is populated.


## Live verification follow-up

The deployed UI and both backend/frontend workloads were observed on the same immutable image. Nineteen positive backend GET checks returned HTTP 200, including the functional self-test, GitHub, models, Prometheus, runbooks, configuration, Terraform and rollouts. Anonymous access to audit/configuration returned HTTP 401. Browser checks confirmed the new Dashboard and nine-entry navigation, retained project selection, source and runtime evidence, disabled browsing-mode approvals/inference, and embedded dead-code review. No production application approval was manufactured during verification.

Live validation found the Policies endpoint reading the legacy clusterpolicies resource while this project enforces a CEL ValidatingPolicy (policies.kyverno.io/v1). The endpoint and read-only role now target the actual manifest API and include kind/api-version evidence; a regression compares the API read to that checked-in manifest. This changes observation only, not admission policy content or enforcement.

The publish job checks out the same trusted main commit (credentials not persisted) to make the helper available while continuing to load the already-tested image artifacts. The earlier registry-read retry now has a strict error guard: only the exact post-publication single-line image-not-found response is retried, at most three reads with 2/4-second delays and 30-second read timeouts. Authentication, TLS, ambiguous errors and persistent absence remain failures. Tests/scans/pushes/deployment are not retried.
