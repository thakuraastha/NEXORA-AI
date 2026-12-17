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

## Release verification: phases, deadlines and failure classes

> **Run live on 17 Dec 2026 (trials only).** Seven trial runs (155 trials) on the VM used the phased verifier, the
> classifier and the harness, with the code of PR #82 (`fix/trial-harness-fence`, not merged when this was written)
> copied into the runner Pod: every accept/reject decision was correct, from run 1b on every class was correct, and
> the availability probe measured 0 s downtime in every trial. Results, the fixes each run led to and what was not
> measured: [docs/research/rollout-trials/README.md](research/rollout-trials/README.md). The trials exercise the
> verifier and restore on a fixture Deployment; they are not an application release through
> `POST /api/deployments/{name}/release`. The historical
> `20261124T170837Z` run (one 12 s deadline, see [its README](research/rollout-trials/20261124T170837Z/README.md))
> is kept unchanged.

An application release (`POST /api/deployments/{name}/release`, delivery approval) is verified in phases, each
against its own deadline (`backend/services/rollout_verification.py`, settings in `backend/core/config.py`):

| Phase | Ends when | Deadline (env, default) |
| --- | --- | --- |
| startup | every candidate container runs and passed its startupProbe | `STARTUP_DEADLINE_SECONDS`, 90 s: the startupProbe budget (3 s x 30) and `progressDeadlineSeconds: 90` |
| readiness | candidate pods Ready and the rollout converged | `READINESS_DEADLINE_SECONDS`, 15 s from startup: five 3 s readinessProbe periods |
| health check | NEXORA's own `GET /health` through the Service returns `status: ok` | one attempt |
| stabilization | pods stayed Ready with no restart for the whole window | `STABILIZATION_SECONDS`, 15 s |

The worst case (90 + 15 + 15 = 120 s) equals the former single `ROLLOUT_TIMEOUT`, which now bounds only the
wait for a rollback. A crash, crash loop, OOMKilled, eviction or an image that can never be pulled rejects the
release at once; `ImagePullBackOff` and probe failures are judged against their deadlines.

Each rejection gets one class from `backend/services/rollout_classifier.py` (its docstring gives the exact
precedence): `startup_timeout`, `image_pull_failure`, `readiness_probe_failure`, `health_check_failure`,
`application_crash`, `crash_loop_backoff`, `resource_exhaustion`, `scheduling_failure`,
`infrastructure_failure`, `stabilization_timeout`, or `healthy`. Only pods of the new ReplicaSet are judged,
and events count only while the condition they describe still holds. The release response carries
`failure_class` and `failure` (message, evidence lines, phase, deadlines, timings, restarts); `cause` keeps its
old values (`TimeoutError` for an expired deadline, `RuntimeError` otherwise). The record is stored as an
operation receipt of the failed deployment row and returned by `/api/deployment-history` and
`/api/rollback-history`; no schema change was needed.

### Running rollout trials on the VM

`scripts/measure_rollout_trials.py` runs against the `nexora-ablation` namespace only. It needs the namespace
and experiment RBAC (`kubernetes/platform/ablation.yaml`) and the healthy `fixture` Deployment it copies
(`kubernetes/platform/ablation-fixture.yaml`). Each run creates its own `rollout-trial-<run id>` Deployment,
Service and ConfigMap and deletes them at the end (`--keep-fixture` keeps them). Trials inject faults: do not
run them during a demo or while another release is in progress.

The runner is a Pod in `nexora`, so it must satisfy the Kyverno workload policy there (digest-pinned image,
non-root, no capabilities, limits); `kubernetes/platform/rollout-trials-pod.yaml` does. Both manifests take the
running platform image (`PLATFORM_IMAGE`). Change the runner's arguments in the manifest for other variations.

