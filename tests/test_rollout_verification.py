"""Phased release verification: separate deadlines, stability window, and the class each rejection gets."""

import copy

import pytest
from sqlalchemy import select

from backend.core.config import Settings
from backend.models.tables import OperationReceipt, RollbackEvent
from backend.services import rollout_classifier as rc
from backend.services.rollback_service import deploy, failure_receipt_id
from backend.services.rollout_verification import RolloutDeadlines, deadlines_for, verify_rollout
from tests.rollout_fixtures import (
    REVISION, converged, deployment, event, pod, progress_deadline_exceeded, rolling, snapshot, terminated, waiting,
)
from tests.test_rollback import FakeCluster

DEADLINES = RolloutDeadlines(90, 15, 15)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Script:
    """A controller whose observations follow a script keyed by elapsed seconds since the patch."""

    def __init__(self, clock, timeline, smoke_error=None):
        self.clock, self.timeline, self.smoke_error = clock, timeline, smoke_error
        self.start = clock()
        self.calls = 0
        self.smoked = []

    def rollout_snapshot(self, name):
        self.calls += 1
        elapsed = self.clock() - self.start
        current = None
        for at, observed in self.timeline:
            if elapsed >= at:
                current = observed
        if isinstance(current, Exception):
            raise current
        return copy.deepcopy(current)

    def smoke(self, name):
        self.smoked.append(self.clock() - self.start)
        if self.smoke_error:
            raise RuntimeError(self.smoke_error)


def run(timeline, deadlines=DEADLINES, smoke_error=None):
    clock = Clock()
    kube = Script(clock, timeline, smoke_error)
    outcome = verify_rollout(kube, "nexora-app", deadlines, smoke=kube.smoke, clock=clock, sleep=clock.sleep)
    return outcome, kube


CREATING = rolling(state=waiting("ContainerCreating"), started=False, ready=False, phase="Pending")
STARTING = rolling(started=False, ready=False)  # running, startupProbe not passed yet
STARTED = rolling(ready=False)                  # startupProbe passed, not Ready yet


def test_healthy_release_passes_every_phase_and_the_stability_window():
    outcome, kube = run([(0, CREATING), (4, STARTING), (8, STARTED), (12, converged())])
    assert outcome.accepted and outcome.classification.failure_class == rc.HEALTHY
    assert outcome.timings["started"] == 8 and outcome.timings["ready"] == 12
    assert outcome.timings["health_checked"] == 12 and kube.smoked == [12]
    assert outcome.timings["stable"] >= 12 + DEADLINES.stabilization_seconds
    assert outcome.restarts == {"nexora-app-7c9f8b6d4-x2kq9/app": 0}
    assert outcome.expired is None


def test_slow_start_is_a_startup_timeout_not_a_readiness_failure():
    outcome, _ = run([(0, CREATING), (4, STARTING)])
    assert outcome.classification.failure_class == rc.STARTUP_TIMEOUT
    assert outcome.expired == "startup" and outcome.classification.phase == "startup"
    assert 90 <= outcome.timings["decided"] < 93


def test_a_slow_start_within_the_startup_deadline_is_accepted():
    # Started after 80 s: the old single 12 s deadline would have rejected this healthy release.
    outcome, _ = run([(0, STARTING), (80, STARTED), (84, converged())])
    assert outcome.accepted and outcome.timings["started"] == 80


def test_readiness_deadline_counts_from_startup():
    outcome, _ = run([(0, STARTING), (60, STARTED)])
    assert outcome.classification.failure_class == rc.READINESS_PROBE_FAILURE
    assert outcome.expired == "readiness"
    assert 60 + 15 <= outcome.timings["decided"] < 60 + 15 + 3


def test_ready_pods_that_never_converge_are_a_stabilization_timeout():
    outcome, _ = run([(0, STARTED), (2, rolling())])
    assert outcome.classification.failure_class == rc.STABILIZATION_TIMEOUT
    assert outcome.expired == "readiness"


def test_crash_loop_is_rejected_without_waiting_for_a_deadline():
    crash = rolling(state=waiting("CrashLoopBackOff", "back-off 10s restarting failed container"), started=False,
                    ready=False, restarts=2, last_state=terminated("Error", 1))
    outcome, _ = run([(0, CREATING), (6, crash)])
    assert outcome.classification.failure_class == rc.CRASH_LOOP_BACKOFF
    assert outcome.timings["decided"] == 6 and outcome.expired is None


