"""Observed release-verification trials in the experiment namespace, never a human baseline.

Each trial patches a candidate (healthy or with one injected fault) into a fixture Deployment in the dedicated
nexora-ablation namespace, verifies it with the production release verifier (backend.services.rollout_verification)
and its production deadlines, records the classifier's decision and the pod/event evidence, and restores the previous
template whenever the candidate is rejected, as the release path does. A rejected healthy candidate is observed for a
bounded time first, so its real time-to-ready is known.

Every trial is appended as one JSON line to docs/research/rollout-trials/<UTC run id>/trials.jsonl. The run
directory is created exclusively: an existing run is never overwritten.

Preconditions (unchanged from the 24 November harness): the nexora-ablation namespace and RBAC
(kubernetes/platform/ablation.yaml), its healthy `fixture` Deployment whose app container serves the mounted
`source` volume, and NEXORA_ABLATION_NAMESPACE=nexora-ablation. See docs/KUBERNETES_VERIFICATION.md for commands.
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from backend.core.config import ROOT
from backend.services.rollout_classifier import (
    APPLICATION_CRASH, CRASH_LOOP_BACKOFF, HEALTHY, IMAGE_PULL_FAILURE, READINESS_PROBE_FAILURE, RESOURCE_EXHAUSTION,
    SCHEDULING_FAILURE, candidate_pods, classify, deployment_healthy, deployment_serving, pod_ready,
)
from backend.services.rollout_verification import RolloutDeadlines

OUTPUT_ROOT = ROOT / "docs/research/rollout-trials"
LEGACY_DEADLINE_SECONDS = 12  # the single deadline of run 20261124T170837Z; only with --legacy-12s-deadline
SOURCE = '''import os
import time
from fastapi import FastAPI
from fastapi.responses import JSONResponse
time.sleep(float(os.getenv('SLOW_START', '0')))
app=FastAPI()
@app.get('/health')
def health():
    return JSONResponse({'status':'ok' if os.getenv('FAULT')!='readiness' else 'injected'}, status_code=503 if os.getenv('FAULT')=='readiness' else 200)
'''

# scenario: (injected fault, expected outcome, classes that count as a correct classification)
SCENARIOS = {
    "healthy": ("none", "accept", {HEALTHY}),
    "slow_start": ("healthy application that sleeps before serving (--slow-start-seconds)", "accept", {HEALTHY}),
    "readiness": ("/health answers HTTP 503", "reject", {READINESS_PROBE_FAILURE}),
    # The first observation of a crashing container is either its non-zero exit or its back-off.
    "crash": ("process exits with ModuleNotFoundError at start", "reject", {APPLICATION_CRASH, CRASH_LOOP_BACKOFF}),
    "image_pull": ("image reference on a registry that does not resolve", "reject", {IMAGE_PULL_FAILURE}),
    "oom": ("allocates 512 MiB under a 64 MiB memory limit", "reject", {RESOURCE_EXHAUSTION}),
    "unschedulable": ("nodeSelector that no node matches", "reject", {SCHEDULING_FAILURE}),
}
DEFAULT_SCENARIOS = ("healthy", "readiness", "crash", "image_pull")
# The startupProbe budget the release path gives every application (rollback_service.deploy: 3 s x 30), on the
# fixture's named port. Not added in --legacy-12s-deadline mode, which reproduces the historical candidates.
STARTUP_PROBE = {"httpGet": {"path": "/health", "port": "http"}, "periodSeconds": 3, "failureThreshold": 30}


def schedule(scenarios, per_scenario, seed):
    """Seeded shuffled order, the same construction as the 24 November run (seed 42)."""
    order = [kind for kind in scenarios for _ in range(per_scenario)]
    random.Random(seed).shuffle(order)
    return order


def inject_fault(template, kind, *, marker, pull_policy=None, slow_start_seconds=60, startup_probe=True):
    """The candidate pod template for one trial. Pure: returns a modified copy."""
    if kind not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {kind}")
    candidate = copy.deepcopy(template)
    candidate.setdefault("metadata", {}).setdefault("annotations", {})["nexora.ai/trial"] = marker
    app = candidate["spec"]["containers"][0]
    if pull_policy:
        app["imagePullPolicy"] = pull_policy
    if startup_probe:
        app["startupProbe"] = copy.deepcopy(STARTUP_PROBE)
    env = [e for e in app.get("env") or [] if e.get("name") not in {"FAULT", "SLOW_START"}]
    if kind == "slow_start":
        env.append({"name": "SLOW_START", "value": str(slow_start_seconds)})
    elif kind == "readiness":
        env.append({"name": "FAULT", "value": "readiness"})
    elif kind == "crash":
        app["command"] = ["python", "-c", "raise ModuleNotFoundError('NEXORA controlled missing module fixture')"]
    elif kind == "image_pull":
        app["image"] = "registry.invalid/nexora/absent:" + marker.lower()
        app["imagePullPolicy"] = "Always"
    elif kind == "oom":
        app["command"] = ["python", "-c", "b = bytearray(512 * 1024 * 1024); import time; time.sleep(3600)"]
        app["resources"] = {"requests": {"memory": "32Mi"}, "limits": {"memory": "64Mi"}}
    elif kind == "unschedulable":
        candidate["spec"]["nodeSelector"] = {"nexora.ai/rollout-trial-no-such-node": "true"}
    if env:
        app["env"] = env
    else:
        app.pop("env", None)
    return candidate


def container_facts(snapshot):
    """Start time, restarts and observed image-cache state of the candidate's app container."""
    pods = candidate_pods(snapshot or {})
    started_at, restarts = None, 0
    for pod in pods:
        for status in (pod.get("status") or {}).get("containerStatuses") or []:
            restarts += int(status.get("restartCount") or 0)
            for which in ("state", "lastState"):
                state = status.get(which) or {}
                stamp = (state.get("running") or {}).get("startedAt") or (state.get("terminated") or {}).get("startedAt")
                if stamp and (started_at is None or str(stamp) < started_at):
                    started_at = str(stamp)
    names = {(p.get("metadata") or {}).get("name") for p in pods}
    cache = "unknown"
    for event in (snapshot or {}).get("events") or []:
        if (event.get("involvedObject") or {}).get("name") not in names or event.get("reason") != "Pulled":
            continue
        message = event.get("message") or ""
        if "already present on machine" in message:
            cache = "present"
        elif "Successfully pulled" in message:
            cache = "pulled"
    return {"container_started_at": started_at, "restart_count": restarts, "image_cache_observed": cache}


