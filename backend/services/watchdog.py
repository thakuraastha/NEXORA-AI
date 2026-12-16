"""Intelligent application watchdog: supervision of NEXORA's own workflows and dependencies.

Each check returns findings; every finding is deduplicated into one OperationalEvent per key and
grouped by correlation_key. A finding with a Level 1 recovery (deterministic, safe, idempotent) is
retried with exponential backoff, at most MAX_ATTEMPTS times; after that - or when no safe action
exists - it escalates to incident memory (and, for a managed Deployment, to self-healing).
Correlation signals (Kubernetes Warning events, Argo CD sync/health) are recorded the same way but never
escalate: they only join the incident or self-healing run already open for their correlation group.

Ownership boundaries prevent conflicting controllers:
* Kubernetes probes restart containers; the watchdog never deletes or restarts platform pods.
* Argo Rollouts owns canary aborts and Argo CD owns drift; the watchdog only reads them.
* Self-healing owns Deployment remediation (approval-gated); the watchdog only opens runs.
* The platform deploy owns the operation Lease; the watchdog only clears an expired one.
A single leader runs the loop (file lock on the data volume) so replicas never act twice.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import re
import threading
import time

from prometheus_client import Counter, Gauge
from sqlalchemy import select

from backend.core.config import settings
from backend.models.tables import GenerationJob, Heartbeat, OperationalEvent
from backend.services.alert_service import open_peer
from backend.services.watchdog_kinds import KINDS

LOG = logging.getLogger("nexora.watchdog")
MAX_ATTEMPTS = 3
BACKOFF_BASE = 30  # seconds: 30, 60, 120 between Level 1 attempts
CHECK_OK = Gauge("nexora_watchdog_check_ok", "1 when the watchdog check found no problem", ["check"])
CHECK_RUN = Gauge("nexora_watchdog_last_cycle_timestamp", "Unix time of the last completed watchdog cycle")
RECOVERIES = Counter("nexora_watchdog_recoveries_total", "Watchdog recovery attempts", ["check", "level", "outcome"])
HEARTBEAT_AGE = Gauge("nexora_heartbeat_age_seconds", "Seconds since a supervised activity reported", ["name"])
BACKUP_BYTES = Gauge("nexora_backup_bytes", "Size of the last verified backup", ["part"])
CI_RATIO = Gauge("nexora_ci_success_ratio", "Share of the last 30 completed CI runs that succeeded")
CI_DURATION = Gauge("nexora_ci_mean_duration_seconds", "Mean duration of the last 30 completed CI runs")
CI_RUNS = Gauge("nexora_ci_recent_runs", "Last 30 completed CI runs by conclusion", ["conclusion"])
HEARTBEAT_LATE = Gauge("nexora_heartbeat_overdue", "1 when a heartbeat missed its deadline", ["name"])
EVENT_WINDOW_SECONDS = 900  # Kubernetes Warning events older than this are history, not a current signal
PROBE_SETTLED_SECONDS = 120  # a Ready pod whose last probe failure is older than this has recovered
EVENT_LIMIT = 50  # at most this many Warning-event signals per cycle (the most recent win)
ARGOCD_LIMIT = 50
ARGOCD_UNHEALTHY = {"Degraded", "Missing"}
REPLICASET_SUFFIX = re.compile(r"-[a-z0-9]{8,10}$")


def now():
    return datetime.now(timezone.utc)


def aware(value):
    return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)


@dataclass
class Finding:
    check: str
    key: str
    summary: str
    severity: str = "warning"
    correlation: str = ""
    evidence: dict = field(default_factory=dict)
    recover: object = None  # Level 1 action: callable returning a short result string, or None
    escalate_to_healing: tuple | None = None  # (namespace, deployment) for Level 2/3 self-healing
    signal: bool = False  # correlation context only: joins an open group, never recovers or escalates
    log: str = ""  # evidence the escalation diagnoses instead of summary + evidence (e.g. a CI run's failed step)
    hold: bool = False  # recorded and visible, below its escalation threshold: no action yet (re-judged every cycle)


# ----------------------------------------------------------------------------- checks


def check_generation_jobs(db, cfg, **_):
    """Stalled generation: no heartbeat within its deadline, or running past the generation deadline."""
    findings, moment = [], now()
    for job in db.scalars(select(GenerationJob).where(GenerationJob.status.in_(["running", "validating", "saving"]))):
        quiet = (moment - aware(job.updated_at)).total_seconds()
        running = (moment - aware(job.created_at)).total_seconds()
        if quiet > cfg.watchdog_job_heartbeat_seconds or running > cfg.watchdog_generation_deadline_seconds:
            def cancel(job_id=job.id):
                from backend.services import transitions

                row = db.get(GenerationJob, job_id)
                if row:
                    # The worker checks cancellation before committing, so no partial project is saved.
                    message = "Cancelled by watchdog: generation stalled"
                    try:
                        transitions.change(db, row, "cancelled", actor="system:watchdog", reason=message,
                                           expected={"running", "validating", "saving"}, message=message)
                    except transitions.TransitionConflict:
                        return "generation already finished"
                return "cancelled stalled generation"
            findings.append(Finding("generation_stalled", job.id, f"Generation {job.id} stalled ({int(quiet)} s without heartbeat, "
                                    f"{int(running)} s running)", "warning", f"generation/{job.id}",
                                    {"heartbeat_age_s": int(quiet), "running_s": int(running)}, cancel))
    return findings


def check_worker(db, cfg, worker_alive=None, restart_worker=None, **_):
    """Queued jobs waiting while no worker thread is alive."""
    from backend.services import job_service

    alive = worker_alive() if worker_alive else job_service.worker_running()
    oldest = db.scalar(select(GenerationJob.created_at).where(GenerationJob.status == "queued").order_by(GenerationJob.created_at))
    if alive or oldest is None or (now() - aware(oldest)).total_seconds() < 120:
        return []
    return [Finding("worker_down", "generation-worker", "Generation worker is not running while jobs are queued", "critical",
                    "worker/generation", {"oldest_queued_s": int((now() - aware(oldest)).total_seconds())},
                    lambda: (restart_worker or job_service.start_worker)() or "restarted generation worker")]


def check_ollama(db, cfg, http=None, **_):
    """AI runtime reachable and answering within its timeout; circuit breaker state included."""
    import httpx

    from backend.services.llm_service import OLLAMA

    get = http or httpx.get
    try:
        response = get(cfg.ollama_url.rstrip("/") + "/api/version", timeout=5)
        reachable = response.status_code == 200
        detail = {"status": response.status_code}
    except Exception as exc:
        reachable, detail = False, {"error": type(exc).__name__}
    if not reachable:
        # Probe failures count toward the inference circuit: callers fail fast (and diagnosis falls back
        # to deterministic rules) instead of each request waiting out a connection timeout.
        OLLAMA.failure()
    detail["circuit"] = OLLAMA.state()
    if reachable and detail["circuit"] != "open":
        return []
    reason = "unreachable" if not reachable else "circuit open after repeated inference timeouts"
    # Kubernetes owns Ollama's container lifecycle; diagnosis falls back to deterministic rules meanwhile.
    return [Finding("ollama_unavailable", "ollama", f"Ollama {reason}", "critical", "nexora/ollama", detail)]


MODEL_ANOMALY_WINDOW = 900  # seconds of model-output history a finding covers
LOOP_ESCALATE = 3  # recovered loops in the window after which the model counts as degraded


def check_model_output(db, cfg, anomalies=None, **_):
    """FC-3: looping and malformed model output (llm_service.note_output_anomaly), one event per kind and model.

    A loop Ollama stopped and the repeat-penalty retry recovered is the Level 1 recovery already done in-line: it is
    recorded and visible but held below LOOP_ESCALATE loops in the window. A loop the retry did not recover, repeated
    loops, or malformed output (never accepted; callers fall back to deterministic rules or fail) escalate at once.
    Events resolve once the window holds no anomaly."""
    from backend.services.llm_service import output_anomalies

    items = output_anomalies(MODEL_ANOMALY_WINDOW) if anomalies is None else anomalies
    groups = {}
    for item in items:
        groups.setdefault((item["kind"], item["model"]), []).append(item)
    findings, minutes = [], MODEL_ANOMALY_WINDOW // 60
    for (kind, model), group in groups.items():
        recovered = sum(1 for item in group if item["recovered"])
        evidence = {"model": model, "count": len(group), "recovered": recovered, "not_recovered": len(group) - recovered,
                    "window_s": MODEL_ANOMALY_WINDOW, "latest": group[-1]["detail"],
                    "details": sorted({item["detail"] for item in group})[:5]}
        if kind == "loop":
            summary = (f"Model {model} looped {len(group)} time(s) in {minutes} min (stopped at Ollama's repeat limit); "
                       f"{recovered} recovered by the repeat-penalty retry, {len(group) - recovered} not")
            hold = recovered == len(group) and len(group) < LOOP_ESCALATE
        else:
            summary = (f"Model {model} returned malformed output {len(group)} time(s) in {minutes} min "
                       f"({group[-1]['detail']}); it was rejected, never used")
            hold = False
        findings.append(Finding(f"model_output_{kind}", model, summary, "warning", "nexora/ollama", evidence, hold=hold))
    return findings


def check_vector_store(db, cfg, **_):
    """ChromaDB answers a bounded query (runbook retrieval and incident memory depend on it)."""
    result = {}

    def probe():
        try:
            from rag.retriever import store

            result["count"] = store()._collection.count()
        except Exception as exc:
            result["error"] = type(exc).__name__

    thread = threading.Thread(target=probe, daemon=True)
    thread.start()
    thread.join(timeout=10)
    if thread.is_alive():
        result["error"] = "timeout after 10 s"
    if "error" in result or not result.get("count"):
        return [Finding("vector_store_unavailable", "chromadb", "ChromaDB unavailable or runbook index empty", "critical",
                        "nexora/chromadb", result)]
    return []


def check_kubernetes(db, cfg, cluster=None, **_):
    """Validation Jobs that failed or overran, expired operation leases, stuck Deployments."""
    from backend.services.kubernetes_service import WatchdogCluster

    findings = []
    k = cluster or WatchdogCluster()
    for job in k.validation_jobs():
        name, status = job["metadata"]["name"], job.get("status", {})
        started = status.get("startTime")
        age = (now() - datetime.fromisoformat(started.replace("Z", "+00:00"))).total_seconds() if started else 0
        failed = status.get("failed", 0) > 0 and not status.get("active")
        overran = status.get("active") and age > cfg.validation_timeout_seconds + 120
        if failed or overran:
            findings.append(Finding("validation_job_stuck", name, f"Validation job {name} {'failed' if failed else 'overran'} "
                                    f"({int(age)} s)", "warning", f"{cfg.validation_namespace}/{name}",
                                    {"age_s": int(age), "failed": status.get("failed", 0)},
                                    lambda n=name: k.delete_validation_job(n) or f"deleted job {n}"))
    lease = k.operation_lease()
    if lease and k.lease_is_expired(lease):
        holder = (lease.get("spec") or {}).get("holderIdentity", "unknown")
        findings.append(Finding("lease_expired", "nexora-operation-lock", f"Operation lease held by {holder} has expired",
                                "warning", "nexora/operation-lease", {"holder": holder},
                                lambda: k.delete_expired_lease(lease) or "removed expired lease"))
    for namespace in [n.strip() for n in cfg.healing_namespaces.split(",") if n.strip()]:
        try:
            k.record_verified_revisions(namespace)  # "last verified healthy release" for Level 2 rollbacks
        except Exception as exc:
            LOG.warning("Verified revisions not recorded in %s: %s", namespace, type(exc).__name__)
        for item in k.stuck_deployments(namespace):
            findings.append(Finding("deployment_stuck", f"{namespace}/{item['name']}",
                                    f"Deployment {namespace}/{item['name']} exceeded its progress deadline", "critical",
                                    f"{namespace}/{item['name']}", item, escalate_to_healing=(namespace, item["name"])))
    return findings


def event_time(item):
    """When a Kubernetes event last happened (series, legacy lastTimestamp, events.k8s.io eventTime, creation)."""
    from backend.services.alert_service import parse_time

    for value in ((item.get("series") or {}).get("lastObservedTime"), item.get("lastTimestamp"), item.get("eventTime"),
                  (item.get("metadata") or {}).get("creationTimestamp")):
        try:
            parsed = parse_time(str(value)) if value else None
        except ValueError:
            continue
        if parsed:
            return aware(parsed)
    return None


def event_correlation(namespace, involved):
    """namespace/<owning Deployment> for a Pod or ReplicaSet of a Deployment, with the hash suffixes stripped
    exactly as alert correlation strips them - so a Warning event lands in the same group as an alert, a
    watchdog finding or a self-healing run about that workload. Any other object: namespace/<its name>."""
    from backend.services.alert_service import correlation_key

    kind, name = involved.get("kind") or "", involved.get("name") or "unknown"
    if kind == "Pod":
        return correlation_key({"namespace": namespace, "pod": name})
    if kind == "ReplicaSet":
        return correlation_key({"namespace": namespace, "deployment": REPLICASET_SUFFIX.sub("", name)})
    return f"{namespace}/{name}"


def check_kubernetes_events(db, cfg, cluster=None, **_):
    """Recent Warning events in the managed namespaces (platform + self-healing), as correlation signals.
    Repeats - the same reason on the same kind of object of one workload, across pod replacements - collapse
    into one signal; only the EVENT_LIMIT most recent from the last EVENT_WINDOW_SECONDS are kept."""
    from backend.services.kubernetes_service import WatchdogCluster

    k = cluster or WatchdogCluster()
    moment, recent = now(), []
    namespaces = dict.fromkeys([cfg.kube_namespace, *[n.strip() for n in cfg.healing_namespaces.split(",") if n.strip()]])
    for namespace in namespaces:
        readiness = None
        for item in k.warning_events(namespace):
            seen = event_time(item)
            if not (item.get("type") == "Warning" and seen and (moment - seen).total_seconds() <= EVENT_WINDOW_SECONDS):
                continue
            involved = item.get("involvedObject") or {}
            if item.get("reason") == "Unhealthy" and involved.get("kind") == "Pod" and hasattr(k, "pod_readiness"):
                # A failed probe is history once its pod is gone, or is Ready and has not failed a probe for
                # PROBE_SETTLED_SECONDS (every deploy's starting pods fail readiness briefly). A pod still
                # failing keeps producing fresh events and stays a signal.
                if readiness is None:
                    try:
                        readiness = k.pod_readiness(namespace)
                    except Exception:  # pods unreadable here: keep every probe failure as before
                        readiness = False
                name = involved.get("name")
                settled = (moment - seen).total_seconds() > PROBE_SETTLED_SECONDS
                if readiness is not False and (name not in readiness or (readiness[name] and settled)):
                    continue
            recent.append((seen, namespace, item))
    recent.sort(key=lambda entry: entry[0], reverse=True)
    groups = {}
    for seen, namespace, item in recent:
        involved = item.get("involvedObject") or {}
        kind, reason = involved.get("kind") or "Object", item.get("reason") or "Unknown"
        correlation = event_correlation(namespace, involved)
        key = f"{correlation}/{kind}/{reason}"
        if key not in groups:
            if len(groups) >= EVENT_LIMIT:
                continue
            groups[key] = {"correlation": correlation, "namespace": namespace, "kind": kind, "reason": reason,
                           "objects": [], "count": 0, "last_seen": seen.isoformat(),
                           "message": (item.get("message") or "")[:300]}
        group = groups[key]
        group["count"] += int((item.get("series") or {}).get("count") or item.get("count") or 1)
        name = involved.get("name") or "unknown"
        if name not in group["objects"] and len(group["objects"]) < 5:
            group["objects"].append(name)
    findings = []
    for key, group in groups.items():
        target = f"{group['kind'].lower()}/{group['objects'][0]}"
        more = f" (+{len(group['objects']) - 1} more)" if len(group["objects"]) > 1 else ""
        evidence = {k: v for k, v in group.items() if k != "correlation"}
        findings.append(Finding("kubernetes_warning", key, f"Kubernetes Warning {group['reason']} on {target}{more}: "
                                f"{group['message']}"[:300], "warning", group["correlation"], evidence, signal=True))
    return findings


def check_argocd(db, cfg, cluster=None, **_):
    """Argo CD Applications out of sync with Git, or Degraded/Missing, as correlation signals on argocd/<app>.
    Argo CD owns drift and its repair; this only reads. No Argo CD in the cluster (CRD absent): no signal."""
    from backend.services.kubernetes_service import WatchdogCluster

    k = cluster or WatchdogCluster()
    findings = []
    for app in (k.argocd_applications() or [])[:ARGOCD_LIMIT]:
        name = (app.get("metadata") or {}).get("name")
        if not name:
            continue
        status = app.get("status") or {}
        sync, health = status.get("sync") or {}, status.get("health") or {}
        evidence = {
            "sync_status": sync.get("status", "Unknown"), "health": health.get("status", "Unknown"),
            "revision": str(sync.get("revision") or "")[:64],
            "resources": [{"kind": r.get("kind"), "namespace": r.get("namespace", ""), "name": r.get("name"),
                           "status": r.get("status"), "health": (r.get("health") or {}).get("status")}
                          for r in status.get("resources") or []
                          if r.get("status") == "OutOfSync" or (r.get("health") or {}).get("status") in ARGOCD_UNHEALTHY][:10],
            "conditions": [str(c.get("message") or "")[:300] for c in status.get("conditions") or []][:5]}
        if evidence["sync_status"] == "OutOfSync":
            findings.append(Finding("argocd_out_of_sync", name, f"Argo CD application {name} is OutOfSync with Git",
                                    "warning", f"argocd/{name}", evidence, signal=True))
        if evidence["health"] in ARGOCD_UNHEALTHY:
            detail = (health.get("message") or "")[:200]
            findings.append(Finding("argocd_degraded", name, f"Argo CD application {name} health is {evidence['health']}"
                                    + (f": {detail}" if detail else ""), "warning", f"argocd/{name}", evidence, signal=True))
    return findings


def check_alert_records(db, cfg, alerts=None, **_):
    """Resolve recorded Alertmanager alerts that Prometheus no longer has firing or pending.

    Alertmanager's "resolved" notification is lost when the platform is down at that moment (the VM stops
    nightly), which left alerts recorded as firing for good (live 2 Dec: three from before the nightly stop).
    An alert counts as still active when Prometheus has one with the same name whose labels all match the
    recorded ones. When Prometheus cannot be read, nothing is resolved."""
    if alerts is None:
        import httpx

        response = httpx.get(cfg.prometheus_url + "/api/v1/alerts", timeout=8)
        response.raise_for_status()
        alerts = response.json()["data"]["alerts"]
    active = [a.get("labels") or {} for a in alerts if a.get("state") in {"firing", "pending"}]
    for event in db.scalars(select(OperationalEvent).where(OperationalEvent.source == "alertmanager",
                                                           OperationalEvent.status != "resolved")):
        recorded = event.labels_json or {}
        if not any(labels.get("alertname") == event.kind and all(recorded.get(k) == v for k, v in labels.items())
                   for labels in active):
            event.status, event.resolved_at = "resolved", now()
            LOG.info("Alert record %s resolved: %s is no longer active in Prometheus", event.id, event.kind)
    return []


def no_download(url):
    raise RuntimeError("artifact download not supported by this client")


def check_ci(db, cfg, github=None, **_):
    """GitHub Actions runs queued or running far past their usual duration (stuck CI), and the latest failed run
    per branch with what it failed at: GitHub's failed step and the STB-5 classification artifact of the run."""
    from backend.services.ci_runs import classify, failure_detail, failure_log

    if github is None:
        if not cfg.github_repository or not (cfg.github_ci_read_token or cfg.github_token):
            return []
        github = ActionsReader(cfg.github_repository, cfg.github_ci_read_token or cfg.github_token)
    findings = []
    runs = github.request("GET", "actions/runs", params={"per_page": 50}).get("workflow_runs", [])
    # A failure that executed no step tested nothing (GitHub could not start the run): not a CI failure.
    runs = classify(runs, lambda run_id: github.request("GET", f"actions/runs/{run_id}/jobs"))
    completed = [r for r in runs if r.get("status") == "completed"
                 and r.get("conclusion") not in {"skipped", "cancelled", "not_run"}][:30]
    if completed:
        CI_RATIO.set(sum(r.get("conclusion") == "success" for r in completed) / len(completed))
        durations = [(datetime.fromisoformat(r["updated_at"].replace("Z", "+00:00")) -
                      datetime.fromisoformat(r.get("run_started_at", r["created_at"]).replace("Z", "+00:00"))).total_seconds()
                     for r in completed]
        CI_DURATION.set(sum(durations) / len(durations))
        for conclusion in {r.get("conclusion") for r in completed}:
            CI_RUNS.labels(conclusion).set(sum(r.get("conclusion") == conclusion for r in completed))
    latest = {}
    for run in completed:
        latest.setdefault(run.get("head_branch"), run)
    for branch, run in latest.items():
        age = (now() - datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00"))).total_seconds()
        if run.get("conclusion") not in {"success", "neutral"} and age < 86400:
            detail = failure_detail(
                run, lambda run_id: github.request("GET", f"actions/runs/{run_id}/jobs"),
                lambda run_id: github.request("GET", f"actions/runs/{run_id}/artifacts", params={"per_page": 30}),
                getattr(github, "download", no_download))
            step = next((s for s in detail["failed_steps"] if s.get("step")), None)
            where = f" at {step['job']} / {step['step']}" if step else ""
            verdict = {"quality_gate": " (quality gate rejection)", "infrastructure": " (infrastructure failure)"}.get(
                detail["failure_class"], "")
            findings.append(Finding("ci_failed", f"branch/{branch}", f"Latest CI run on {branch} {run.get('conclusion')}"
                                    f"{where}{verdict}: {run.get('display_title', '')[:120]}", "warning", f"ci/{branch}",
                                    {"url": run.get("html_url"), "run_id": run.get("id"), "sha": run.get("head_sha", ""),
                                     "failed_step": step, "failure_class": detail["failure_class"],
                                     "classification": detail["classification"], "artifact": detail["artifact"],
                                     "sources": detail["sources"]},
                                    log=failure_log(run, detail)))
    for run in runs:
        if run.get("status") not in {"queued", "in_progress", "waiting"}:
            continue
        age = (now() - datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))).total_seconds()
        if age > cfg.watchdog_ci_deadline_seconds:
            findings.append(Finding("ci_stuck", str(run["id"]), f"Workflow run {run['id']} ({run.get('name')}) {run['status']} "
                                    f"for {int(age // 60)} min", "warning", f"ci/{run.get('head_branch')}",
                                    {"url": run.get("html_url"), "age_s": int(age)}))
    return findings


