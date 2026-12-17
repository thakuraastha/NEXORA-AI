"""Classify the outcome of an application release from what Kubernetes reports.

`classify` is a pure function: it takes one observation of the release (the Deployment, its
ReplicaSets, the pods and the Kubernetes events, as the API serializes them) plus what the
verifier knows about the moment of decision (which deadline expired, whether NEXORA's own HTTP
check failed, whether the cluster could not be read) and returns one failure class together with
the evidence lines that decided it. It performs no I/O, so the release path, the trial harness and
the tests all use the same decision.

Only the candidate pods are judged: the pods of the ReplicaSet whose revision equals the
Deployment's current revision. An old replica that keeps serving never makes a broken candidate
look healthy, and an old replica's restarts never make a good candidate look broken.

Precedence (the first rule that matches decides; the order is part of the contract):

 1. infrastructure_failure  the cluster API could not be read (API/network error), so nothing else
                            can be judged.
 2. resource_exhaustion     OOMKilled (current or last state), an Evicted pod, an OOMKilling event,
                            FailedScheduling for insufficient cpu/memory/pods, or a ReplicaSet that
                            could not create pods because a quota was exceeded. A resource limit is
                            the root cause even when it also produced a crash loop.
 3. scheduling_failure      PodScheduled=False / FailedScheduling for any other reason (taints,
                            affinity, node selector), or a ReplicaSet that could not create its pods
                            (FailedCreate, e.g. an admission policy rejected them).
                            Placement, pull and sandbox events (rules 2-5) count only while a candidate
                            pod is still missing, unplaced or not started: events outlive the condition
                            they describe.
 4. image_pull_failure      ErrImagePull, ImagePullBackOff, InvalidImageName, ErrImageNeverPull or a
                            failed-pull event.
 5. infrastructure_failure  the node could not provide a sandbox or network for the pod
                            (FailedCreatePodSandBox, NetworkNotReady).
 6. startup_timeout         the kubelet killed the container because its startupProbe budget ran
                            out ("failed startup probe, will be restarted"). Ranked above the crash
                            classes because the restart is the kubelet's deadline, not an exit. If the
                            probe got HTTP error answers, it is readiness_probe_failure instead.
 7. crash_loop_backoff      a container is waiting in CrashLoopBackOff (it exited repeatedly).
 8. application_crash       a container terminated with a non-zero exit code, could not be created
                            or run (CreateContainerError, CreateContainerConfigError,
                            RunContainerError), was restarted after failing its livenessProbe, or
                            restarted for a reason the observation does not show.
 9. readiness_probe_failure containers started but the pod is not Ready, and either the kubelet
                            reported a failing readinessProbe or the readiness deadline expired; or the
                            startup deadline expired while the running container answered its
                            startupProbe with an HTTP 4xx/5xx status (it serves, but reports itself
                            unhealthy; "connection refused" stays a startup_timeout).
10. startup_timeout         the startup deadline expired before every candidate container started.
11. health_check_failure    Kubernetes reported the release Ready but NEXORA's own HTTP check of the
                            Service failed.
12. stabilization_timeout   the candidate pods were Ready but the release did not converge, or did
                            not stay Ready and restart-free through the stability window, and no
                            more specific cause above was observed.
13. healthy                 no failure signal and the Deployment is fully rolled out and Ready.

When none of 1-12 matches but the release was still rejected (for example a deadline expired while
the evidence was inconclusive), the class follows the phase that was being verified: startup ->
startup_timeout, readiness -> readiness_probe_failure, stabilization -> stabilization_timeout.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

STARTUP_TIMEOUT = "startup_timeout"
IMAGE_PULL_FAILURE = "image_pull_failure"
READINESS_PROBE_FAILURE = "readiness_probe_failure"
HEALTH_CHECK_FAILURE = "health_check_failure"
APPLICATION_CRASH = "application_crash"
CRASH_LOOP_BACKOFF = "crash_loop_backoff"
RESOURCE_EXHAUSTION = "resource_exhaustion"
SCHEDULING_FAILURE = "scheduling_failure"
INFRASTRUCTURE_FAILURE = "infrastructure_failure"
STABILIZATION_TIMEOUT = "stabilization_timeout"
HEALTHY = "healthy"

CLASSES = (
    STARTUP_TIMEOUT, IMAGE_PULL_FAILURE, READINESS_PROBE_FAILURE, HEALTH_CHECK_FAILURE, APPLICATION_CRASH,
    CRASH_LOOP_BACKOFF, RESOURCE_EXHAUSTION, SCHEDULING_FAILURE, INFRASTRUCTURE_FAILURE, STABILIZATION_TIMEOUT,
    HEALTHY,
)

PHASES = ("startup", "readiness", "health_check", "stabilization")
PHASE_FALLBACK = {
    "startup": STARTUP_TIMEOUT,
    "readiness": READINESS_PROBE_FAILURE,
    "health_check": HEALTH_CHECK_FAILURE,
    "stabilization": STABILIZATION_TIMEOUT,
}

MESSAGES = {
    STARTUP_TIMEOUT: "The new release's containers did not finish starting within the startup deadline",
    IMAGE_PULL_FAILURE: "The node could not pull the release image",
    READINESS_PROBE_FAILURE: "The new release started but did not pass its readiness probe",
    HEALTH_CHECK_FAILURE: "Kubernetes reported the release Ready but NEXORA's HTTP health check of the Service failed",
    APPLICATION_CRASH: "The application container exited or could not run",
    CRASH_LOOP_BACKOFF: "The application container keeps exiting and Kubernetes is backing off restarts",
    RESOURCE_EXHAUSTION: "The release ran out of, or could not obtain, the resources it needs",
    SCHEDULING_FAILURE: "Kubernetes could not create or place the release's pods",
    INFRASTRUCTURE_FAILURE: "The cluster itself failed while the release was being verified",
    STABILIZATION_TIMEOUT: "The release became Ready but did not stay converged and stable through the stability window",
    HEALTHY: "The release rolled out, passed its checks and stayed stable",
}

PULL_WAITING = {"ErrImagePull", "ImagePullBackOff", "InvalidImageName", "ErrImageNeverPull", "RegistryUnavailable"}
RUN_WAITING = {"CreateContainerError", "CreateContainerConfigError", "RunContainerError", "StartError"}
INFRA_EVENTS = {"FailedCreatePodSandBox", "NetworkNotReady"}
INSUFFICIENT = re.compile(r"Insufficient (cpu|memory|ephemeral-storage|pods)|Too many pods|exceeded quota", re.I)
PULL_EVENT = re.compile(r"Failed to pull image|Back-off pulling image|ErrImagePull|ImagePullBackOff", re.I)
STARTUP_KILL = re.compile(r"failed startup probe", re.I)
LIVENESS_KILL = re.compile(r"failed liveness probe", re.I)
READINESS_FAILED = re.compile(r"Readiness probe failed", re.I)
# The startupProbe reached the application and got an HTTP error status: it runs and answers, but reports itself
# unhealthy. "connection refused" or a timeout instead means it is not serving yet (a slow start).
STARTUP_ANSWERED_ERROR = re.compile(r"Startup probe failed: HTTP probe failed with statuscode: [45]\d\d", re.I)

MAX_EVIDENCE = 12
MAX_LINE = 600  # registry errors put the decisive part ("no such host", "not found") at the end


@dataclass
class Classification:
    failure_class: str
    message: str
    evidence: list[str] = field(default_factory=list)
    phase: str | None = None

    @property
    def accepted(self):
        return self.failure_class == HEALTHY

    def as_dict(self):
        return {"failure_class": self.failure_class, "message": self.message, "evidence": list(self.evidence),
                "phase": self.phase}


def _line(text):
    text = " ".join(str(text).split())
    return text if len(text) <= MAX_LINE else text[: MAX_LINE - 1] + "…"


def _annotations(obj):
    return (obj or {}).get("metadata", {}).get("annotations") or {}


def deployment_healthy(deployment):
    """Same rule as kubernetes_service.healthy, repeated here to keep this module free of I/O imports."""
    if not deployment:
        return False
    status = deployment.get("status") or {}
    desired = (deployment.get("spec") or {}).get("replicas", 1)
    return (
        desired > 0
        and status.get("observedGeneration", 0) >= (deployment.get("metadata") or {}).get("generation", 1)
        and all(status.get(k, 0) == desired for k in ["replicas", "updatedReplicas", "readyReplicas", "availableReplicas"])
        and status.get("terminatingReplicas", 0) == 0
        and status.get("unavailableReplicas", 0) == 0
    )


def deployment_serving(deployment, own_pods_ready=None):
    """The rollout is complete and every desired replica is ready and available. Unlike deployment_healthy,
    pods of an earlier ReplicaSet that are still terminating do not count against it: a rejected release's pod
    shutting down is not instability of the release that replaced it (live trials, 17 Dec: restores of readiness
    faults failed their stability window while the rejected pod terminated)."""
    if not deployment:
        return False
    status = deployment.get("status") or {}
    desired = (deployment.get("spec") or {}).get("replicas", 1)
    if desired <= 0 or status.get("observedGeneration", 0) < (deployment.get("metadata") or {}).get("generation", 1):
        return False
    if status.get("updatedReplicas", 0) != desired:
        return False
    if own_pods_ready is not None:
        # Counted from the release's own pods. status.replicas excludes terminating pods, so a pod of the
        # replaced release that is shutting down does not count, while an old ReplicaSet that was never scaled
        # down (replicas > desired) still means the rollout has not converged.
        return own_pods_ready >= desired and status.get("replicas", 0) == desired
    return (all(status.get(k, 0) == desired for k in ["readyReplicas", "availableReplicas"])
            and status.get("unavailableReplicas", 0) == 0)


def new_replica_set(snapshot):
    """The ReplicaSet of the Deployment's current revision, or None while the controller has not caught up."""
    deployment = snapshot.get("deployment") or {}
    metadata = deployment.get("metadata") or {}
    status = deployment.get("status") or {}
    if status.get("observedGeneration", 0) < metadata.get("generation", 1):
        return None
    revision = _annotations(deployment).get("deployment.kubernetes.io/revision")
    if not revision:
        return None
    for rs in snapshot.get("replica_sets") or []:
        if _annotations(rs).get("deployment.kubernetes.io/revision") == revision:
            return rs
    return None