def test_image_pull_waits_for_the_startup_deadline_and_is_classified():
    pulling = rolling(state=waiting("ImagePullBackOff", 'Back-off pulling image "registry.invalid/x:1"'),
                      started=False, ready=False, phase="Pending")
    outcome, _ = run([(0, pulling)])
    assert outcome.classification.failure_class == rc.IMAGE_PULL_FAILURE
    assert outcome.expired == "startup"


def test_progress_deadline_is_evidence_not_an_early_exit():
    """Kubernetes' stall condition can outlive the rollout that caused it (live trials, 16 Dec), so the startup
    deadline decides; the condition is still reported in the evidence."""
    stalled = snapshot(deployment(total=2, ready=1, updated=1, available=1, unavailable=1,
                                  conditions=[progress_deadline_exceeded()]),
                       rolling(started=False, ready=False)["pods"])
    outcome, _ = run([(0, STARTING), (30, stalled)])
    assert outcome.classification.failure_class == rc.STARTUP_TIMEOUT
    assert outcome.timings["decided"] >= DEADLINES.startup_seconds
    assert any("ProgressDeadlineExceeded" in line for line in outcome.classification.evidence)


def test_failed_http_check_is_a_health_check_failure():
    outcome, kube = run([(0, converged())], smoke_error="Application health endpoint did not confirm status=ok")
    assert outcome.classification.failure_class == rc.HEALTH_CHECK_FAILURE
    assert kube.smoked == [0]
    assert any("status=ok" in line for line in outcome.classification.evidence)


def test_restart_inside_the_stability_window_rejects_the_release():
    restarted = snapshot(deployment(), [pod(restarts=1, last_state=terminated("Error", 1))])
    outcome, _ = run([(0, converged()), (6, restarted)])
    assert outcome.classification.failure_class == rc.APPLICATION_CRASH
    assert outcome.classification.phase == "stabilization"


def test_lost_readiness_inside_the_stability_window_rejects_the_release():
    unready = snapshot(deployment(ready=0, available=0, unavailable=1), [pod(ready=False)],
                       [event("Unhealthy", "Readiness probe failed: HTTP probe failed with statuscode: 503")])
    outcome, _ = run([(0, converged()), (4, unready)])
    assert outcome.classification.failure_class == rc.READINESS_PROBE_FAILURE
    assert outcome.classification.phase == "stabilization"


def test_zero_stability_window_accepts_after_the_http_check():
    outcome, kube = run([(0, converged())], deadlines=RolloutDeadlines(90, 15, 0))
    assert outcome.accepted and kube.calls == 1


def test_transient_api_errors_are_retried_and_persistent_ones_are_infrastructure():
    flaky = [(0, ConnectionError("reset")), (2, converged())]
    outcome, _ = run(flaky)
    assert outcome.accepted
    down, kube = run([(0, ConnectionError("connection refused"))])
    assert down.classification.failure_class == rc.INFRASTRUCTURE_FAILURE
    assert kube.calls == 3
    assert down.classification.evidence == ["cluster API error: ConnectionError"]


def test_deadline_settings_and_override():
    cfg = Settings(_env_file=None)
    deadlines = RolloutDeadlines.from_settings(cfg)
    assert deadlines == RolloutDeadlines(90, 15, 15)
    assert deadlines.worst_case_seconds == cfg.rollout_timeout == 120
    tuned = Settings(_env_file=None, startup_deadline_seconds=40, readiness_deadline_seconds=10, stabilization_seconds=5)
    assert RolloutDeadlines.from_settings(tuned).as_dict() == {
        "startup_seconds": 40.0, "readiness_seconds": 10.0, "stabilization_seconds": 5.0}

    class Experiment:
        rollout_deadlines = RolloutDeadlines(12, 0, 0)

    assert deadlines_for(Experiment()) == RolloutDeadlines(12, 0, 0)