class ActionsReader:
    """GET-only GitHub Actions client for the CI check; it has no method that writes."""

    def __init__(self, repository, token):
        self.repository, self.token = repository, token

    def request(self, method, path, params=None):
        import httpx

        if method != "GET":
            raise ValueError("ActionsReader is read-only")
        response = httpx.get(f"https://api.github.com/repos/{self.repository}/{path}", params=params, timeout=20,
                             headers={"Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
                                      "X-GitHub-Api-Version": "2022-11-28"})
        response.raise_for_status()
        return response.json()

    def download(self, url, limit=None):
        """GET one artifact archive of this repository, bounded in size. GitHub answers with a redirect to its
        storage; httpx drops the Authorization header when a redirect leaves api.github.com."""
        import httpx

        from backend.services.ci_runs import MAX_ARTIFACT_BYTES

        if not str(url).startswith(f"https://api.github.com/repos/{self.repository}/actions/artifacts/"):
            raise ValueError("Only this repository's artifact archives are downloaded")
        limit, data = limit or MAX_ARTIFACT_BYTES, bytearray()
        with httpx.stream("GET", url, timeout=60, follow_redirects=True,
                          headers={"Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
                                   "X-GitHub-Api-Version": "2022-11-28"}) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > limit:
                    raise ValueError("Artifact archive exceeds the size limit")
        return bytes(data)