def candidate_pods(snapshot):
    """Pods of the current revision. Without ReplicaSet access, fall back to the pods the snapshot marks."""
    rs = new_replica_set(snapshot)
    pods = snapshot.get("pods") or []
    if rs is not None:
        template_hash = ((rs.get("metadata") or {}).get("labels") or {}).get("pod-template-hash")
        if template_hash:
            return [p for p in pods if ((p.get("metadata") or {}).get("labels") or {}).get("pod-template-hash") == template_hash]
    return [p for p in pods if p.get("nexora_candidate")]


def _statuses(pod):
    status = pod.get("status") or {}
    return list(status.get("initContainerStatuses") or []) + list(status.get("containerStatuses") or [])


def _condition(obj, kind):
    for condition in (obj.get("status") or {}).get("conditions") or []:
        if condition.get("type") == kind:
            return condition
    return None


def _pod_name(pod):
    return (pod.get("metadata") or {}).get("name", "?")


def container_started(container):
    """A container has started once it runs and its startupProbe (if any) has passed."""
    running = "running" in (container.get("state") or {})
    return running and container.get("started", True) is not False


def pod_started(pod):
    statuses = (pod.get("status") or {}).get("containerStatuses") or []
    return bool(statuses) and all(container_started(c) for c in statuses)