def bounded_events(snapshot, limit=30):
    return [{k: e.get(k) for k in ("type", "reason", "message", "count", "involvedObject", "lastTimestamp")}
            for e in ((snapshot or {}).get("events") or [])[-limit:]]


def downtime(samples, interval):
    """Seconds without a successful answer, from (seconds since patch, ok) samples taken every `interval`.
    A failed sample counts until the next sample (or one interval for the last one)."""
    total = longest = current = 0.0
    for index, (at, ok) in enumerate(samples):
        span = (samples[index + 1][0] - at) if index + 1 < len(samples) else interval
        if ok:
            current = 0.0
            continue
        total += span
        current += span
        longest = max(longest, current)
    return {"downtime_seconds": round(total, 3), "longest_outage_seconds": round(longest, 3)}


class AvailabilityProbe:
    """Polls a check (the fixture Service's /health) during a trial. Only when it runs is downtime reported."""

    def __init__(self, check, interval=0.5, clock=time.monotonic):
        self.check, self.interval, self.clock = check, interval, clock
        self.samples, self.stop_event, self.thread, self.start = [], threading.Event(), None, None

    def __enter__(self):
        self.start = self.clock()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self

    def _run(self):
        while not self.stop_event.is_set():
            try:
                ok = bool(self.check())
            except Exception:
                ok = False
            self.samples.append((round(self.clock() - self.start, 3), ok))
            self.stop_event.wait(self.interval)

    def __exit__(self, *exc):
        self.stop_event.set()
        self.thread.join(timeout=10)

    def report(self):
        return {"measured": True, "interval_seconds": self.interval, "samples": len(self.samples),
                "failed_samples": sum(not ok for _, ok in self.samples), **downtime(self.samples, self.interval)}