def check_heartbeats(db, cfg, **_):
    findings, moment = [], now()
    for beat in db.scalars(select(Heartbeat)):
        age = (moment - aware(beat.last_seen)).total_seconds()
        HEARTBEAT_AGE.labels(beat.name).set(age)
        if beat.name == "backup" and beat.status == "ok":
            for part in ("sqlite_bytes", "chroma_bytes"):
                if isinstance((beat.detail or {}).get(part), int):
                    BACKUP_BYTES.labels(part.removesuffix("_bytes")).set(beat.detail[part])
        late = age > beat.deadline_seconds or beat.status != "ok"
        HEARTBEAT_LATE.labels(beat.name).set(1 if late else 0)
        if late:
            findings.append(Finding("heartbeat_missed" if beat.status == "ok" else "heartbeat_failed", beat.name,
                                    f"{beat.name} {'reported failure' if beat.status != 'ok' else f'silent for {int(age)} s'} "
                                    f"(deadline {beat.deadline_seconds} s)", "critical", f"heartbeat/{beat.name}",
                                    {"age_s": int(age), "status": beat.status, **(beat.detail or {})}))
    return findings


def check_selftest(db, cfg, run_selftest=None, **_):
    """Business-logic synthetic test of NEXORA itself (not just HTTP 200)."""
    from backend.services.selftest import selftest

    result = (run_selftest or selftest)()
    if result["passed"]:
        return []
    failed = [c["name"] for c in result["checks"] if not c["passed"]]
    return [Finding("selftest_failed", "nexora-selftest", "Functional self-test failed: " + ", ".join(failed), "critical",
                    "nexora/backend", result)]


