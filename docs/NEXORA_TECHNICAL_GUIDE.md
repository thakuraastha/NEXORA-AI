# How NEXORA works, and why

## What the website provides

NEXORA is a local development and delivery studio. It turns an approved application
scope into a reviewable source project, keeps analysis and execution evidence tied
to that source version, and connects GitHub review to Kubernetes operations.
Generation is a proposal stage: a model response is never itself evidence that an
application is correct or ready to deploy.

The current supported application profiles are Python FastAPI APIs and full-stack
browser applications using HTML, CSS and JavaScript with a FastAPI backend. Browser
apps can describe many domains rather than just the three starter examples. The
profile supplies a common runtime, local asset serving, probes, metrics, test tools
and packaging. React/Next.js builds, native mobile applications and arbitrary
language/dependency toolchains are not certified by this execution profile. The
capability endpoint and scope limitations must make that boundary visible.

## The connected project journey

```mermaid
flowchart LR
    A[Prompt and selected profile] --> B[Review scope and optional additions]
    B --> C[Background generation job]
    C --> D[Source review and exact hash approval]
    D --> E[Restricted Kubernetes validation]
    E --> F[Optional source pull request]
    F --> G[CI build and image policy]
    G --> H[Local release approval and preflight]
    H --> I[Kubernetes rollout and HTTP verification]
    I --> J[Project monitoring]
    I --> K[Verified restoration on failure]
```

The active project ID travels through Create app, Code review, Releases and
Monitoring links and URL query parameters. A draft, a source PR, a CI image, a
preview and an approved release are separate states. Another project's healthy
pods or an unrelated repository run cannot establish that this draft passed CI.

## Home and Projects

The landing page identifies the NEXORA backend rather than treating any HTTP 200
as a healthy platform. Projects stores names, descriptions, prompts, profiles,
source files, approvals and publication links in SQLite. Project selection is
shared across the main journey. The platform stores source as a bounded path-to-text
map, enabling a complete ZIP without reconstructing the project from screenshots
or a model transcript.

## Create app

The developer selects an installed local model, a profile and an application
request. A plan separates requested requirements from optional suggestions and
lists route contracts, limitations, retrieved source references and concrete HTTP
response examples when supplied. Optional features require opt-in. Changes to the
prompt, name, template, model or strategy invalidate a previously approved plan.

There are two build modes. An instant starter returns an unchanged trusted example;
it does not pretend to implement arbitrary prompt details. Custom generation asks
Ollama to produce connected source and tests for the approved scope. Developers can enter their own validated JSON scope to bypass model planning. A model contract error permits one bounded repair using the same approved scope; it never authorizes new dependencies, routes or support-file changes. Browser mode
also requires actual HTML, CSS and JavaScript files, rather than returning an API
and calling it a full-stack application.