def test_deadline_settings_read_the_environment(monkeypatch):
    monkeypatch.setenv("STARTUP_DEADLINE_SECONDS", "60")
    monkeypatch.setenv("STABILIZATION_SECONDS", "30")
    cfg = Settings(_env_file=None)
    assert (cfg.startup_deadline_seconds, cfg.readiness_deadline_seconds, cfg.stabilization_seconds) == (60, 15, 30)


class ObservedCluster(FakeCluster):
    """The release fake with pod/event observation: the candidate image decides what Kubernetes reports."""

    rollout_deadlines = RolloutDeadlines(90, 15, 0)

    def __init__(self, broken):
        super().__init__()
        self.broken = broken

    def rollout_snapshot(self, name):
        image = self.data["spec"]["template"]["spec"]["containers"][0]["image"]
        if image == "new:broken":
            return self.broken
        current = converged()
        current["deployment"]["spec"]["template"] = copy.deepcopy(self.data["spec"]["template"])
        current["deployment"]["metadata"]["annotations"] = {
            **self.data["metadata"]["annotations"], "deployment.kubernetes.io/revision": REVISION}
        return current


@pytest.fixture
def restores(monkeypatch):
    # Never sleep for real on the release path: a wrong fixture would otherwise wait out a 90 s deadline.
    clock = Clock()
    monkeypatch.setattr("backend.services.rollout_verification.time", type("T", (), {
        "monotonic": staticmethod(clock), "sleep": staticmethod(clock.sleep)}))

    def wait(kube, name):  # the rollback target becomes healthy at once
        kube.data["status"]["observedGeneration"] = kube.data["metadata"]["generation"]
        return kube.raw(name)

    monkeypatch.setattr("backend.services.rollback_service.wait_healthy", wait)


def session():
    from backend.core.database import get_db
    from backend.main import app

    return next(app.dependency_overrides[get_db]())


def test_rejected_release_records_and_exposes_its_class(client, restores):
    db = session()
    crash = rolling(state=waiting("CrashLoopBackOff", "back-off 20s restarting failed container=app"),
                    started=False, ready=False, restarts=3, last_state=terminated("Error", 1))
    kube = ObservedCluster(crash)
    result = deploy(kube, "nexora-app", "new:broken", db)
    assert result["status"] == "deployment_failed" and result["recovery"]["status"] == "recovered"
    assert result["failure_class"] == rc.CRASH_LOOP_BACKOFF
    assert result["cause"] == "RuntimeError"  # unchanged meaning: not a deadline expiry
    failure = result["failure"]
    assert failure["message"] == rc.MESSAGES[rc.CRASH_LOOP_BACKOFF]
    assert any("CrashLoopBackOff" in line for line in failure["evidence"])
    assert failure["deadlines"] == {"startup_seconds": 90, "readiness_seconds": 15, "stabilization_seconds": 0}
    assert failure["restarts"] == {"nexora-app-7c9f8b6d4-x2kq9/app": 3}

    event_row = db.scalar(select(RollbackEvent))
    assert event_row.reason.startswith("New release failed: crash_loop_backoff: ")
    assert db.get(OperationReceipt, failure_receipt_id(event_row.deployment_id)).result == failure

    history = client.get("/api/deployment-history").json()
    by_status = {row["status"]: row for row in history}
    assert by_status["failed"]["failure_class"] == rc.CRASH_LOOP_BACKOFF
    assert by_status["failed"]["failure"]["evidence"] == failure["evidence"]
    assert by_status["recovered"]["failure_class"] is None
    rollbacks = client.get("/api/rollback-history").json()
    assert rollbacks[0]["failure_class"] == rc.CRASH_LOOP_BACKOFF and rollbacks[0]["status"] == "recovered"


def test_deadline_rejection_keeps_timeout_cause(client, restores):
    db = session()
    kube = ObservedCluster(rolling(started=False, ready=False))
    kube.rollout_deadlines = RolloutDeadlines(0, 15, 0)  # startup deadline already over at the first observation
    result = deploy(kube, "nexora-app", "new:broken", db)
    assert result["failure_class"] == rc.STARTUP_TIMEOUT and result["cause"] == "TimeoutError"
    assert result["failure"]["expired_deadline"] == "startup"