def check_incident_retention(db, cfg, **_):
    """Daily housekeeping, not a failure check: apply incident-memory retention (never produces findings)."""
    from backend.services import incident_service

    removed = incident_service.prune(db)
    if removed:
        LOG.info("Incident retention removed %s records", removed)
    return []


CHECKS = {
    "generation_jobs": (check_generation_jobs, 30),
    "worker": (check_worker, 30),
    "heartbeats": (check_heartbeats, 60),
    "ollama": (check_ollama, 60),
    "model_output": (check_model_output, 60),
    "vector_store": (check_vector_store, 120),
    "selftest": (check_selftest, 300),
    "kubernetes": (check_kubernetes, 60),
    "kubernetes_events": (check_kubernetes_events, 60),
    "argocd": (check_argocd, 120),
    "ci": (check_ci, 300),
    "alert_records": (check_alert_records, 120),
    "incident_retention": (check_incident_retention, 86400),
}


# ----------------------------------------------------------------------------- event handling


def event_key(check, key):
    return hashlib.sha256(f"watchdog/{check}/{key}".encode()).hexdigest()


def record(db, finding):
    """Deduplicate the finding into its event; a repeat refreshes it instead of creating another."""
    key = event_key(finding.check, finding.key)
    event = db.scalar(select(OperationalEvent).where(OperationalEvent.key == key, OperationalEvent.status != "resolved"))
    if event is None:
        event = OperationalEvent(source="watchdog", kind=finding.check, key=key, severity=finding.severity,
                                 correlation_key=finding.correlation or f"watchdog/{finding.check}", summary=finding.summary,
                                 evidence_json=finding.evidence, labels_json={"check": finding.check, "key": str(finding.key)})
        db.add(event)
    else:
        event.occurrences += 1
        event.summary, event.evidence_json, event.last_seen = finding.summary, finding.evidence, now()
    db.flush()
    return event


