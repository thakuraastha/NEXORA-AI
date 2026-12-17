"""Verify an application release phase by phase, each phase against its own deadline.

    patch ─▶ startup ─▶ readiness ─▶ health check ─▶ stabilization ─▶ accepted
             (containers   (pods Ready,   (NEXORA GET    (stays Ready, no
              started)      rollout        /health via    restart, for the
                            converged)     the Service)   stability window)

A release is rejected as soon as the evidence decides it (a crash, a crash loop, OOMKilled, an eviction, an image
that can never be pulled), when a phase runs past its deadline, when NEXORA's HTTP check fails, or when the
release loses readiness or restarts during the stability window. Kubernetes' ProgressDeadlineExceeded is reported
as evidence but does not end a phase early: it can outlive the rollout that caused it. Every rejection is classified by rollout_classifier with the phase it happened in, so a
slow start (startup_timeout) is not reported as a broken readiness probe and vice versa.

The clock and sleep are injectable so the phase logic is tested without a cluster.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from backend.services.fencing import FencedOut
from backend.services.rollout_classifier import (
    HEALTHY, MESSAGES, Classification, candidate_pods, classify, deployment_serving, fatal_signals,
    pod_ready,
    pod_started, restart_counts,
)


@dataclass(frozen=True)
class RolloutDeadlines:
    startup_seconds: float
    readiness_seconds: float
    stabilization_seconds: float

    @property
    def worst_case_seconds(self):
        return self.startup_seconds + self.readiness_seconds + self.stabilization_seconds

    @classmethod
    def from_settings(cls, cfg=None):
        if cfg is None:
            from backend.core.config import settings

            cfg = settings()
        return cls(float(cfg.startup_deadline_seconds), float(cfg.readiness_deadline_seconds),
                   float(cfg.stabilization_seconds))

    def as_dict(self):
        return {"startup_seconds": self.startup_seconds, "readiness_seconds": self.readiness_seconds,
                "stabilization_seconds": self.stabilization_seconds}


def deadlines_for(kube):
    """The deadlines a controller object carries (experiments set `rollout_deadlines`), else the settings."""
    return getattr(kube, "rollout_deadlines", None) or RolloutDeadlines.from_settings()


@dataclass
class RolloutOutcome:
    classification: Classification
    deployment: dict | None = None
    # Seconds since the verification started: "started" (all candidate containers started), "ready" (Ready and
    # converged), "health_checked", "stable" (stability window completed), "decided" (accept or reject).
    timings: dict = field(default_factory=dict)
    restarts: dict = field(default_factory=dict)
    snapshot: dict | None = None
    expired: str | None = None  # the phase whose deadline expired, if that is why the release was rejected

    @property
    def accepted(self):
        return self.classification.failure_class == HEALTHY


def _api_error_text(exc):
    # Exception type and HTTP status only: ApiException text carries response headers and body.
    status = getattr(exc, "status", None)
    return type(exc).__name__ + (f" (HTTP {status})" if status else "")


def stability_problem(deployment, pods, ready, baseline):
    """Why the release is not steady in its stability window, or None. Judged on the release's own pods: a pod
    that restarted, a pod that appeared (a replacement means one died) or one that is not Ready. Pods present at
    the start of the window that are gone now are not a problem by themselves: a dict comparison counted them
    (live trials, 17 Dec, a rejected release's pod leaving the snapshot failed the restore); losing a needed
    replica still fails through the ready count."""
    if not pods:
        return "no pod of the current revision is observed"
    if not deployment_serving(deployment, own_pods_ready=len(ready)):
        return f"{len(ready)} of {(deployment.get('spec') or {}).get('replicas', 1)} desired pods are ready"
    if len(ready) != len(pods):
        names = [((p.get("metadata") or {}).get("name") or "?") for p in pods if p not in ready]
        return f"pod(s) not Ready: {', '.join(names)}"
    current = restart_counts(pods)
    restarted = [k for k, v in current.items() if k in baseline and v > baseline[k]]
    if restarted:
        return f"restarted during the stability window: {', '.join(restarted)}"
    appeared = [k for k in current if k not in baseline]
    if appeared:
        return f"new pod(s) during the stability window (a replacement): {', '.join(appeared)}"
    return None


def verify_rollout(kube, name, deadlines, *, smoke=None, clock=None, sleep=None, poll_seconds=2.0, started_at=None,
                   max_api_errors=3):
    """Follow the rollout of `name` until it is accepted or rejected. `kube.rollout_snapshot(name)` supplies each
    observation; `smoke(name)` is NEXORA's HTTP check (skipped when None). Transient API errors are retried up to
    `max_api_errors` consecutive times before the rollout is rejected as an infrastructure failure."""
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    start = clock() if started_at is None else started_at
    timings = {}
    phase = "startup"
    phase_started = start
    snapshot = None
    errors = 0
    baseline = None

    def finish(detail=None, **signals):
        timings["decided"] = round(clock() - start, 4)
        result = classify(snapshot, phase=phase, **signals)
        if detail:
            result.evidence.append(detail)
        pods = candidate_pods(snapshot or {})
        return RolloutOutcome(result, (snapshot or {}).get("deployment"), dict(timings), restart_counts(pods), snapshot,
                              signals.get("expired"))

    while True:
        try:
            snapshot = kube.rollout_snapshot(name)
            errors = 0
        except FencedOut:
            raise  # the operation lost its lock (renewed while observing): it may neither judge nor act
        except Exception as exc:
            errors += 1
            if errors >= max_api_errors:
                return finish(api_error=_api_error_text(exc))
            sleep(poll_seconds)
            continue
        now = clock()
        deployment = snapshot.get("deployment") or {}
        pods = candidate_pods(snapshot)
        desired = (deployment.get("spec") or {}).get("replicas", 1)
        if fatal_signals(snapshot):
            return finish(stability_broken=phase == "stabilization")
        # Kubernetes' own progress deadline is not used to end the startup phase early: it equals the startup
        # deadline, and a stall left by an earlier failed rollout can carry a fresh timestamp (live trials, 16 Dec).
        # The classifier still reports the condition as evidence when the startup deadline expires.

        if phase == "startup":
            if len(pods) >= desired and pods and all(pod_started(p) for p in pods):
                timings["started"] = round(now - start, 4)
                phase, phase_started = "readiness", now
            elif now - phase_started >= deadlines.startup_seconds:
                return finish(expired="startup")

        if phase == "readiness":
            # Ready means every desired pod of this release is Ready and available. Pods of the release being
            # replaced may still be terminating (a 30 s grace period, longer under load): they do not make this
            # release unready (live trials, 17 Dec: restores of readiness faults expired here while the rejected
            # pod terminated, and were labelled stabilization_timeout).
            ready_pods = [p for p in pods if pod_ready(p)]
            if pods and len(ready_pods) == len(pods) and deployment_serving(deployment, own_pods_ready=len(ready_pods)):
                timings["ready"] = round(now - start, 4)
                phase = "health_check"
            elif now - phase_started >= deadlines.readiness_seconds:
                waiting = "; ".join(filter(None, [
                    f"{len(ready_pods)} of {len(pods)} pods of this release Ready" if pods else "no pod of this release",
                    "the rollout has not converged" if not deployment_serving(deployment, own_pods_ready=len(ready_pods))
                    else ""]))
                return finish(detail=f"readiness deadline expired: {waiting}", expired="readiness")

        if phase == "health_check":
            if smoke is not None:
                try:
                    smoke(name)
                except Exception as exc:
                    return finish(health_check_error=f"{type(exc).__name__}: {str(exc)[:200]}")
            timings["health_checked"] = round(clock() - start, 4)
            phase, phase_started = "stabilization", clock()
            baseline = restart_counts(pods)
            if deadlines.stabilization_seconds <= 0:
                timings["stable"] = timings["decided"] = timings["health_checked"]
                return RolloutOutcome(Classification(HEALTHY, MESSAGES[HEALTHY], [], phase), deployment,
                                      dict(timings), baseline, snapshot)
        elif phase == "stabilization":
            # The window judges the release's own pods: every desired replica of the current revision stays
            # Ready with no restarts. Deployment-wide counts also include pods of the release being replaced,
            # which the controller scales away on its own schedule (slower under load: live trials, 17 Dec).
            ready = [p for p in pods if pod_ready(p)]
            unsteady = stability_problem(deployment, pods, ready, baseline)
            if unsteady:
                return finish(detail=unsteady, stability_broken=True)
            if now - phase_started >= deadlines.stabilization_seconds:
                timings["stable"] = timings["decided"] = round(now - start, 4)
                evidence = [f"stable for {round(now - phase_started, 1)} s with restarts {baseline}"]
                return RolloutOutcome(Classification(HEALTHY, MESSAGES[HEALTHY], evidence, phase), deployment,
                                      dict(timings), baseline, snapshot)
        sleep(poll_seconds)
