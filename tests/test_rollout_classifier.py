"""Release failure classes (backend/services/rollout_classifier.py) from realistic Kubernetes observations."""

import pytest

from backend.services import rollout_classifier as rc
from backend.services.rollout_classifier import candidate_pods, classify, fatal_signals
from tests.rollout_fixtures import (
    IMAGE_PULL_MESSAGE, NEW_HASH, NEW_POD, OLD_HASH, OLD_POD, converged, deployment, event, pod,
    progress_deadline_exceeded, replica_set, rolling, running, snapshot, terminated, waiting,
)

CRASH_BACKOFF = f"back-off 40s restarting failed container=app pod={NEW_POD}_nexora(5f1d2c4e-9a0b-4c1d-8e7f-0a1b2c3d4e5f)"


def cases():
    """(id, snapshot, signals, expected class) for every class, including the ambiguous combinations."""
    return [
        ("healthy", converged(), {}, rc.HEALTHY),
        ("api error", converged(), {"api_error": "ApiException (HTTP 503)"}, rc.INFRASTRUCTURE_FAILURE),
        ("image pull waiting", rolling(state=waiting("ErrImagePull", IMAGE_PULL_MESSAGE), started=False, ready=False,
                                       phase="Pending"), {"expired": "startup"}, rc.IMAGE_PULL_FAILURE),
        ("image pull backoff from events only", snapshot(
            deployment(total=2, ready=1, updated=1, available=1, unavailable=1),
            [pod(name=OLD_POD, template_hash=OLD_HASH),
             pod(state=waiting("ContainerCreating"), started=False, ready=False, phase="Pending")],
            [event("Failed", 'Failed to pull image "registry.invalid/nexora/absent:t1": ' + IMAGE_PULL_MESSAGE),
             event("BackOff", 'Back-off pulling image "registry.invalid/nexora/absent:t1"', count=4)]),
         {"expired": "startup"}, rc.IMAGE_PULL_FAILURE),
        ("invalid image name", rolling(state=waiting("InvalidImageName", 'couldn\'t parse image reference "Bad:Image"'),
                                       started=False, ready=False, phase="Pending"), {}, rc.IMAGE_PULL_FAILURE),
        ("crash loop", rolling(state=waiting("CrashLoopBackOff", CRASH_BACKOFF), started=False, ready=False, restarts=3,
                               last_state=terminated("Error", 1)), {}, rc.CRASH_LOOP_BACKOFF),
        ("first crash", rolling(state=terminated("Error", 1), started=False, ready=False), {}, rc.APPLICATION_CRASH),
        ("restarted then running", rolling(restarts=1, last_state=terminated("Error", 2), ready=False),
         {}, rc.APPLICATION_CRASH),
        ("missing secret", rolling(state=waiting("CreateContainerConfigError", 'secret "db-credentials" not found'),
                                   started=False, ready=False, phase="Pending"), {}, rc.APPLICATION_CRASH),
        ("liveness kill", snapshot(deployment(), [pod(restarts=1, last_state=terminated("Error", 137))], [
            event("Unhealthy", 'Liveness probe failed: Get "http://10.42.0.17:8000/health": context deadline exceeded'),
            event("Killing", "Container app failed liveness probe, will be restarted", type_="Normal")]),
         {"stability_broken": True, "phase": "stabilization"}, rc.APPLICATION_CRASH),
        ("oom", rolling(state=terminated("OOMKilled", 137), started=False, ready=False, restarts=0),
         {}, rc.RESOURCE_EXHAUSTION),
        ("oom then crash loop", rolling(state=waiting("CrashLoopBackOff", CRASH_BACKOFF), started=False, ready=False,
                                        restarts=4, last_state=terminated("OOMKilled", 137)), {}, rc.RESOURCE_EXHAUSTION),
        ("evicted", rolling(phase="Failed", reason="Evicted", containers=False, ready=False,
                            message="The node was low on resource: memory. Threshold quantity: 100Mi, available: 91Mi."),
         {}, rc.RESOURCE_EXHAUSTION),
        ("insufficient memory", snapshot(
            deployment(total=2, ready=1, updated=1, available=1, unavailable=1),
            [pod(name=OLD_POD, template_hash=OLD_HASH),
             pod(phase="Pending", scheduled=False, scheduled_reason="Unschedulable",
                 scheduled_message="0/1 nodes are available: 1 Insufficient memory. preemption: 0/1 nodes are available: "
                                   "1 No preemption victims found for incoming pod.")],
            [event("FailedScheduling", "0/1 nodes are available: 1 Insufficient memory.", count=3)]),
         {"expired": "startup"}, rc.RESOURCE_EXHAUSTION),
        ("quota exceeded", snapshot(
            deployment(total=1, ready=1, updated=0, available=1),
            [pod(name=OLD_POD, template_hash=OLD_HASH)],
            [event("FailedCreate", f'Error creating: pods "{NEW_POD}" is forbidden: exceeded quota: staging-quota, '
                                   "requested: limits.memory=512Mi, used: limits.memory=256Mi, limited: "
                                   "limits.memory=512Mi", name=f"nexora-app-{NEW_HASH}", kind="ReplicaSet")],
            [replica_set(conditions=[{"type": "ReplicaFailure", "status": "True", "reason": "FailedCreate",
                                      "message": "pods is forbidden: exceeded quota: staging-quota"}]),
             replica_set(revision="3", template_hash=OLD_HASH)]),
         {"expired": "startup"}, rc.RESOURCE_EXHAUSTION),
        ("node selector", snapshot(
            deployment(total=2, ready=1, updated=1, available=1, unavailable=1),
            [pod(name=OLD_POD, template_hash=OLD_HASH),
             pod(phase="Pending", scheduled=False, scheduled_reason="Unschedulable",
                 scheduled_message="0/1 nodes are available: 1 node(s) didn't match Pod's node affinity/selector.")]),
         {"expired": "startup"}, rc.SCHEDULING_FAILURE),
        ("admission denied", snapshot(
            deployment(total=1, ready=1, updated=0, available=1),
            [pod(name=OLD_POD, template_hash=OLD_HASH)], [],
            [replica_set(conditions=[{"type": "ReplicaFailure", "status": "True", "reason": "FailedCreate",
                                      "message": 'admission webhook "validate.kyverno.svc-fail" denied the request'}]),
             replica_set(revision="3", template_hash=OLD_HASH)]),
         {"expired": "startup"}, rc.SCHEDULING_FAILURE),
        ("sandbox", snapshot(
            deployment(total=2, ready=1, updated=1, available=1, unavailable=1),
            [pod(name=OLD_POD, template_hash=OLD_HASH),
             pod(state=waiting("ContainerCreating"), started=False, ready=False, phase="Pending")],
            [event("FailedCreatePodSandBox", "Failed to create pod sandbox: rpc error: code = Unknown desc = failed "
                                             "to setup network for sandbox: plugin type=\"flannel\" failed (add)")]),
         {"expired": "startup"}, rc.INFRASTRUCTURE_FAILURE),
        ("startup probe kill", snapshot(
            deployment(total=2, ready=1, updated=1, available=1, unavailable=1),
            [pod(name=OLD_POD, template_hash=OLD_HASH),
             pod(started=False, ready=False, restarts=1, last_state=terminated("Error", 137))],
            [event("Unhealthy", 'Startup probe failed: Get "http://10.42.0.17:8000/health": dial tcp 10.42.0.17:8000: '
                                "connect: connection refused", count=30),
             event("Killing", "Container app failed startup probe, will be restarted", type_="Normal")]),
         {}, rc.STARTUP_TIMEOUT),
        ("startup probe kill then crash loop", snapshot(
            deployment(total=2, ready=1, updated=1, available=1, unavailable=1),
            [pod(name=OLD_POD, template_hash=OLD_HASH),
             pod(state=waiting("CrashLoopBackOff", CRASH_BACKOFF), started=False, ready=False, restarts=3,
                 last_state=terminated("Error", 137))],
            [event("Killing", "Container app failed startup probe, will be restarted", type_="Normal", count=3)]),
         {}, rc.STARTUP_TIMEOUT),
        ("slow start", rolling(started=False, ready=False), {"expired": "startup"}, rc.STARTUP_TIMEOUT),
        ("slow start refusing connections", snapshot(
            deployment(total=2, ready=1, updated=1, available=1, unavailable=1),
            [pod(name=OLD_POD, template_hash=OLD_HASH), pod(started=False, ready=False)],
            [event("Unhealthy", 'Startup probe failed: Get "http://10.42.0.17:8000/health": dial tcp '
                                "10.42.0.17:8000: connect: connection refused", count=28)]),
         {"expired": "startup"}, rc.STARTUP_TIMEOUT),
        ("unhealthy answer during startup", snapshot(
            deployment(total=2, ready=1, updated=1, available=1, unavailable=1),
            [pod(name=OLD_POD, template_hash=OLD_HASH), pod(started=False, ready=False)],
            [event("Unhealthy", "Startup probe failed: HTTP probe failed with statuscode: 503", count=28)]),
         {"expired": "startup"}, rc.READINESS_PROBE_FAILURE),
        ("still creating", rolling(state=waiting("ContainerCreating"), started=False, ready=False, phase="Pending"),
         {"expired": "startup"}, rc.STARTUP_TIMEOUT),
        ("no new pod", snapshot(deployment(total=1, ready=1, updated=0, available=1),
                                [pod(name=OLD_POD, template_hash=OLD_HASH)]), {"expired": "startup"}, rc.STARTUP_TIMEOUT),
        ("readiness probe 503", snapshot(
            deployment(total=2, ready=1, updated=1, available=1, unavailable=1),
            [pod(name=OLD_POD, template_hash=OLD_HASH), pod(ready=False)],
            [event("Unhealthy", "Readiness probe failed: HTTP probe failed with statuscode: 503", count=5)]),
         {"expired": "readiness"}, rc.READINESS_PROBE_FAILURE),
        ("readiness deadline without events", rolling(ready=False), {"expired": "readiness"},
         rc.READINESS_PROBE_FAILURE),
        ("readiness lost in window", snapshot(
            deployment(ready=0, available=0, unavailable=1), [pod(ready=False)],
            [event("Unhealthy", "Readiness probe failed: HTTP probe failed with statuscode: 500")]),
         {"stability_broken": True, "phase": "stabilization"}, rc.READINESS_PROBE_FAILURE),
        ("smoke failed", converged(), {"health_check_error": "RuntimeError: Application health endpoint did not "
                                                            "confirm status=ok"}, rc.HEALTH_CHECK_FAILURE),
        ("smoke failed while crashing", rolling(state=terminated("Error", 1), started=False, ready=False),
         {"health_check_error": "RuntimeError: non-200"}, rc.APPLICATION_CRASH),
        ("ready but not converged", rolling(), {"expired": "readiness"}, rc.STABILIZATION_TIMEOUT),
        ("window broken without cause", snapshot(deployment(available=0, unavailable=1), [pod()]),
         {"stability_broken": True, "phase": "stabilization"}, rc.STABILIZATION_TIMEOUT),
        ("progress deadline in startup", snapshot(
            deployment(total=2, ready=1, updated=1, available=1, unavailable=1, conditions=[progress_deadline_exceeded()]),
            [pod(name=OLD_POD, template_hash=OLD_HASH), pod(started=False, ready=False)]),
         {"expired": "startup"}, rc.STARTUP_TIMEOUT),
    ]