def act(db, event, finding, escalate):
    """Level 1 recovery with exponential backoff and an attempt budget, otherwise escalation."""
    moment = now()
    if finding.signal:
        join(db, event)
        db.flush()
        return
    if event.status == "escalated" or finding.hold:
        return
    if finding.recover and event.attempts < MAX_ATTEMPTS:
        if event.next_attempt_at and aware(event.next_attempt_at) > moment:
            return
        event.attempts += 1
        event.recovery_level, event.status = 1, "recovering"
        try:
            result = finding.recover()
            outcome = "applied"
        except Exception as exc:
            result, outcome = f"{type(exc).__name__}: {exc}"[:300], "failed"
        RECOVERIES.labels(finding.check, "1", outcome).inc()
        event.recovery_log = [*event.recovery_log, {"at": moment.isoformat(), "level": 1, "attempt": event.attempts,
                                                     "outcome": outcome, "result": result}]
        event.next_attempt_at = moment + timedelta(seconds=BACKOFF_BASE * 2 ** (event.attempts - 1))
        db.flush()
        return
    # No safe deterministic action, or the attempt budget is spent: escalate exactly once.
    event.status = "escalated"
    escalate(db, event, finding)
    db.flush()


def join(db, event):
    """A correlation signal takes the incident / self-healing run that is open for its group right now, and
    drops it once that group has closed; it never opens either itself. Re-evaluated every cycle."""
    peer = open_peer(db, event)
    event.incident_id, event.healing_run_id = (peer.incident_id, peer.healing_run_id) if peer else (None, None)