class InferenceLoad:
    """A bounded concurrent loop of model requests while a trial runs: `concurrency` workers send requests until
    the trial ends or `max_requests` have been sent in total."""

    def __init__(self, send, concurrency=2, max_requests=50):
        self.send, self.concurrency, self.max_requests = send, concurrency, max_requests
        self.lock = threading.Lock()
        self.sent = self.ok = self.failed = 0
        self.stop_event, self.threads = threading.Event(), []

    def _worker(self):
        while not self.stop_event.is_set():
            with self.lock:
                if self.sent >= self.max_requests:
                    return
                self.sent += 1
            try:
                self.send()
                success = True
            except Exception:
                success = False
            with self.lock:
                if success:
                    self.ok += 1
                else:
                    self.failed += 1

    def __enter__(self):
        self.threads = [threading.Thread(target=self._worker, daemon=True) for _ in range(self.concurrency)]
        for thread in self.threads:
            thread.start()
        return self

    def __exit__(self, *exc):
        self.stop_event.set()
        for thread in self.threads:
            thread.join(timeout=360)

    def report(self):
        # A request still in flight at the end is counted as sent but neither ok nor failed.
        return {"enabled": True, "concurrency": self.concurrency, "max_requests": self.max_requests,
                "requests_sent": self.sent, "requests_ok": self.ok, "requests_failed": self.failed}


def ollama_sender(timeout=300):
    """One small non-streamed generate request against the configured Ollama (OLLAMA_URL / OLLAMA_MODEL)."""
    import httpx
    from backend.core.config import settings

    cfg = settings()
    url = cfg.ollama_url.rstrip("/") + "/api/generate"
    body = {"model": cfg.ollama_model, "prompt": "Write a Python function that adds two numbers.", "stream": False,
            "options": {"num_predict": 64}}

    def send():
        response = httpx.post(url, json=body, timeout=timeout)
        response.raise_for_status()

    return send, cfg.ollama_model


class RunWriter:
    """docs/research/rollout-trials/<run id>/: run.json at the start, one line per trial, run-complete.json at
    the end. Created exclusively, so an earlier run is never overwritten."""

    def __init__(self, root, run_id):
        self.directory = Path(root) / run_id
        self.directory.mkdir(parents=True, exist_ok=False)
        self.trials = self.directory / "trials.jsonl"

    def write_config(self, config):
        with (self.directory / "run.json").open("x") as handle:
            json.dump(config, handle, indent=2)

    def append(self, record):
        with self.trials.open("a") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
            handle.flush()

    def complete(self, summary):
        with (self.directory / "run-complete.json").open("x") as handle:
            json.dump(summary, handle, indent=2)


def build_record(*, trial, kind, run_id, decision, classification, timings, snapshot, deadlines, options, legacy,
                 time_to_ready=None, time_to_ready_source=None, recovery=None, inference=None, availability=None,
                 detection_seconds=None):
    """One JSONL row. Pure, so the record layout is tested without a cluster."""
    fault, expected, classes = SCENARIOS[kind]
    accepted = decision == "accept"
    return {
        "run_id": run_id,
        "trial": trial,
        "scenario": kind,
        "injected_fault": fault,
        "expected_outcome": expected,
        "expected_classes": sorted(classes),
        "decision": decision,
        "decision_correct": decision == expected,
        "classifier": classification,
        "class_correct": classification["failure_class"] in classes,
        "deadline_mode": "legacy_single_12s" if legacy else "production_phased",
        "deadlines": deadlines,
        "detection_seconds": detection_seconds,
        "timings": timings,
        **container_facts(snapshot),
        "time_to_ready_seconds": time_to_ready if time_to_ready is not None else (
            timings.get("ready") if accepted else None),
        "time_to_ready_source": time_to_ready_source or ("verification" if accepted and "ready" in timings else None),
        "events": bounded_events(snapshot),
        "image_pull_policy": options.get("image_pull_policy"),
        "image_cache_configured": options.get("image_cache"),
        "resource_profile": options.get("resource_profile"),
        "inference_load": inference or {"enabled": False},
        "availability": availability or {"measured": False},
        "recovery": recovery,
    }