@pytest.mark.parametrize("case", cases(), ids=[c[0] for c in cases()])
def test_each_observation_gets_its_class(case):
    _, observed, signals, expected = case
    result = classify(observed, **signals)
    assert result.failure_class == expected, result.evidence
    assert result.message == rc.MESSAGES[expected] or expected in {rc.INFRASTRUCTURE_FAILURE, rc.STARTUP_TIMEOUT}
    if expected != rc.HEALTHY:
        assert result.evidence, "every rejection carries the evidence that decided it"


def test_every_class_is_covered_by_a_case():
    assert {c[3] for c in cases()} == set(rc.CLASSES)


def test_evidence_names_the_deciding_signal():
    result = classify(rolling(state=waiting("ErrImagePull", IMAGE_PULL_MESSAGE), started=False, ready=False,
                              phase="Pending"), expired="startup")
    assert any("ErrImagePull" in line and "no such host" in line for line in result.evidence)
    assert result.phase == "startup"
    oom = classify(rolling(state=waiting("CrashLoopBackOff", CRASH_BACKOFF), started=False, ready=False, restarts=4,
                           last_state=terminated("OOMKilled", 137)))
    assert any("OOMKilled" in line and "exit code 137" in line for line in oom.evidence)
    stalled = classify(snapshot(deployment(total=2, ready=1, updated=1, available=1, unavailable=1,
                                           conditions=[progress_deadline_exceeded()]),
                                [pod(started=False, ready=False)]), expired="startup")
    assert any("ProgressDeadlineExceeded" in line for line in stalled.evidence)