def pod_ready(pod):
    condition = _condition(pod, "Ready")
    return bool(condition) and condition.get("status") == "True"


def restart_counts(pods):
    return {f"{_pod_name(p)}/{c.get('name')}": int(c.get("restartCount") or 0) for p in pods for c in _statuses(p)}


def _events_for(snapshot, names):
    out = []
    for event in snapshot.get("events") or []:
        involved = event.get("involvedObject") or {}
        if involved.get("name") in names:
            out.append(event)
    return out


def _event_line(event):
    involved = event.get("involvedObject") or {}
    count = event.get("count")
    suffix = f" (x{count})" if count and count > 1 else ""
    return _line(f"event {involved.get('kind', '?')}/{involved.get('name', '?')} {event.get('type', '')} "
                 f"{event.get('reason', '')}: {event.get('message', '')}{suffix}")


def _state_line(pod, container, which, state):
    kind, detail = next(iter(state.items()))
    detail = detail or {}
    reason = detail.get("reason") or kind
    extra = []
    if "exitCode" in detail:
        extra.append(f"exit code {detail['exitCode']}")
    if detail.get("message"):
        extra.append(detail["message"])
    tail = (" (" + "; ".join(str(e) for e in extra) + ")") if extra else ""
    return _line(f"pod {_pod_name(pod)} container {container.get('name')} {which} {kind}: {reason}{tail}"
                 f" restarts={container.get('restartCount', 0)}")