def observe_until_ready(kube, name, start, limit, poll=2.0, clock=time.monotonic, sleep=time.sleep):
    """After a rejection: seconds from the patch until the candidate is Ready and the rollout converged, or None
    if that does not happen within `limit` seconds of the patch. Never patches anything."""
    while clock() - start < limit:
        try:
            snap = kube.rollout_snapshot(name)
        except Exception:
            snap = None
        if snap:
            pods = candidate_pods(snap)
            if deployment_healthy(snap["deployment"]) and pods and all(pod_ready(p) for p in pods):
                return round(clock() - start, 4), snap
        sleep(poll)
    return None, None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenarios", default=",".join(DEFAULT_SCENARIOS),
                        help=f"comma-separated subset of {', '.join(SCENARIOS)}")
    parser.add_argument("--trials-per-scenario", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--legacy-12s-deadline", action="store_true",
                        help="reproduce the historical single 12 s deadline (no phases, no stability window)")
    parser.add_argument("--image-pull-policy", choices=["IfNotPresent", "Always", "Never"], default="IfNotPresent")
    parser.add_argument("--uncached", action="store_true",
                        help="record the image cache as uncached; only valid if the operator removed the fixture image "
                             "from the node before each trial (the harness cannot remove images itself)")
    parser.add_argument("--inference-load", action="store_true",
                        help="run a bounded concurrent Ollama generate loop during each trial")
    parser.add_argument("--inference-concurrency", type=int, default=2)
    parser.add_argument("--inference-max-requests", type=int, default=20)
    parser.add_argument("--resource-profile", default="unspecified",
                        help="label recorded with every trial, e.g. 'e2-standard-4, k3s single node'")
    parser.add_argument("--availability-probe", action="store_true",
                        help="poll the fixture Service /health during each trial and report downtime")
    parser.add_argument("--probe-interval", type=float, default=0.5)
    parser.add_argument("--observe-rejected-seconds", type=float, default=180,
                        help="how long to keep observing a rejected healthy candidate for its time-to-ready")
    parser.add_argument("--slow-start-seconds", type=float, default=60)
    parser.add_argument("--output-root", type=Path, default=OUTPUT_ROOT)
    parser.add_argument("--keep-fixture", action="store_true", help="do not delete the trial Deployment at the end")
    args = parser.parse_args(argv)
    args.scenarios = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    unknown = [s for s in args.scenarios if s not in SCENARIOS]
    if unknown:
        parser.error(f"unknown scenarios: {', '.join(unknown)}")
    return args