def test_old_replicas_never_decide_the_class():
    # The previous release's pod is crash-looping; the candidate is fine.
    observed = snapshot(deployment(), [pod(), pod(name=OLD_POD, template_hash=OLD_HASH, restarts=7, ready=False,
                                              started=False, state=waiting("CrashLoopBackOff", CRASH_BACKOFF))])
    assert [p["metadata"]["name"] for p in candidate_pods(observed)] == [NEW_POD]
    assert classify(observed).failure_class == rc.HEALTHY
    assert fatal_signals(observed) == []
    # And the old ready pod never makes a broken candidate healthy.
    broken = rolling(state=waiting("CrashLoopBackOff", CRASH_BACKOFF), started=False, ready=False, restarts=2)
    assert classify(broken).failure_class == rc.CRASH_LOOP_BACKOFF


def test_resolved_events_do_not_outlive_their_condition():
    # The pod was briefly unschedulable and had a pull retry, but it is now placed, started and Ready.
    observed = snapshot(deployment(), [pod()], [
        event("FailedScheduling", "0/1 nodes are available: 1 Insufficient memory."),
        event("Failed", 'Failed to pull image "ghcr.io/acme/app:new": i/o timeout'),
        event("FailedCreatePodSandBox", "Failed to create pod sandbox: rpc error"),
    ])
    assert classify(observed).failure_class == rc.HEALTHY
    # The same stale events do not hide a readiness failure.
    unready = snapshot(deployment(ready=0, available=0, unavailable=1), [pod(ready=False)], observed["events"])
    assert classify(unready, expired="readiness").failure_class == rc.READINESS_PROBE_FAILURE