Generation runs through durable job records so a browser refresh can recover its
status. The backend has one serialized worker. Cancellation prevents saving
remaining results, but cannot immediately interrupt an already running inference.
A backend restart marks interrupted inference recoverable for explicit retry or
resubmission; it does not silently replay a potentially completed action. The
states, legal transitions, idempotency keys and restart behaviour are described in
[Job lifecycle and recovery](#job-lifecycle-and-recovery).

### Job lifecycle and recovery

Every state change of a generation job, runtime validation run, self-healing run and
direct release request goes through one helper (`backend/services/transitions.py`): a
compare-and-set UPDATE on the current state plus one append-only `state_transitions`
row (entity, from, to, actor, reason), committed in the same transaction as the work it
records. The actor is the signed-in identity, or `system:<component>` for background
work (`system:generation-worker`, `system:validation-worker`, `system:watchdog`,
`system:self-healing`, `system:lifecycle-recovery`). The table refuses UPDATE and DELETE
(ORM and SQLite triggers). A move the state machine does not list raises and writes nothing.
`GET /api/generation-jobs/{id}` and `GET /api/validation-runs/{id}` return the history.

Generation job states and legal transitions:

| From | To |
| --- | --- |
| (new) | queued |
| queued | running, cancelled, failed |
| running | validating, failed, cancelled, recoverable |
| validating | awaiting_approval (saved, no error findings), review_blocked (saved, error findings), failed, cancelled, recoverable |
| awaiting_approval, review_blocked | releasing (a direct release of the saved project starts) |
| releasing | completed (release healthy), awaiting_approval (release failed; the approval stands), recoverable |
| recoverable | queued (user retry, nothing was saved; at most 2), releasing (the project is released again) |
| completed, failed, cancelled | none |

`running` is model inference, `validating` is the claimed save: findings are collected
and the project, its findings and the job's new state commit in one transaction.
`awaiting_approval` means the source is saved and waits for an operator's approval and a
release; approval itself is an ApprovalRecord and does not move the job. Rows written by
an older backend keep working: `saving` is treated as `validating`, and migration 0013
renames `interrupted` to `recoverable` (with a `system:migration-0013` transition row).

Runtime validation runs: `queued -> running -> passed | failed | unavailable`;
`running -> recoverable -> queued` once after a restart. `POST /api/projects/{id}/validate`
records the run, waits up to 20 s and answers 200 with the result, or 202 with
`validation_run_id` to poll. One queued or running run exists per project and hash. The
finished run writes the `runtime` artifact check the release gate reads.

Release requests: `releasing -> completed | failed`, `releasing -> recoverable` after a restart.

Idempotency. `POST /api/generation-jobs` and `POST /api/deployments/{name}/release`
accept an `Idempotency-Key` header (letters, digits, `.`, `_`, `:`, `-`; at most 200).
A repeat with the same key and the same body returns the original job or the recorded
release response with `Idempotent-Replayed: true`, and never queues or deploys again.
The same key with a different body is refused (409). A release repeated while the first
is still running, or after a restart left it recoverable, is refused (409). Keys are
unique per workspace (database unique indexes), so concurrent duplicates create one
job or one release. Without a key, behaviour is unchanged: a resubmitted plan is refused
as single-use, and each release request deploys. The UI sends a key per plan and per
intended release. Platform release records are unique on (environment, commit, deploy
start); a duplicate is answered as already recorded (200).

What happens on restart:

- Generation: queued jobs run; running and validating jobs become `recoverable` (nothing
  was saved) and are not replayed. `POST /api/generation-jobs/{id}/retry` requeues one.
- Validation: running runs become `recoverable` and are requeued once; a second
  interruption leaves the run recoverable and a new validation must be requested.
- Releases: a request still `releasing` becomes `recoverable`, with its job; the cluster
  change is not repeated. Inspect the deployment (Releases, Recovery) and release again
  with a new key. This assumes one backend process (the shipped image runs one uvicorn
  process); a second process would need a time bound here.
- Self-healing: runs with no progress for 15 minutes in diagnosing or validating become
  `recoverable` (nothing was applied; a new detection opens a fresh run); a run stuck
  `approved` becomes `needs_human`, because whether the template was applied is unknown.
  This sweep also runs every minute. A failed redeploy's revert is read back (observed
  generation, updated and ready replicas) and recorded as verified or not verified.
- Static scans: queued and running scans become `interrupted`.

A small cache reuses exact successful generation inputs. It is a speed aid, not a
substitute for source validation. Model loading, inference, static checks, isolated
execution, CI and deployment are measured separately. The 2–5 second starter target
is not a guarantee for arbitrary complete model-generated applications.

## Complete browser projects

The browser profile includes `app/main.py`, Python tests, pinned requirements,
`web/index.html`, local `web/assets` JavaScript and CSS, a README and an OCI build
recipe. FastAPI serves the UI at `/`, assets at `/assets`, and API documentation at
`/docs`. Standard `/health` and Prometheus instrumentation remain available.