def escalate(db, event, finding):
    """Open (or join) the incident for this correlation group; hand managed Deployments to self-healing."""
    from backend.services import incident_service, severity
    from backend.services.rag_service import deterministic_diagnosis

    peer = open_peer(db, event)
    if peer is not None:  # correlated: one incident, no duplicate diagnosis
        event.incident_id, event.healing_run_id = peer.incident_id, peer.healing_run_id
    if finding.escalate_to_healing and event.healing_run_id is None:
        from backend.services import healing_service

        namespace, deployment = finding.escalate_to_healing
        runs = healing_service.detect(db, [{"labels": {"namespace": namespace, "deployment": deployment,
                                                       "alertname": "watchdog:" + finding.check}}], trigger="watchdog")
        if runs:  # the run records the incident from its evidence and links this event (link_events)
            event.healing_run_id = runs[0].id
            healing_service.schedule(runs[0].id)
    if event.incident_id is None and event.healing_run_id is None:
        log = finding.log or finding.summary + "\n" + "\n".join(f"{k}: {v}" for k, v in finding.evidence.items())
        diagnosis = deterministic_diagnosis(log, reason="watchdog escalation")
        incident = incident_service.record(db, signal=log, diagnosis=diagnosis, source="watchdog")
        sha = str(finding.evidence.get("sha") or "")
        found = incident_service.category(diagnosis)
        # A failed CI run is filed under what failed it (quality gate or infrastructure), not only "ci_failed".
        category = found if finding.check == "ci_failed" and found.startswith("ci_") else finding.check
        incident_service.enrich(db, incident, application=event.correlation_key,
                                category=category, confidence=diagnosis.get("confidence", ""),
                                commit_sha=sha if len(sha) == 40 else None)
        # The check's declared severity is one input, weighed with what the check measured and where it happened.
        scope, _, rest = event.correlation_key.partition("/")
        severity.assess(db, incident, namespace=scope, labels=[("watchdog check", finding.severity)],
                        signals=diagnosis.get("signals"), kind=finding.check,
                        branch=rest if scope == "ci" else None, ci_category=finding.evidence.get("category")
                        or (finding.evidence.get("classification") or {}).get("category"))
        event.incident_id = incident.id
    RECOVERIES.labels(finding.check, "escalated", "escalated").inc()
    LOG.warning("Watchdog escalated %s: %s", finding.check, finding.summary)