```bash
gcloud compute ssh nexora-vm --zone asia-south1-b --tunnel-through-iap
IMAGE=$(sudo k3s kubectl -n nexora get deploy nexora-backend -o jsonpath='{.spec.template.spec.containers[0].image}')
sudo k3s kubectl apply -f kubernetes/platform/ablation.yaml
sed "s|PLATFORM_IMAGE|$IMAGE|" kubernetes/platform/ablation-fixture.yaml | sudo k3s kubectl apply -f -
sudo k3s kubectl -n nexora-ablation rollout status deploy/fixture
sed "s|PLATFORM_IMAGE|$IMAGE|" kubernetes/platform/rollout-trials-pod.yaml | sudo k3s kubectl apply -f -
sudo k3s kubectl -n nexora logs -f rollout-trials                # one line per trial; TRIALS_EXIT at the end
sudo k3s kubectl -n nexora cp rollout-trials:/tmp/trials ./rollout-trials
sudo k3s kubectl -n nexora delete pod rollout-trials
```

Copy the run directory into `docs/research/rollout-trials/` in the repository (one new directory per run; never
replace an existing one) and summarize it:

```bash
python -m scripts.summarize_rollout_trials docs/research/rollout-trials/<run id>
```

Useful variations (one factor per run):

| Option | Effect |
| --- | --- |
| `--legacy-12s-deadline` | the historical protocol: one 12 s deadline, no startupProbe, no stability window |
| `--scenarios healthy,slow_start,readiness,crash,image_pull,oom,unschedulable` | adds a healthy slow starter (`--slow-start-seconds`, default 60) and resource/scheduling faults |
| `--inference-load` | bounded concurrent Ollama generate loop during each trial; pass `--env OLLAMA_URL=... --env OLLAMA_MODEL=...` with the backend's values to `kubectl run`. Request counts are recorded per trial |
| `--image-pull-policy Always` / `--uncached` | pull policy of the candidate; `--uncached` only labels the run and is valid only if the image was removed from the node (`sudo k3s crictl rmi <image>`) before each trial. The observed cache state (`Pulled` event) is recorded either way |
| `--observe-rejected-seconds` | how long a rejected healthy candidate is still observed to measure its real time-to-ready (default 180) |

The summary reports the confusion matrix, false rejection and false acceptance rates with Wilson 95% intervals,
per-scenario class accuracy, recovery duration, and downtime only for runs with `--availability-probe`.

## Fenced writes, recovery outcomes and interrupted operations

**Status: tested with fakes and command doubles; in live use since 16 Dec 2026.** The platform deploys checked
live on 16–17 Dec (`665eb7d`, revision 35; `57bf0db`, revision 36; `51eb642`) succeeded; in them fence tokens were
claimed, the last verified release was chosen as the rollback target and `started` journal entries were written.
They succeeded, so no fenced rollback or restore of the platform has run on the VM. **None of the drills below has
been run on the VM yet.**

### Fencing

Every mutating write made under the `nexora-operation-lock` Lease proves ownership at write time
(`backend/services/fencing.py`, `scripts/ci/platform_lease.py`):

1. **Renew first.** The Lease is read and replaced with its `resourceVersion`; a Lease that is gone, held by
   another holder, already expired or replaced meanwhile ends the operation as `fenced_out`. The backend also
   renews every third of the Lease duration while it verifies a rollout (`keep_alive`), so long operations never
   let it lapse. The Lease holder is unique per operation.
2. **Fence token on the Deployment.** When an operation starts it stamps `nexora.io/fence` (the previous value
   plus one) and `nexora.io/fence-holder` on each Deployment it will touch, conditioned on the
   `resourceVersion` it read. The token lives on the Deployment because the Lease is deleted on release.
3. **Conditioned writes.** Each release, rollback and restore patch starts with JSON-patch `test` operations on
   the token and holder and, for a rollback or restore, on `metadata.generation` equal to the generation this
   operation's own write produced (the platform deploy records it after its apply). The API server evaluates
   them atomically with the change: a newer token means `fenced_out`, a newer generation under our token means
   someone deployed over us and recovery stops as `superseded_by_newer_deployment` without overwriting it.
4. **Release** of the platform Lease is a `kubectl delete --raw` with `uid` and `resourceVersion` preconditions,
   so a Lease taken over between the read and the delete is never removed.

Residual window: the platform's `kubectl apply` of `platform.yaml` is not itself conditioned; it runs immediately
after a successful renewal, and a renewed Lease cannot be taken over before it expires (3300 s).