The generator may add connected Python helper modules and bounded browser files.
It cannot silently rewrite infrastructure or introduce new dependencies. Static
browser checks reject missing/local-path escapes and unsupported external assets.
The validation runner checks JavaScript syntax with Node, runs Python tests,
starts the API and retrieves the browser page and its referenced local assets.
These checks prove only their observed assertions. Interaction-specific behavior
still requires meaningful tests and a browser check; a syntactically valid click
handler can contain incorrect logic.

## Source admission and Code review

Python source is parsed and compiled without executing it. Compilation catches
structural cases that an AST parser alone can accept. Ruff and Bandit provide
separate quality/security reports. Supported imports, local modules, file paths,
execution primitives and literal HTTP routes are checked against the generation
contract. A clean parser report is not proof of business correctness or absence
of malicious code.

The same static report rejects placeholder output (`placeholder_findings` in
`backend/services/ast_service.py`): functions whose body is only `pass`, `...`
or `raise NotImplementedError`; any other `raise NotImplementedError` or bare
`...` statement in a function; TODO/FIXME/XXX comments and "placeholder",
"implement this", "not implemented", "your code here" or "lorem ipsum" text in
comments or string literals; and route handlers that take caller input, never
read it and only return constant literals. Each finding is a blocking `error`
naming the file, line and reason, so it drives the bounded generation repair and
blocks approval like any other static error. Abstract/overload/Protocol methods,
`pass` inside a larger block, dict keys, HTML `placeholder=` attributes and
handlers without caller input (such as `GET /health`) are exempt. The rule is a
heuristic: a handler that reads its input but computes the wrong answer, or
ignores it while returning a non-literal response, is left to the approved
acceptance examples and runtime validation.

The content version is SHA-256 over UTF-8 `json.dumps(files, sort_keys=True)` using
the implementation's serialization settings. That convention, not an informal
concatenation formula, defines the current digest. Source approval and runtime
receipts are bound to this version. Editing source invalidates approval. The digest
is an identifier, not a digital signature or replacement for authenticated review.

Code review has four related areas:

- **Source & validation:** inspect complete files, review static findings, approve
  the exact source, explicitly authorize isolated tests, and download the ZIP.
- **Developer assistant:** ask how a file, route or function works. Verified
  parser facts and retrieved excerpts are separate from model interpretation.
- **Dead-code review:** inspect uncertain unused-symbol candidates, graph evidence,
  limitations, history and deterministic removal proposals.
- **GitHub changes:** read a connected private repository and prepare source
  changes or AI suggestions for explicit diff approval and PR publication.

## Restricted Kubernetes execution

Generated source is not imported into the backend to test it. The backend submits
a Job to `nexora-validation`. Its immutable runner image contains trusted test
and syntax tools. An init container expands bounded source into ephemeral storage;
the test container mounts that source read-only.

Jobs use a non-root identity, a read-only root filesystem, dropped capabilities,
seccomp, no service-account token, denied ingress/egress, resource limits, deadlines,
no automatic retries and cleanup TTLs. The harness runs tests, starts Uvicorn, checks
health/OpenAPI, verifies approved HTTP examples independently of generated tests,
and checks connected browser assets for the web profile. Generated requirements
are not installed on demand. This avoids turning an import or package installation
into backend code execution. Containers still share a kernel; this is a bounded
execution environment rather than a proof against kernel exploits.

Receipts retain source hash, namespace, Job UID, pod/node/image IDs, logs, duration
and outcome. Failed, timed-out or unavailable execution is never labeled passed.
Historical standalone-container receipts cannot authorize a current Kubernetes
publication. Preview workloads have no service account token and deny outbound
network access; a preview remains separate from a CI-approved release.

## Dead-code detection and approval

The Python analyzer builds lexical symbols and directed call/reference/callback
relationships. It models configured roots, tests, public API protection and known
framework decorators such as routes, middleware and exception handlers. Containment
is not treated as proof that every function executes. Dynamic calls, reflection,
external consumers, unresolved receivers and unsupported languages limit certainty.

