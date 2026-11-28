# NEXORA observed verification — 24 November 2026

## Runtime boundary

The live application uses K3s with containerd in the Lima `nexora-k8s` VM.
Backend, Streamlit UI, Ollama, Prometheus, Alertmanager, Grafana, source previews,
and generated-code validation run in Kubernetes. Host processes provide loopback
port forwarding only. OCI image recipes may be called Dockerfiles, but these local
images were built using Buildah; no Docker daemon is used by the live application.
GitHub-hosted CI still builds and scans OCI images on GitHub runners. It is not
represented as an in-cluster CI runner.

The 24 November experiment configuration used 4 CPUs and 8 GiB RAM on a 16 GB Mac. Daily operation was reduced on 25 November to 2 CPUs/6 GiB with models paused by default; see RUN_AND_TROUBLESHOOTING.md. It is a local cluster,
not a highly available production installation. Backend replicas remain one because
SQLite and the single generation worker require one writer. The exact-source
project preview has two replicas. Readiness, startup and resource requests are explicit.

Use `.venv/bin/python -m scripts.kubernetes_runtime start` to restore loopback
access. The UI is http://127.0.0.1:8501, API is http://127.0.0.1:18000,
Grafana is http://127.0.0.1:13000/d/nexora/nexora-ai and Prometheus is
http://127.0.0.1:19090. Neither the kubeconfig nor Secret values belong in Git.

## Observed Table V

Experiment run `20261124T120458Z` completed in an isolated namespace using an
actual Kubernetes Job, production admission/retrieval functions, namespace Leases
and real Deployment mutations. Full event-level evidence is downloadable under
Workspace tools → Observed ablation experiments. The raw JSON includes UTC times,
resource identities, mutation intervals and HTTP recovery evidence.

| Configuration | Malformed artifacts admitted / total | Conflicting mutations / overlapping requests | Relevant top-1 runbooks / queries | Verified recovery success / faults |
| --- | --- | --- | --- | --- |
| Full NEXORA-AI | 0 / 12 | 0 / 12 | 14 / 14 | 3 / 3 |
| Without AST admission gate | 12 / 12 | Not applicable | Not applicable | Not applicable |
| Without Lease coordination | Not applicable | 12 / 12 | Not applicable | 0 / 3 |
| Without runbook retrieval | Not applicable | Not applicable | 0 / 14 | Not applicable |

These are bounded controlled fixtures, not a statistical production reliability
estimate. Twelve compiler-invalid Python forms were staged but never executed.
Six synchronized request pairs were issued by independent controller instances
with separate local lock directories. Conflicts mean measured critical sections
on the same Deployment overlapped. The counterfactual omits Lease acquisition only
inside the experiment implementation; production protections remain enabled.

Fourteen predeclared queries were matched against sixteen indexed runbook sections
using the real embedding/Chroma retriever. Relevance means the expected source ID
ranked first, not that the model diagnosis was correct. Disabled retrieval returned
no candidates. Three readiness faults used the same competing recovery writer in
both configurations. Recovery required exact previous containers, a complete ready
rollout and an independent HTTP health check. This does not cover all fault classes.

## Model observations

Three models are installed in the Kubernetes Ollama volume. Each is selectable in
Create app and Developer assistant, with its size, intended use and rationale.

| Model | Intended use | Recorded microtask result | Generation time |
| --- | --- | --- | --- |
| qwen2.5-coder:0.5b | Tiny latency baseline; limited capacity | Rejected before runtime | Not recorded |
| qwen2.5-coder:1.5b | Small changes with a tight memory budget | 0 / 1 task bundles passed | 16.692 s |
| qwen2.5-coder:3b | Hardware-fit balance while monitoring runs | 0 / 1 task bundles passed | 183.564 s |

The same two-function prompt and independent tests were used. Both larger models
implemented division but violated stable name normalization/order. The smallest
response failed admission. Do not call these successful code generations or infer
an overall model ranking from one bundle. The live catalog records these failures.
Timing includes cold loading and was observed under this machine's resource limits.
The 3B result demonstrates that larger models can be much slower here.

Official metadata: [0.5B](https://ollama.com/library/qwen2.5-coder:0.5b),
[1.5B](https://ollama.com/library/qwen2.5-coder:1.5b),
[3B](https://ollama.com/library/qwen2.5-coder:3b).

Instant starter generation and arbitrary custom inference are explicitly different.
The 2–5 second target applies to unchanged starters; the observed custom/model runs
do not satisfy a universal 2–5 second requirement. Validation, CI and rollout are
separate timings. Failed or unavailable checks never count as success.

## Evidence and release states

Source reviews and runtime receipts are bound to the exact source hash. Historical
standalone-container receipts cannot authorize publication. Restricted validation
Jobs run generated tests, API startup checks and approved HTTP examples independently
of generated tests. They have no service account token and cannot reach Ollama or
other cluster services. Results retain Job UID, pod/node/image, logs and source hash.

A preview is separate from a CI release. Project 14 has a healthy exact-source
Kubernetes preview, but no source PR was published for it. The Releases view must
therefore say CI/CD is not linked, rather than borrow a different project's run.
Publication, merge and local image approval remain distinct explicit decisions.
A trusted baseline in an empty cluster is not approval of any generated release.

Monitoring scopes application series to the selected project preview and labels
workspace-wide backend/model/deployment measurements separately. Missing metrics
show unavailable, never zero. Batched queries retain each metric's service, pod or
Deployment label. Links retain project context and Grafana workload variables.
No log/trace store is provisioned: propagated request IDs are correlation IDs,
not proof of an exported distributed trace. Configure an actual log/trace backend
before promising those drill-downs. Alertmanager is installed; external notification
routing still requires a chosen receiver.

## Recovery and backups

1. Restore owned loopback forwards with `python -m scripts.kubernetes_runtime start`.
2. Inspect nodes, pods, actual images and latest evidence before retrying a release.
3. For an interrupted delivery, use Releases → Reconcile actual cluster result.
   It only marks healthy when the exact expected image and rollout are verified.
4. Recovery → Inspect operation lock displays the lock identity. Clear only a
   matching interrupted lock after verifying the expected healthy image; this does
   not repeat deployment. Active local operations remain protected.
5. If the deployed image is unhealthy, inspect events and container logs. Recovery
   restores a recorded healthy template under the namespace Lease and independently
   checks HTTP health. An unsuccessful rollback remains failed.
6. Use Workspace tools to create SQLite/source/history backups. The pre-migration
   online backup remains in ignored `data/backups/`. Stop the writer before restoring
   a verified backup into the PVC; retain the current PVC snapshot first. Do not run
   migration again: the migration helper refuses to overwrite an existing backend.
7. If the node reports disk pressure, check actual VM filesystem use and old build
   caches. Never delete the workspace or Ollama PVC to clear build caches. Overlay
   Buildah storage avoids the earlier VFS cache amplification.

A useful release smoke test must require ready updated replicas, `/health`, OpenAPI,
and the developer-approved endpoint examples. Passing Kubernetes readiness alone
cannot establish application correctness. The repeatable restricted runtime suite
is `pytest -m integration tests/test_artifact_runtime.py`; supply the immutable
validation image and explicit validation kubeconfig.