def fatal_signals(snapshot):
    """Evidence that already decides a rejection, whatever the deadlines: the verifier stops early on it.

    Deliberately excludes ImagePullBackOff/ErrImagePull (a registry can recover) and probe failures
    (they are judged against their deadlines)."""
    pods = candidate_pods(snapshot)
    found = []
    for pod in pods:
        if (pod.get("status") or {}).get("reason") == "Evicted":
            found.append(f"pod {_pod_name(pod)} evicted")
        for container in _statuses(pod):
            waiting = (container.get("state") or {}).get("waiting") or {}
            if waiting.get("reason") in {"CrashLoopBackOff", "InvalidImageName", "ErrImageNeverPull",
                                         "CreateContainerConfigError"}:
                found.append(_state_line(pod, container, "is", {"waiting": waiting}))
            if int(container.get("restartCount") or 0) > 0:
                found.append(_line(f"pod {_pod_name(pod)} container {container.get('name')} restarted "
                                   f"{container.get('restartCount')} time(s)"))
            current = (container.get("state") or {}).get("terminated") or {}
            if current and current.get("exitCode") not in (0, None):
                found.append(_state_line(pod, container, "is", {"terminated": current}))
            for which in ("state", "lastState"):
                terminated = (container.get(which) or {}).get("terminated") or {}
                if terminated.get("reason") == "OOMKilled":
                    found.append(_state_line(pod, container, which, {"terminated": terminated}))
    return found