A finding is a candidate, not an automatic deletion order. Human statuses record
review, confirmation, false positives and suppression reasons. A removal proposal
contains a deterministic diff and rejects overlapping edits. Static validation
checks applicability, syntax, lint and security. Formatting discrepancies are
advisory; targeted runtime/type tests for arbitrary remote projects remain marked
unavailable until actually run.

For saved projects, applying an approved removal invalidates earlier approvals and
runtime evidence, followed by rescan, review and isolated execution. For a named
private GitHub connection, a completed exact-commit scan can publish a human-approved
removal into a new PR after fresh source/static checks. Publication is recorded to
avoid duplicate branches. Neither path auto-merges or silently changes production.

## Private GitHub integration

Named connections verify `owner/repository` against GitHub before saving metadata.
They can reuse the backend credential or use a separately supplied PAT. PATs are
stored in a named Kubernetes Secret, not project source or SQLite. The backend's
service account can get/patch only that named credential Secret. Connection readback
never returns the token. Browser login cookies do not authenticate the backend API.

A repository snapshot identifies a branch and exact commit. The editor reads
bounded UTF-8 source from that commit. A local model may suggest a replacement, but
it cannot approve or publish it. Preparing a proposal records the before/after
files, diff, base SHA and approval hash. A moved remote base invalidates approval.
Approval creates blobs, a Git tree, a commit, a unique review branch and a PR.
It never pushes directly to the default branch. Interrupted publication retains
its state and reconciles an existing PR rather than automatically duplicating work.

Generated-source publication can target a selected connection. Existing external
repositories receive the project in a generated-project folder; their infrastructure
is not automatically certified as a NEXORA CI/CD pipeline. CI/run links and release
validation must correspond to the actual selected repository and source.

For NEXORA-managed release paths, the backend checks the merged PR SHA and compares
merged application files with locally reviewed/runtime-tested source. This closes
the gap where someone edits a remote PR after local approval. Direct project releases
also require the same source checks and preflight used by the delivery-approval path.

## CI, CD and Releases

GitHub-hosted CI performs static checks, tests, Bandit, architecture-specific image
builds, HTTP startup verification and Trivy scanning. A PR success is evidence for
that candidate, not main-branch image publication. Successful trusted main CI can
publish a commit-tagged GHCR image and prepare a pending delivery request.

CD preparation is distinct from deployment. The local developer approves an exact
candidate. The backend verifies trusted workflow evidence, repository/commit identity,
source lineage, registry access, Kubernetes permissions, target health and basic
capacity. The UI displays preparation, awaiting approval, deploying, healthy, failed,
recovered or reconciliation states with links and timestamps.

A successful vulnerability scan means no findings violated that scanner's configured
policy at that time. It does not prove the image has no vulnerabilities. SHA-derived
tags provide traceability; registry tags themselves are not a universal immutability
guarantee. The platform's local runner images are pinned by digest.

## Deployment coordination and recovery

A local process lock and atomic creation of a fixed-name namespace Lease prevent
competing controller mutations. An existing Lease rejects a competitor. The current
implementation does not use a 15-second renewal/expiry scheme. Normal release uses
UID-preconditioned deletion; a process crash can require explicit stale-lock recovery.
This trades automatic retry for avoiding uncoordinated duplicate mutations.

The controller records a previously verified pod template, applies the candidate
using a rolling update, polls complete Deployment convergence and performs an
independent HTTP health check. Startup/readiness probes and resource requests remain
explicit. Failed verification triggers restoration and separately verifies the old
containers, rollout and HTTP health. A rollback can fail and is reported as such.
No LLM chooses whether a failed gate or unhealthy rollout can be ignored.

The Recovery view shows history and exposes inspection/reconciliation for interrupted
operations. Identity-checked lock recovery does not itself repeat a deployment.
A ready old replica may continue serving during a failed rolling update, so candidate
restoration time is not automatically user-visible downtime.