### Outcomes (existing string fields, no migration)

| Outcome | Where | Meaning |
| --- | --- | --- |
| `recovered` | `rollback_events.status` | restore applied and accepted by the phased verifier (startup, readiness, stability) |
| `rollback_failed` | `rollback_events.status`, platform `recovery` | restore applied but rejected, or the write failed |
| `superseded_by_newer_deployment` | both | the Deployment changed after our own write; left in place |
| `fenced_out` | both, and release `status` | another operation owns the Deployment; nothing written or restored |
| `interrupted` | both | the process died mid-operation; found later, reported with what runs, never redeployed |

A release the verifier accepted is never rolled back because its outcome could not be recorded: the database
write is retried, then appended to `data/release-outcomes.jsonl` and written by the recovery sweep, idempotently
(an `OperationReceipt` per outcome). The sweep runs at backend startup and every `RECOVERY_SWEEP_SECONDS`; it marks
`rollback_events` rows `attempting` for longer than `INTERRUPTED_AFTER_SECONDS` (and not under a live Lease for
their Deployment) as `interrupted`.

On the VM, the deploy journals a `started` entry before its first mutation. A run killed with SIGKILL (Cloud
Build's kill 900 s after TERM) leaves it unfinished; the next deploy, holding the VM flock, records it as
`interrupted` with the images running now and takes over the Lease that run left instead of waiting 55 minutes.
A TERM still runs the trap: fenced rollback, phased verification (`scripts/ci/verify_recovery.py`), record.

### Drills to run on the VM (not yet run)

Run as root on the VM with `export KUBECONFIG=/etc/rancher/k3s/k3s.yaml`, outside a Cloud Build deploy.

```bash
# 1. Two simultaneous releases: exactly one proceeds, the other exits 75 (busy) before any change.
S=/opt/nexora/releases/current; H1="drill:a:$(date +%s)"; H2="drill:b:$(date +%s)"
python3 $S/scripts/ci/platform_lease.py acquire "$H1" & python3 $S/scripts/ci/platform_lease.py acquire "$H2"; wait
kubectl -n nexora get lease nexora-operation-lock -o jsonpath='{.spec.holderIdentity}{"\n"}'

# 2. Fence claim and a stale writer: claim as H1, then a write with an older token must be refused (HTTP 422).
mkdir -p /tmp/drill && python3 $S/scripts/ci/platform_lease.py fence "$H1" /tmp/drill nexora-frontend
kubectl -n nexora get deploy nexora-frontend -o jsonpath='{.metadata.annotations.nexora\.io/fence}{"\n"}'
kubectl -n nexora patch deploy nexora-frontend --type=json \
  -p '[{"op":"test","path":"/metadata/annotations/nexora.io~1fence","value":"0"},{"op":"add","path":"/metadata/annotations/drill","value":"x"}]'
#    expected: "the server rejected our request" and no drill annotation

# 3. Superseded: record the generation, change the Deployment, then the fenced restore must exit 3.
kubectl -n nexora get deploy nexora-frontend -o jsonpath='{.metadata.generation}' > /tmp/drill/nexora-frontend.generation
python3 $S/scripts/ci/platform_release.py plan nexora-frontend ui /tmp/drill
kubectl -n nexora rollout restart deploy/nexora-frontend   # the "operator" change (new generation)
python3 $S/scripts/ci/platform_release.py restore nexora-frontend /tmp/drill "$H1"; echo "exit $?"   # expected 3

# 4. Precondition release; then release a Lease another holder owns (must report held_by_other).
python3 $S/scripts/ci/platform_lease.py release "$H1"
python3 $S/scripts/ci/platform_lease.py acquire "$H2" && python3 $S/scripts/ci/platform_lease.py release "$H1"
python3 $S/scripts/ci/platform_lease.py release "$H2"

# 5. SIGKILL then next deploy: start a deploy, `kill -9` its deploy_on_vm.sh process during "== rollout",
#    then run the next deploy and expect '"took_over_dead"' in its log and an "interrupted" platform release
#    (GET /api/platform-releases) naming the images that were running.
```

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