def classify(snapshot, *, expired=None, phase=None, health_check_error=None, api_error=None, stability_broken=False):
    """Decide the class of one release observation. See the module docstring for the precedence.

    snapshot: {"deployment": {...}, "replica_sets": [...], "pods": [...], "events": [...], "errors": [...]}
    expired: the phase whose deadline expired ("startup", "readiness", "stabilization") or None.
    phase: the phase being verified when the decision was taken.
    health_check_error: text of NEXORA's failed HTTP check, or None.
    api_error: text of the error that prevented reading the cluster, or None.
    stability_broken: the release lost readiness, restarted or stopped converging in the stability window.
    """
    snapshot = snapshot or {}
    phase = phase or expired
    if api_error:
        return Classification(INFRASTRUCTURE_FAILURE, MESSAGES[INFRASTRUCTURE_FAILURE],
                              [_line(f"cluster API error: {api_error}")], phase)

    deployment = snapshot.get("deployment") or {}
    pods = candidate_pods(snapshot)
    rs = new_replica_set(snapshot)
    names = {_pod_name(p) for p in pods} | {(deployment.get("metadata") or {}).get("name")}
    if rs is not None:
        names.add((rs.get("metadata") or {}).get("name"))
    events = _events_for(snapshot, names)
    context = []
    for condition in (deployment.get("status") or {}).get("conditions") or []:
        if condition.get("reason") == "ProgressDeadlineExceeded":
            context.append(_line(f"deployment condition Progressing=False: ProgressDeadlineExceeded "
                                 f"({condition.get('message', '')})"))
    for note in snapshot.get("errors") or []:
        context.append(_line(f"observation incomplete: {note}"))
    if rs is None and snapshot.get("deployment") is not None:
        context.append("new ReplicaSet not observed (controller not caught up or ReplicaSets unreadable): "
                       "candidate pods identified by fallback only")

    def result(kind, evidence, message=None):
        lines = list(dict.fromkeys(evidence + context))[:MAX_EVIDENCE]
        return Classification(kind, message or MESSAGES[kind], lines, phase)

    # Events outlive the condition they describe (a pod that was unschedulable for a moment and then placed keeps
    # its FailedScheduling event). Placement and pull events therefore count only while a candidate pod is still
    # missing, unplaced or not started.
    desired = (deployment.get("spec") or {}).get("replicas", 1)
    unplaced = len(pods) < desired or any(
        (_condition(p, "PodScheduled") or {}).get("status") == "False" for p in pods)
    unstarted = unplaced or any(not pod_started(p) for p in pods)

    # 2. resource exhaustion
    evidence = []
    for pod in pods:
        status = pod.get("status") or {}
        if status.get("reason") == "Evicted":
            evidence.append(_line(f"pod {_pod_name(pod)} evicted: {status.get('message', '')}"))
        scheduled = _condition(pod, "PodScheduled")
        if scheduled and scheduled.get("status") == "False" and INSUFFICIENT.search(scheduled.get("message") or ""):
            evidence.append(_line(f"pod {_pod_name(pod)} PodScheduled=False: {scheduled.get('message')}"))
        for container in _statuses(pod):
            for which in ("state", "lastState"):
                terminated = (container.get(which) or {}).get("terminated") or {}
                if terminated.get("reason") == "OOMKilled":
                    evidence.append(_state_line(pod, container, which, {"terminated": terminated}))
    for event in events:
        if event.get("reason") in {"Evicted", "OOMKilling"} or (
                unplaced and event.get("reason") in {"FailedScheduling", "FailedCreate"}
                and INSUFFICIENT.search(event.get("message") or "")):
            evidence.append(_event_line(event))
    replica_failure = _condition(rs, "ReplicaFailure") if rs else None
    if unplaced and replica_failure and replica_failure.get("status") == "True" and INSUFFICIENT.search(
            replica_failure.get("message") or ""):
        evidence.append(_line(f"replicaset ReplicaFailure: {replica_failure.get('message')}"))
    if evidence:
        return result(RESOURCE_EXHAUSTION, evidence)

    # 3. scheduling
    for pod in pods:
        scheduled = _condition(pod, "PodScheduled")
        if scheduled and scheduled.get("status") == "False":
            evidence.append(_line(f"pod {_pod_name(pod)} PodScheduled=False {scheduled.get('reason', '')}: "
                                  f"{scheduled.get('message', '')}"))
    for event in events:
        if unplaced and event.get("reason") in {"FailedScheduling", "FailedCreate"}:
            evidence.append(_event_line(event))
    if unplaced and replica_failure and replica_failure.get("status") == "True":
        evidence.append(_line(f"replicaset ReplicaFailure {replica_failure.get('reason', '')}: "
                              f"{replica_failure.get('message', '')}"))
    if evidence:
        return result(SCHEDULING_FAILURE, evidence)

    # 4. image pull
    for pod in pods:
        for container in _statuses(pod):
            waiting = (container.get("state") or {}).get("waiting") or {}
            if waiting.get("reason") in PULL_WAITING:
                evidence.append(_state_line(pod, container, "is", {"waiting": waiting}))
    for event in events:
        if unstarted and event.get("type") == "Warning" and PULL_EVENT.search(event.get("message") or ""):
            evidence.append(_event_line(event))
    if evidence:
        return result(IMAGE_PULL_FAILURE, evidence)

    # 5. node-side infrastructure
    for event in events:
        if unstarted and event.get("reason") in INFRA_EVENTS:
            evidence.append(_event_line(event))
    if evidence:
        return result(INFRASTRUCTURE_FAILURE, evidence,
                      "The node could not provide a sandbox or network for the release's pods")

    # 6. kubelet killed the container at the end of its startupProbe budget. If the probe reached the application
    # and got HTTP error answers, the application was running and reporting itself unready: that is a readiness
    # failure, whether or not the kubelet's kill has happened yet (live trials, 17 Dec: the startupProbe budget and
    # the startup deadline are both 90 s, so the same fault was labelled either way depending on which came first).
    kills = [e for e in events if e.get("reason") == "Killing" and STARTUP_KILL.search(e.get("message") or "")]
    if kills:
        answered = [e for e in events if e.get("reason") == "Unhealthy"
                    and STARTUP_ANSWERED_ERROR.search(e.get("message") or "")]
        if answered:
            evidence.append("the application runs and answers its health probe, but with an HTTP error status")
            evidence.extend(_event_line(e) for e in answered + kills)
            return result(READINESS_PROBE_FAILURE, evidence)
        evidence.extend(_event_line(e) for e in kills)
        return result(STARTUP_TIMEOUT, evidence,
                      "The container did not pass its startupProbe in time and the kubelet restarted it")

    # 7. crash loop
    for pod in pods:
        for container in _statuses(pod):
            waiting = (container.get("state") or {}).get("waiting") or {}
            if waiting.get("reason") == "CrashLoopBackOff":
                evidence.append(_state_line(pod, container, "is", {"waiting": waiting}))
                last = (container.get("lastState") or {}).get("terminated")
                if last:
                    evidence.append(_state_line(pod, container, "last", {"terminated": last}))
    if evidence:
        return result(CRASH_LOOP_BACKOFF, evidence)

    # 8. crash
    restarted = []
    for pod in pods:
        for container in _statuses(pod):
            waiting = (container.get("state") or {}).get("waiting") or {}
            if waiting.get("reason") in RUN_WAITING:
                evidence.append(_state_line(pod, container, "is", {"waiting": waiting}))
            for which in ("state", "lastState"):
                terminated = (container.get(which) or {}).get("terminated") or {}
                code = terminated.get("exitCode")
                if terminated and (code not in (0, None) or terminated.get("reason") == "Error"):
                    evidence.append(_state_line(pod, container, which, {"terminated": terminated}))
            if int(container.get("restartCount") or 0) > 0:
                restarted.append(_line(f"pod {_pod_name(pod)} container {container.get('name')} restarted "
                                       f"{container.get('restartCount')} time(s)"))
    for event in events:
        if event.get("reason") == "Killing" and LIVENESS_KILL.search(event.get("message") or ""):
            evidence.append(_event_line(event))
    if evidence or restarted:
        return result(APPLICATION_CRASH, evidence + restarted)

    # 9. readiness
    started = bool(pods) and all(pod_started(p) for p in pods)
    not_ready = [p for p in pods if not pod_ready(p)]
    probe_events = [e for e in events if e.get("reason") == "Unhealthy" and READINESS_FAILED.search(e.get("message") or "")]
    if started and not_ready and (probe_events or expired == "readiness" or stability_broken):
        for pod in not_ready:
            ready = _condition(pod, "Ready") or {}
            evidence.append(_line(f"pod {_pod_name(pod)} containers started but Ready={ready.get('status', 'Unknown')} "
                                  f"{ready.get('reason', '')}"))
        evidence.extend(_event_line(e) for e in probe_events)
        return result(READINESS_PROBE_FAILURE, evidence)
    answered = [e for e in events if e.get("reason") == "Unhealthy"
                and STARTUP_ANSWERED_ERROR.search(e.get("message") or "")]
    if expired == "startup" and answered and pods and all(
            "running" in ((c.get("state") or {})) for p in pods for c in _statuses(p)):
        evidence.append("the application runs and answers its health probe, but with an HTTP error status")
        evidence.extend(_event_line(e) for e in answered)
        return result(READINESS_PROBE_FAILURE, evidence)

    # 10. startup deadline
    if expired == "startup":
        if not pods:
            evidence.append("no pod of the new revision exists yet")
        for pod in pods:
            for container in _statuses(pod) or [{}]:
                state = container.get("state") or {}
                if state:
                    evidence.append(_state_line(pod, container, "is", state) +
                                    ("" if container_started(container) else " (not started)"))
                else:
                    evidence.append(_line(f"pod {_pod_name(pod)} phase {(pod.get('status') or {}).get('phase')}"
                                          " with no container status"))
        return result(STARTUP_TIMEOUT, evidence)

    # 11. NEXORA's own HTTP check
    if health_check_error:
        return result(HEALTH_CHECK_FAILURE, [_line(f"NEXORA health check failed: {health_check_error}")])

    # 12. stability window / convergence
    all_ready = bool(pods) and not not_ready
    if expired == "stabilization" or stability_broken or (expired == "readiness" and all_ready):
        status = deployment.get("status") or {}
        evidence.append(_line(
            "deployment status replicas={replicas} updated={updated} ready={ready} available={available} "
            "unavailable={unavailable} terminating={terminating}".format(
                replicas=status.get("replicas", 0), updated=status.get("updatedReplicas", 0),
                ready=status.get("readyReplicas", 0), available=status.get("availableReplicas", 0),
                unavailable=status.get("unavailableReplicas", 0), terminating=status.get("terminatingReplicas", 0))))
        return result(STABILIZATION_TIMEOUT, evidence)

    # 13. healthy
    if not expired and deployment_healthy(deployment) and all_ready:
        return Classification(HEALTHY, MESSAGES[HEALTHY], [], phase)

    # Rejected with inconclusive evidence: name the phase that was being verified.
    fallback = PHASE_FALLBACK.get(phase or "") or (
        STARTUP_TIMEOUT if not started else READINESS_PROBE_FAILURE if not_ready else STABILIZATION_TIMEOUT)
    return result(fallback, ["no decisive pod or event evidence; class follows the phase being verified"])