## Monitoring, tracing and diagnostics

The monitoring stack contains Prometheus, Grafana, Alertmanager, kube-state-metrics
and node metrics. Project traffic, latency, memory, CPU, pod readiness and restarts
are scoped to the selected preview. Backend API, model and deployment measurements
are explicitly workspace-wide. Batched Prometheus expressions preserve each metric's
proper service, pod or Deployment label. Empty or failed series are not converted
to zero, and history caches retain project identity.

Request IDs and trace context are propagated across backend/Ollama/GitHub/Kubernetes
calls. Bounded local spans and correlated logs support investigation. External OTLP,
Tempo or Loki links require an actual configured backend; a request ID alone is not
proof of a fully exported distributed trace. Alert rules cover unhealthy workloads,
restarts, server errors, latency and resource pressure. Installing Alertmanager does
not prove an external notification receiver delivered a message.

Operational diagnosis uses redacted operator-supplied logs and vector retrieval over
curated runbooks. MiniLM produces normalized embeddings and Chroma returns nearest
sections. The default retrieval count is four; the observed top-1 experiment uses
one. There is no configured 0.75 similarity threshold. Evidence quotations come from
validated input line numbers. That checks quote provenance, not the truth of a model
hypothesis. The project-code assistant uses separate lexical source retrieval.

## Runtime, storage and backups

The active platform runs in K3s with containerd inside the Lima VM. Backend, UI,
Ollama, generated previews/validation and monitoring are Kubernetes workloads. Host
processes provide loopback port forwarding. Buildah builds local OCI images; the
GitHub-hosted CI build environment remains external to the local cluster.

SQLite stores project source and operational history on a persistent volume. Ollama
weights use their own volume; Chroma and embedding cache persist with workspace
storage. Backend replicas remain one because of the single writer/worker design.
The database backup flow uses an online SQLite backup and integrity checks. Restoring
is an explicit offline operation after preserving the current data. A SQLite backup
does not replace backing up the Kubernetes credential store or model volumes.

## How to interpret the observed experiments

The earlier bounded ablation recorded malformed admission 0/12, competing-mutation
overlap 0/12, relevant top-ranked runbooks 14/14 and competing-writer recovery 3/3
for the full configuration. These are controlled fixture counts, not production
failure probabilities. Omitted-gate configurations were confined to experiments.

A separate 20-trial rollout study classified 17/20 candidates correctly under a
12-second experimental deadline. All 15 injected faults recovered; three healthy
candidates timed out. Mean verified candidate restoration was 22.02 seconds with
sample SD 11.40 seconds. No matched manual baseline or user-visible outage MTTR
was measured. Small-model microtasks also had recorded functional failures, which
remain visible rather than being relabeled successful generation.

These measurements support inspectable boundaries and specific observed behaviors.
They do not establish that every prompt produces a correct app, that all vulnerabilities
are absent, or that the local single-node installation has production availability.
See the access guide for credential setup and the verification document for raw
experiment locations and recovery procedures.

The browser starter uses a real POST /api/greet request from its form, with loading, retry and input-validation states; it is not presented as custom prompt implementation. The current local suite passed 177 non-integration checks and eight real restricted Kubernetes integration checks. CI run 45506218311 passed for commit 4198042; subsequent changes require their own CI result.

## Current Mac resource profile

Daily operation now uses a 2 CPU / 6 GiB Kubernetes VM with Ollama paused by default. The operator can start/pause the fixed Ollama Deployment through the UI; the backend receives only named deployments/scale permission for this control. One CPU, one inference thread and a 60-second keep-alive reduce background load. This operating profile differs from the 4 CPU / 8 GiB experiment environment. Qwen3.5 2B is installed as an additional evaluation choice; no successful arbitrary/full-stack generation benchmark is inferred. See RUN_AND_TROUBLESHOOTING.md for daily commands, credential boundaries, troubleshooting and safe restore.