def test_accepted_release_reports_its_verification(client, restores):
    db = session()
    kube = ObservedCluster(None)
    result = deploy(kube, "nexora-app", "new:good", db)
    assert result["status"] == "healthy" and result["failure_class"] == rc.HEALTHY
    assert result["verification"]["timings"]["ready"] >= 0
    assert result["verification"]["deadlines"]["startup_seconds"] == 90


def test_evidence_is_redacted_before_it_is_stored(client, restores):
    db = session()
    leaky = rolling(state=waiting("CreateContainerConfigError", "invalid env: API_KEY=abc123secret"), started=False,
                    ready=False, phase="Pending")
    result = deploy(ObservedCluster(leaky), "nexora-app", "new:broken", db)
    assert result["failure_class"] == rc.APPLICATION_CRASH
    assert not any("abc123secret" in line for line in result["failure"]["evidence"])


def stale_stall(minutes_ago=60):
    import datetime as dt

    condition = progress_deadline_exceeded()
    condition["lastUpdateTime"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes_ago)).isoformat()
    return condition


def with_condition(observed, condition):
    observed = copy.deepcopy(observed)
    observed["deployment"]["status"]["conditions"] = [condition]
    return observed


def test_a_stall_left_over_from_an_earlier_rollout_does_not_reject_a_healthy_release():
    """Live trial finding (16 Dec): after a failed rollout is restored, ProgressDeadlineExceeded can linger."""
    stale = stale_stall()
    outcome, _ = run([(0, with_condition(CREATING, stale)), (8, with_condition(STARTED, stale)),
                      (12, with_condition(converged(), stale))])
    assert outcome.accepted and outcome.classification.failure_class == rc.HEALTHY


def test_a_stall_reported_during_this_rollout_still_rejects_it_at_the_startup_deadline():
    fresh = stale_stall(minutes_ago=0)
    outcome, _ = run([(0, with_condition(CREATING, fresh))])
    assert not outcome.accepted and outcome.expired == "startup"
    assert outcome.timings["decided"] >= DEADLINES.startup_seconds


def test_wait_healthy_survives_a_fresh_stall_left_by_the_rollout_it_just_restored():
    """The 16 Dec trial run: the restore follows Kubernetes' 90 s deadline within seconds, so the leftover
    stall carries a fresh timestamp while the failed pod terminates."""
    from backend.services.rollback_service import wait_healthy
    from tests.rollout_fixtures import deployment as dep

    settling = dep(total=2, ready=1, updated=1, available=1, conditions=[stale_stall(minutes_ago=0)])
    settling["status"]["terminatingReplicas"] = 1

    class Kube:
        rollout_timeout = 30
        reads = 0

        def raw(self, name):
            self.reads += 1
            return settling if self.reads < 3 else dep(conditions=[stale_stall(minutes_ago=0)])

    import backend.services.rollback_service as rs

    original, rs.time.sleep = rs.time.sleep, lambda seconds: None
    try:
        assert wait_healthy(Kube(), "nexora-app")["status"]["readyReplicas"] == 1
    finally:
        rs.time.sleep = original


def test_progress_deadline_counts_only_for_the_observed_current_spec_and_this_wait():
    import datetime as dt

    from backend.services.kubernetes_service import progress_deadline_exceeded as exceeded
    from tests.rollout_fixtures import deployment as dep

    now = dt.datetime.now(dt.timezone.utc)
    assert exceeded(dep(conditions=[progress_deadline_exceeded()]))  # no time given: as before
    assert not exceeded(dep(conditions=[progress_deadline_exceeded()], observed=3, generation=4))  # not observed yet
    assert not exceeded(dep(conditions=[stale_stall()]), since=now)
    assert exceeded(dep(conditions=[stale_stall(minutes_ago=0)]), since=now - dt.timedelta(seconds=5))


def test_wait_healthy_ignores_a_stale_stall_while_the_restored_release_settles():
    from backend.services.rollback_service import wait_healthy
    from tests.rollout_fixtures import deployment as dep

    settling = dep(total=2, ready=1, updated=1, available=1, unavailable=0, conditions=[stale_stall()])
    settling["status"]["terminatingReplicas"] = 1  # the failed pod is still terminating

    class Kube:
        rollout_timeout = 30
        reads = 0

        def raw(self, name):
            self.reads += 1
            return settling if self.reads < 3 else dep(conditions=[stale_stall()])

    import backend.services.rollback_service as rs

    original, rs.time.sleep = rs.time.sleep, lambda seconds: None
    try:
        assert wait_healthy(Kube(), "nexora-app")["status"]["readyReplicas"] == 1
    finally:
        rs.time.sleep = original