def run(argv=None):  # pragma: no cover - needs the live experiment namespace
    import os
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.core.database import Base
    from backend.models.tables import RollbackEvent
    from backend.services.rollback_service import claim, restore, wait_healthy
    from backend.services.rollout_verification import verify_rollout
    from scripts.run_ablations import NAMESPACE, controller

    args = parse_args(argv)
    if os.getenv("NEXORA_ABLATION_NAMESPACE") != NAMESPACE:
        raise RuntimeError("Explicit experiment namespace required: NEXORA_ABLATION_NAMESPACE=" + NAMESPACE)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = "rollout-trial-" + run_id.lower()
    deadlines = RolloutDeadlines(LEGACY_DEADLINE_SECONDS, 0, 0) if args.legacy_12s_deadline \
        else RolloutDeadlines.from_settings()
    options = {
        "image_pull_policy": args.image_pull_policy,
        "image_cache": "uncached (operator asserted the image was removed from the node before each trial)"
        if args.uncached else "warm (the fixture image is already on the node; not removed between trials)",
        "resource_profile": args.resource_profile,
    }
    writer = RunWriter(args.output_root, run_id)
    send, model = ollama_sender() if args.inference_load else (None, None)
    writer.write_config({
        "run_id": run_id, "started_at": datetime.now(timezone.utc).isoformat(), "namespace": NAMESPACE,
        "fixture": name, "scenarios": args.scenarios, "trials_per_scenario": args.trials_per_scenario,
        "seed": args.seed, "deadline_mode": "legacy_single_12s" if args.legacy_12s_deadline else "production_phased",
        "deadlines": deadlines.as_dict(), "options": options,
        "inference_load": {"enabled": args.inference_load, "model": model, "concurrency": args.inference_concurrency,
                           "max_requests_per_trial": args.inference_max_requests},
        "availability_probe": {"enabled": args.availability_probe, "interval_seconds": args.probe_interval},
        "observe_rejected_seconds": args.observe_rejected_seconds,
        "scope": "Single-node controller fixture in nexora-ablation; not production MTTR or human performance",
        "definitions": {
            "detection_seconds": "Patch until the verifier accepted or rejected the candidate",
            "time_to_ready_seconds": "Patch until the candidate was Ready and the rollout converged (also measured "
                                     "for a rejected healthy candidate, by continued observation)",
            "recovery_seconds": "Patch until the restored previous template was Ready and passed /health; includes "
                                "detection and, for a rejected healthy candidate, the observation time",
            "downtime_seconds": "Only with --availability-probe: time the fixture Service did not answer /health",
        },
    })
    with tempfile.TemporaryDirectory() as directory:
        kube = controller(Path(directory))
        kube.lock_namespace = NAMESPACE  # the experiment identity may hold Leases only in its own namespace
        kube.rollout_timeout = 45
        base = kube.raw("fixture")
        image = base["spec"]["template"]["spec"]["containers"][0]["image"]
        kube.core.create_namespaced_config_map(NAMESPACE, {"metadata": {"name": name},
                                                           "data": {"main.py": SOURCE, "__init__.py": ""}},
                                               _request_timeout=10)
        spec = copy.deepcopy(base["spec"])
        spec.update(replicas=1, selector={"matchLabels": {"app": name}}, progressDeadlineSeconds=90,
                    strategy={"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 0, "maxSurge": 1}})
        spec["template"]["metadata"] = {"labels": {"app": name}}
        spec["template"]["spec"]["volumes"] = [{"name": "source", "configMap": {"name": name}}]
        spec["template"]["spec"]["containers"][0]["image"] = image
        spec["template"]["spec"]["containers"][0]["imagePullPolicy"] = args.image_pull_policy
        kube.apps.create_namespaced_deployment(NAMESPACE, {"apiVersion": "apps/v1", "kind": "Deployment",
                                                           "metadata": {"name": name}, "spec": spec},
                                               _request_timeout=10)
        kube.core.create_namespaced_service(NAMESPACE, {"metadata": {"name": name}, "spec": {
            "selector": {"app": name}, "ports": [{"name": "http", "port": 8000, "targetPort": "http"}]}},
            _request_timeout=10)
        engine = create_engine("sqlite:///" + str(Path(directory) / "trials.sqlite"))
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine, expire_on_commit=False)

        def service_health():
            response = kube.core.connect_get_namespaced_service_proxy_with_path(
                name + ":http", NAMESPACE, "health", _preload_content=False, _request_timeout=2)
            return response.status == 200 and json.loads(response.data).get("status") == "ok"

        counts = {"trials": 0}
        try:
            wait_healthy(kube, name)
            for index, kind in enumerate(schedule(args.scenarios, args.trials_per_scenario, args.seed)):
                kube.rollout_timeout = 45
                before = wait_healthy(kube, name)
                previous = copy.deepcopy(before["spec"]["template"])
                candidate = inject_fault(previous, kind, marker=f"{run_id}-{index}",
                                         pull_policy=args.image_pull_policy, slow_start_seconds=args.slow_start_seconds,
                                         startup_probe=not args.legacy_12s_deadline)
                load = InferenceLoad(send, args.inference_concurrency, args.inference_max_requests) \
                    if args.inference_load else None
                probe = AvailabilityProbe(service_health, args.probe_interval) if args.availability_probe else None
                kube.acquire(name)
                claim(kube, name)  # the fence token, as the release path takes it; the restore is fenced
                try:
                    if load:
                        load.__enter__()
                    if probe:
                        probe.__enter__()
                    started = time.monotonic()
                    kube.patch(name, {"spec": {"template": candidate}})
                    if args.legacy_12s_deadline:
                        kube.rollout_timeout = LEGACY_DEADLINE_SECONDS
                        try:
                            wait_healthy(kube, name)
                            kube.smoke(name)
                            decision, timings, expired = "accept", {"ready": round(time.monotonic() - started, 4)}, None
                        except (TimeoutError, RuntimeError):
                            decision, timings, expired = "reject", {}, "readiness"
                        snap = kube.rollout_snapshot(name)
                        result = classify(snap, expired=expired, phase="readiness")
                        if decision == "accept":
                            result = classify(snap)
                        classification = result.as_dict()
                    else:
                        outcome = verify_rollout(kube, name, deadlines, smoke=kube.smoke, started_at=started)
                        decision = "accept" if outcome.accepted else "reject"
                        timings, snap, classification = outcome.timings, outcome.snapshot, \
                            outcome.classification.as_dict()
                    detected = time.monotonic()
                    ready_after = ready_source = None
                    if decision == "reject" and SCENARIOS[kind][1] == "accept":
                        ready_after, ready_snap = observe_until_ready(kube, name, started, args.observe_rejected_seconds)
                        ready_source = "post_rejection_observation" if ready_after is not None else "not_ready_within_limit"
                        snap = ready_snap or snap
                    recovery = None
                    if decision == "reject" or SCENARIOS[kind][1] == "reject":
                        restore_started = time.monotonic()
                        with factory() as db:
                            restored = restore(kube, name, db, f"Rollout trial {kind} ({decision})", previous, str(index))
                            event = db.get(RollbackEvent, restored.get("rollback_event_id")) \
                                if restored.get("rollback_event_id") else None
                            restore_detail = (event.reason if event is not None else "")[:600]
                        final = kube.raw(name)
                        # Independent check of the restore, with the verifier's rule: every desired replica Ready and
                        # available; a pod of the rejected release still terminating does not count (run 3d, 17 Dec).
                        verified = restored["status"] == "recovered" and deployment_serving(final) and \
                            final["spec"]["template"]["spec"]["containers"] == previous["spec"]["containers"]
                        end = time.monotonic()
                        recovery = {"status": restored["status"], "verified": verified,
                                    "purpose": "recovery" if decision == "reject" else "cleanup_after_false_acceptance",
                                    "restore_seconds": round(end - restore_started, 4),
                                    "detail": restore_detail,
                                    "recovery_seconds": round(end - started, 4) if verified and decision == "reject"
                                    else None,
                                    "includes_observation": ready_source is not None}
                finally:
                    if probe:
                        probe.__exit__(None, None, None)
                    if load:
                        load.__exit__(None, None, None)
                    kube.release()
                record = build_record(
                    trial=index, kind=kind, run_id=run_id, decision=decision, classification=classification,
                    timings=timings, snapshot=snap, deadlines=deadlines.as_dict(), options=options,
                    legacy=args.legacy_12s_deadline, time_to_ready=ready_after, time_to_ready_source=ready_source,
                    recovery=recovery, inference=load.report() if load else None,
                    availability=probe.report() if probe else None, detection_seconds=round(detected - started, 4))
                writer.append(record)
                counts["trials"] += 1
                print(json.dumps({k: record[k] for k in ("trial", "scenario", "decision", "decision_correct",
                                                         "class_correct")} | {"class": classification["failure_class"]}),
                      flush=True)
        finally:
            engine.dispose()
            if not args.keep_fixture:
                for delete in (lambda: kube.apps.delete_namespaced_deployment(name, NAMESPACE, _request_timeout=10),
                               lambda: kube.core.delete_namespaced_service(name, NAMESPACE, _request_timeout=10),
                               lambda: kube.core.delete_namespaced_config_map(name, NAMESPACE, _request_timeout=10)):
                    try:
                        delete()
                    except Exception as exc:
                        print(f"cleanup: {type(exc).__name__}", flush=True)
            writer.complete({"completed_at": datetime.now(timezone.utc).isoformat(), **counts})
    print(f"Trials written to {writer.trials}", flush=True)


if __name__ == "__main__":
    run()