def test_candidates_wait_for_the_controller_and_fall_back_without_replicasets():
    # The controller has not observed the new generation yet: no candidate can be named from ReplicaSets.
    pending = snapshot(deployment(observed=3), [pod(name=OLD_POD, template_hash=OLD_HASH)])
    assert candidate_pods(pending) == []
    assert classify(pending, expired="startup").failure_class == rc.STARTUP_TIMEOUT
    # Without ReplicaSet access the collector marks candidates itself and the evidence says so.
    marked = pod(state=waiting("CrashLoopBackOff", CRASH_BACKOFF), started=False, ready=False, restarts=2)
    marked["nexora_candidate"] = True
    old = pod(name=OLD_POD, template_hash=OLD_HASH)
    observed = snapshot(deployment(), [old, marked], replica_sets=[], errors=["replicasets unavailable (ApiException)"])
    result = classify(observed)
    assert result.failure_class == rc.CRASH_LOOP_BACKOFF
    assert any("fallback" in line for line in result.evidence)
    assert any("replicasets unavailable" in line for line in result.evidence)


def test_fatal_signals_stop_early_only_on_decisive_evidence():
    assert fatal_signals(rolling(state=waiting("CrashLoopBackOff", CRASH_BACKOFF), started=False, ready=False,
                                 restarts=2))
    assert fatal_signals(rolling(state=terminated("OOMKilled", 137), started=False, ready=False))
    assert fatal_signals(rolling(restarts=1, last_state=terminated("Error", 1)))
    assert fatal_signals(rolling(phase="Failed", reason="Evicted", containers=False, ready=False))
    assert fatal_signals(rolling(state=terminated("Error", 1), started=False, ready=False))  # exited, not restarted yet
    assert not fatal_signals(rolling(state=terminated("Completed", 0), started=False, ready=False))
    # A registry can recover and probes are judged against their deadlines.
    assert not fatal_signals(rolling(state=waiting("ImagePullBackOff", "Back-off pulling image"), started=False,
                                     ready=False, phase="Pending"))
    assert not fatal_signals(rolling(ready=False))
    assert not fatal_signals(rolling(started=False, ready=False))


