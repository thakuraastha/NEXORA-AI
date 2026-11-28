# Connected project workflow

NEXORA generates Python 3.13 FastAPI APIs and browser apps with local HTML/CSS/JavaScript, application modules and tests,
pinned dependencies, Dockerfile, README and a scope manifest. It does not generate
arbitrary frontend frameworks or silently install model-selected dependencies.

1. In **Create app**, select a project name, supported starter and local model.
   Review the scope, limitations and retrieved starter references. Optional additions
   are excluded unless individually selected. Approve that scope before generation.
   Changing the prompt, template, model, strategy or project name invalidates it.
2. The durable job saves files and static findings and queues a project dead-code
   scan. Open the result; the active project follows same-tab links into **Code review**,
   **Releases**, and **Monitoring**. URLs retain project IDs across browser refreshes.
3. **Code review** contains Source & validation, Developer assistant, Dead-code
   review and GitHub changes. Download a complete ZIP here or in Create app. The API also provides
   `GET /api/projects/{id}/bundle`, including a source hash header.
4. Review the source against the approved requirements. Static/security checks must
   pass before source approval. Explicitly authorize isolated execution to run tests
   plus live HTTP `/health`, OpenAPI startup checks, and developer-approved request/response examples. These response examples are enforced independently of the generated tests. Results belong to that source
   hash. Unavailable Kubernetes execution, timeout and failure never count as a pass.
5. Keep the ZIP without deploying, or explicitly publish validated, approved code to
   a new GitHub branch/PR. Merge after CI review, load project release evidence, then
   decide whether to approve a tested immutable image. Project-scoped deployment
   approval checks the merged PR SHA and current runtime evidence again on the backend.
   Monitoring labels the shared deployment and provides a deployed-version check;
   unrelated cluster metrics are not presented as this project's health.

## Dead-code changes

Candidates are uncertain static findings, not proof a function is unused. Confirm
selected candidates, generate a deterministic removal diff, inspect it, then approve
applying that exact diff to the saved generated project. Workspace and uploaded scans
cannot mutate host source. Named private GitHub scans can propose an exact removal
diff for a separately approved branch and PR; they never merge the default branch. Applying invalidates prior approvals, runtime
results and the old source-PR link. Review and validate the changed project, then
explicitly publish it using the Code review GitHub controls. GitHub publication opens
an auditable PR; it never auto-merges into the default branch. Replayed, stale or
changed proposals are rejected. Deleted symbols are resolved only after a new scan
verifies the change.

## RAG and guardrails

Planning/generation retrieve bounded local starter-source chunks. The developer
assistant retrieves chunks only from the active project's current version, with file
and line reference IDs. This is lexical RAG, avoiding an embedding download in the
interactive path; the older vector runbook RAG remains available for diagnostics.
Source and retrieved documents are treated as untrusted context. The assistant is
read-only and has no mutation tools. Invented source citation IDs are rejected.

Generation allows complete helper Python modules in app/ and tests/ while protecting
support files and dependencies. Static checks reject unsupported imports, missing
local modules, known execution primitives, and routes outside the developer-approved
scope. HTTP route decorators must remain on the app object in app/main.py. These
checks cannot establish the full semantic correctness of arbitrary generated code.
Humans must review behavior and meaningful tests; optional suggestions never authorize
changes, publication or deployment.

## Latency and validation

Instant starter mode returns an unchanged trusted starter, and explicitly does not
claim to implement arbitrary prompt additions. Its interactive generation target is
2–5 seconds. Custom app planning and inference have separate model-dependent timings;
arbitrary complete, tested applications are not guaranteed within 2–5 seconds. Ollama
keeps the selected model warm for 60 seconds in the light profile. A bounded in-process cache reuses exact
successful prompt/model/template/scope results. Runtime validation is separate from
creation and never hidden inside a claimed generation timing.

Runtime validation uses restricted Kubernetes Jobs, with an immutable runner digest,
no service-account token, denied network ingress/egress, read-only source/root,
non-root execution, dropped capabilities, bounded CPU/memory and ephemeral storage.
The outer deadline is 140 seconds and Job active deadline is 100 seconds. Requirements
suggested by a model are never installed. No Docker daemon or native execution fallback
is used. Kubernetes and containers share a kernel; this is not proof against kernel
exploits. The validation namespace is separate from production and has resource quotas.

See [Kubernetes verification](KUBERNETES_VERIFICATION.md) for runtime topology,
measured ablations, model results and recovery instructions.

New `generation_plans` and `artifact_checks` tables are additive, created on startup;
existing source and deployment records are preserved. Take SQLite backups using the
workspace backup flow before upgrades. Credentials remain in ignored .env/runtime
configuration. The shared workspace still requires local access controls; this change
does not introduce multi-tenant project isolation.

## Historical verification before Kubernetes migration

The following records an earlier environment, not the current Kubernetes topology.

### 24 November 2026

The non-integration suite passed 141 tests. A subsequent targeted run passed 47 tests,
including one new regression for parser-derived assistant facts (142 distinct unit/UI
tests in total). Five real Docker integration checks passed: all three starters,
a connected multi-file helper app, and an intentionally wrong response example that
correctly failed despite generated tests passing. Ruff, repository AST checks,
Bandit high-severity checks, and git whitespace checks passed.

Live UI verification created workflow-starter-demo, downloaded its complete ZIP,
and followed the same project through Code review, Releases, Monitoring and back
to Create app. Creation reported 0.44 seconds for the unchanged starter.
A live custom app using codellama:latest reported 40.99 seconds of generation
after 23.46 seconds of scope planning. Its literal greeting, three generated tests,
startup smoke checks and three approved response examples passed (runtime validation
1.99 seconds). These are local samples, not service guarantees.

The local RAG assistant returned HTTP 200 with source references and parser-derived
function facts. GitHub and release approval boundaries were regression-tested with
explicitly mocked external services; no generated application PR was published and
no Kubernetes release was approved during this verification. Cluster monitoring
services were stopped, and the UI displayed unavailable metric states.

## Current development verification

The browser profile adds local asset connectivity and independent JavaScript syntax checks. Eight real restricted Kubernetes runtime integration checks passed. Private repository connections store explicit tokens only in a named Kubernetes Secret; connection metadata, exact base commits and human-approved PR proposals are durable in SQLite. See [Access guide](ACCESS_GUIDE.md), [technical guide](NEXORA_TECHNICAL_GUIDE.md), and [observed results](OBSERVED_RESULTS.md).