def test_a_rejected_pod_terminating_during_the_stability_window_does_not_break_it():
    """Live trials (17 Dec): restoring a readiness fault returns to the old, already-ready ReplicaSet; the
    rejected pod then terminates inside the 15 s window, and that failed the restore as stabilization_timeout."""
    leaving = copy.deepcopy(converged())
    leaving["deployment"]["status"]["terminatingReplicas"] = 1
    outcome, _ = run([(0, converged()), (3, leaving), (12, leaving)])
    assert outcome.accepted and outcome.classification.failure_class == rc.HEALTHY


def test_a_restart_of_the_release_itself_still_breaks_the_stability_window():
    restarted = copy.deepcopy(converged())
    restarted["pods"][0]["status"]["containerStatuses"][0]["restartCount"] = 1
    outcome, _ = run([(0, converged()), (5, restarted)])
    assert not outcome.accepted


def test_a_replaced_pod_still_counted_unavailable_does_not_break_the_stability_window():
    """Live trials under inference load (17 Dec): after a restore the Deployment still counted the rejected
    release's pod as unavailable while the controller scaled it away; the restored pods stayed Ready."""
    lagging = copy.deepcopy(converged())
    # The values recorded by the live run: the rejected pod is terminating, not counted in replicas.
    lagging["deployment"]["status"].update(replicas=1, unavailableReplicas=0, terminatingReplicas=1)
    outcome, _ = run([(0, converged()), (3, lagging), (12, lagging)])
    assert outcome.accepted and outcome.classification.failure_class == rc.HEALTHY


def test_a_release_pod_losing_readiness_still_breaks_the_stability_window():
    unready = copy.deepcopy(converged())
    unready["pods"][0]["status"]["conditions"] = [{"type": "Ready", "status": "False"}]
    outcome, _ = run([(0, converged()), (5, unready)])
    assert not outcome.accepted


def test_a_pod_leaving_the_snapshot_during_the_stability_window_does_not_break_it():
    """Live trials under inference load (17 Dec): the restore's window compared restart dicts with ==, so a
    rejected pod that was counted at the start and then left the snapshot failed a healthy restore."""
    from tests.rollout_fixtures import OLD_HASH, pod

    two = copy.deepcopy(converged())
    leaving = pod(name="nexora-app-old-leaving", template_hash=OLD_HASH)
    leaving["metadata"]["labels"]["pod-template-hash"] = two["pods"][0]["metadata"]["labels"]["pod-template-hash"]
    two["pods"].append(leaving)
    outcome, _ = run([(0, two), (3, converged()), (12, converged())])
    assert outcome.accepted and outcome.classification.failure_class == rc.HEALTHY


def test_a_new_pod_appearing_in_the_stability_window_breaks_it_and_says_why():
    from tests.rollout_fixtures import pod

    replaced = copy.deepcopy(converged())
    replacement = pod(name="nexora-app-7c9f8b6d4-new01")
    replaced["pods"] = [replacement]
    outcome, _ = run([(0, converged()), (5, replaced)])
    assert not outcome.accepted
    assert any("replacement" in line for line in outcome.classification.evidence)


def test_a_rejected_pod_still_terminating_does_not_hold_the_restored_release_unready():
    """Live trials under inference load (17 Dec): the restored release was Ready at once, but the rejected
    readiness-fault pod took longer than the 15 s readiness deadline to terminate (terminating=1)."""
    terminating = copy.deepcopy(converged())
    terminating["deployment"]["status"]["terminatingReplicas"] = 1
    outcome, _ = run([(0, terminating), (60, converged())])
    assert outcome.accepted and outcome.timings["ready"] == 0


def test_an_unready_release_pod_still_expires_the_readiness_deadline_with_a_reason():
    outcome, _ = run([(0, STARTED)])
    assert not outcome.accepted and outcome.expired == "readiness"
    assert any("readiness deadline expired" in line for line in outcome.classification.evidence)