def test_evidence_is_bounded():
    many = [event("Unhealthy", "Readiness probe failed: " + "x" * 2000, count=i) for i in range(2, 40)]
    result = classify(snapshot(deployment(ready=0, available=0, unavailable=1), [pod(ready=False)], many),
                      expired="readiness")
    assert len(result.evidence) <= rc.MAX_EVIDENCE
    assert all(len(line) <= rc.MAX_LINE for line in result.evidence)


def test_inconclusive_rejection_follows_the_phase():
    # Pods look fine but the verifier rejected (e.g. the Deployment status lagged at the deadline).
    lagging = snapshot(deployment(available=0, unavailable=1), [pod()])
    assert classify(lagging, phase="readiness").failure_class == rc.READINESS_PROBE_FAILURE
    assert classify(lagging, phase="stabilization").failure_class == rc.STABILIZATION_TIMEOUT
    assert classify(snapshot(deployment(), [running_pod_not_started()]), phase="startup").failure_class == \
        rc.STARTUP_TIMEOUT


def running_pod_not_started():
    return pod(state=running(), started=False, ready=False)


def test_classification_serializes():
    result = classify(converged(), health_check_error="RuntimeError: non-200")
    assert result.as_dict() == {"failure_class": rc.HEALTH_CHECK_FAILURE, "message": rc.MESSAGES[rc.HEALTH_CHECK_FAILURE],
                                "evidence": ["NEXORA health check failed: RuntimeError: non-200"], "phase": None}
    assert not result.accepted and classify(converged()).accepted


def test_a_killed_container_whose_probe_got_http_errors_is_a_readiness_failure():
    """Live trials (17 Dec): the startupProbe budget and the startup deadline are both 90 s, so whether the
    kubelet's kill came first decided the label. The app answered 503: it runs and reports itself unready."""
    from tests.rollout_fixtures import deployment, event, pod, snapshot

    observed = snapshot(deployment(ready=0, available=0, unavailable=1), [pod(ready=False)], [
        event("Unhealthy", "Startup probe failed: HTTP probe failed with statuscode: 503", count=25),
        event("Killing", "Container app failed startup probe, will be restarted", type_="Normal"),
    ])
    assert rc.classify(observed, expired="startup", phase="startup").failure_class == rc.READINESS_PROBE_FAILURE


def test_a_killed_container_that_never_answered_is_still_a_startup_timeout():
    from tests.rollout_fixtures import deployment, event, pod, snapshot

    observed = snapshot(deployment(ready=0, available=0, unavailable=1), [pod(ready=False)], [
        event("Unhealthy", 'Startup probe failed: Get "http://10.0.0.1:8000/health": connection refused', count=25),
        event("Killing", "Container app failed startup probe, will be restarted", type_="Normal"),
    ])
    assert rc.classify(observed, expired="startup", phase="startup").failure_class == rc.STARTUP_TIMEOUT