def resolve_cleared(db, check, active_keys):
    """Events of a check that no longer reports them are resolved (the failure has cleared)."""
    for event in db.scalars(select(OperationalEvent).where(OperationalEvent.source == "watchdog", OperationalEvent.kind.in_(check),
                                                           OperationalEvent.status != "resolved")):
        if event.key not in active_keys:
            event.status, event.resolved_at = "resolved", now()


def cycle(db, due=None, **dependencies):
    """Run the due checks once; returns {check: number of findings}. Never raises."""
    cfg, summary = settings(), {}
    for name, (check, _period) in CHECKS.items():
        if due is not None and name not in due:
            continue
        try:
            findings = check(db, cfg, **dependencies)
        except Exception as exc:
            LOG.warning("Watchdog check %s could not run: %s", name, type(exc).__name__)
            summary[name] = None
            continue
        CHECK_OK.labels(name).set(0 if findings else 1)
        active = set()
        for finding in findings:
            event = record(db, finding)
            active.add(event.key)
            act(db, event, finding, dependencies.get("escalate", escalate))
        # Everything this check can report but did not report this time has cleared.
        resolve_cleared(db, KINDS.get(name, {name}), active)
        db.commit()
        summary[name] = len(findings)
    try:
        from backend.services.reliability import publish

        publish(db)
    except Exception as exc:
        LOG.warning("Reliability figures not published: %s", type(exc).__name__)
    CHECK_RUN.set(time.time())
    return summary


def retire_heartbeat(db, name):
    """Stop supervising an activity: its heartbeat record and gauges go, and its open events resolve.
    For activities that ended for good, such as the heartbeat a failure-injection test registers."""
    beat = db.scalar(select(Heartbeat).where(Heartbeat.name == name))
    if beat is None:
        return False
    db.delete(beat)
    for event in db.scalars(select(OperationalEvent).where(OperationalEvent.correlation_key == f"heartbeat/{name}",
                                                           OperationalEvent.kind.in_({"heartbeat_missed", "heartbeat_failed"}),
                                                           OperationalEvent.status != "resolved")):
        event.status, event.resolved_at = "resolved", now()
    db.commit()
    for gauge in (HEARTBEAT_AGE, HEARTBEAT_LATE):
        try:
            gauge.remove(name)
        except KeyError:
            pass
    return True


def heartbeat(db, name, status="ok", detail=None, deadline_seconds=None):
    beat = db.get(Heartbeat, name) or Heartbeat(name=name)
    beat.status, beat.detail, beat.last_seen = status, detail or {}, now()
    if deadline_seconds:
        beat.deadline_seconds = deadline_seconds
    db.merge(beat)
    db.commit()


def run_forever(factory=None):
    """Leader-elected loop (file lock on the data volume); one cycle every 30 s, checks on their own periods."""
    import fcntl

    from backend.core.config import ROOT
    from backend.core.database import SessionLocal

    lock = (ROOT / "data/watchdog.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        LOG.info("Watchdog not started: another process is the leader")
        return
    from backend.core.telemetry import request_id

    last, cycles = {}, 0
    while True:
        moment = time.monotonic()
        due = {n for n, (_, period) in CHECKS.items() if moment - last.get(n, -1e9) >= period}
        cycles += 1
        # Cycle number plus start time stays unique across leader restarts.
        token = request_id.set(f"watchdog-{cycles}-{int(time.time())}")
        try:
            with (factory or SessionLocal)() as db:
                cycle(db, due)
                heartbeat(db, "watchdog", detail={"checks": sorted(due)}, deadline_seconds=180)
        except Exception as exc:
            LOG.warning("Watchdog cycle failed: %s", type(exc).__name__)
        finally:
            request_id.reset(token)
        last.update({n: moment for n in due})
        time.sleep(30)


def start():
    threading.Thread(target=run_forever, daemon=True, name="nexora-watchdog").start()
