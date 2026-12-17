"""Fenced writes, recovery outcomes, DB-failure isolation and interrupted operations for application releases.

Every scenario runs the production KubernetesService (lease, renewal, fence claim, fenced JSON patch) against
tests/fake_kube_api.FakeApiServer, which evaluates JSON-patch `test` operations, generations and Lease
preconditions the way the API server does. Only the rollout verifier is scripted per scenario.
"""
import copy
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from backend.models.tables import Deployment, OperationReceipt, RollbackEvent
from backend.services import fencing, outcome_journal, recovery_sweep, rollback_service
from backend.services.fencing import FencedOut
from backend.services.rollback_service import deploy, rollback
from tests.fake_kube_api import NAME, FakeApiServer, apply_json_patch, controller


def session():
    from backend.core.database import get_db
    from backend.main import app

    return next(app.dependency_overrides[get_db]())


@pytest.fixture
def env(client, tmp_path, monkeypatch):
    """A fake API server, a journal path, and no real sleeping on retry paths."""
    monkeypatch.setenv("NEXORA_OUTCOME_JOURNAL", str(tmp_path / "journal" / "release-outcomes.jsonl"))
    monkeypatch.setattr(rollback_service, "time", SimpleNamespace(monotonic=__import__("time").monotonic,
                                                                  sleep=lambda s: None))
    return SimpleNamespace(server=FakeApiServer(), root=tmp_path)


def script(monkeypatch, *steps):
    """Replace the rollout verifier with `steps`, one per call (release, then restore). A step receives the
    controller and returns None (the rollout converges and is accepted) or raises."""
    calls = list(steps)

    def verify(kube, name):
        step = calls.pop(0) if calls else None
        if step is not None:
            step(kube)
        kube.apps.converge()
        return kube.raw(name), None

    monkeypatch.setattr(rollback_service, "verify_release", verify)
    return calls


def broken(kube):
    raise TimeoutError("release never became Ready")


def events(db):
    return list(db.scalars(select(RollbackEvent).order_by(RollbackEvent.id)))


# ----------------------------------------------------------------------------- fencing primitives


def test_release_claims_a_new_fence_and_every_write_is_conditioned_on_it(env, monkeypatch):
    script(monkeypatch, None)
    kube = controller(env.server, env.root, "a")
    result = deploy(kube, NAME, "new:good", session())
    assert result["status"] == "healthy" and env.server.image() == "new:good"
    claim, release = env.server.writes
    assert claim[0] == {"op": "test", "path": "/metadata/resourceVersion", "value": "100"}
    annotations = env.server.deployment["metadata"]["annotations"]
    assert annotations[fencing.FENCE] == "1" and annotations[fencing.FENCE_HOLDER] == kube.holder
    # The release patch starts with the fence, the holder and the generation that was judged healthy.
    assert release[:3] == [
        {"op": "test", "path": "/metadata/annotations/nexora.io~1fence", "value": "1"},
        {"op": "test", "path": "/metadata/annotations/nexora.io~1fence-holder", "value": kube.holder},
        {"op": "test", "path": "/metadata/generation", "value": 3}]
    assert env.server.lease is None  # released with its uid precondition
    # The next operation gets a higher token on the same Deployment.
    script(monkeypatch, None)
    deploy(controller(env.server, env.root, "b"), NAME, "new:better", session())
    assert env.server.deployment["metadata"]["annotations"][fencing.FENCE] == "2"


def test_a_claim_is_atomic_against_any_write_since_it_was_read(env):
    read = env.server.read_namespaced_deployment(NAME, "nexora")
    env.server.operator_change("operator:hotfix")
    with pytest.raises(Exception) as refused:
        apply_json_patch(env.server.deployment, fencing.claim_operations(read, 1, "x"))
    assert getattr(refused.value, "status", None) == 422


def test_refusal_is_fenced_out_for_a_newer_token_and_superseded_for_a_newer_generation():
    dep = copy.deepcopy(__import__("tests.fake_kube_api", fromlist=["x"]).base_deployment())
    dep["metadata"]["annotations"].update({fencing.FENCE: "4", fencing.FENCE_HOLDER: "me"})
    assert isinstance(fencing.refused(dep, 3, "me", 3), FencedOut)
    assert isinstance(fencing.refused(dep, 4, "other", 3), FencedOut)
    assert isinstance(fencing.refused(dep, 4, "me", 2), fencing.Superseded)
    assert fencing.refused(dep, 4, "me", 3) is None
    assert isinstance(fencing.refused(None, 4, "me", 3), FencedOut)


def test_keep_alive_renews_a_long_operation_and_detects_a_lost_lease(env):
    kube = controller(env.server, env.root, "a")
    kube.acquire(NAME)
    version = env.server.lease.metadata.resource_version
    kube.keep_alive()  # renewed moments ago: nothing to do
    assert env.server.lease.metadata.resource_version == version
    kube.renewed_at = None
    env.server.age_lease(kube.lease_seconds() / 2)  # half the duration has passed: still ours, renewed
    kube.keep_alive()
    assert env.server.lease.metadata.resource_version != version
    assert env.server.lease.spec.renew_time > datetime.now(timezone.utc) - timedelta(seconds=5)
    env.server.age_lease(kube.lease_seconds() + 60)  # stalled past the lease: no longer ours
    kube.renewed_at = None
    with pytest.raises(FencedOut):
        kube.keep_alive()
    kube.release()


# ----------------------------------------------------------------------------- concurrency scenarios


def test_two_simultaneous_releases_on_one_workload_exactly_one_proceeds(env, monkeypatch):
    proceed = threading.Event()

    def hold(kube):
        proceed.wait(10)  # the winner stays inside its release until the loser has been refused

    script(monkeypatch, hold)
    barrier, results = threading.Barrier(2), {}

    def run(label, image):
        kube = controller(env.server, env.root, label)
        barrier.wait()
        try:
            results[label] = deploy(kube, NAME, image, session())
        except HTTPException as exc:
            results[label] = exc
            proceed.set()

    threads = [threading.Thread(target=run, args=(label, f"new:{label}")) for label in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    refused = [r for r in results.values() if isinstance(r, HTTPException)]
    healthy = [r for r in results.values() if isinstance(r, dict) and r["status"] == "healthy"]
    assert len(refused) == 1 and len(healthy) == 1 and refused[0].status_code == 409
    assert env.server.image() == healthy[0]["image"]
    assert len(env.server.writes) == 2  # one claim and one release patch, both by the winner


def test_lease_expiry_mid_release_fences_out_the_old_holder_on_its_next_write(env, monkeypatch):
    """A stalls past its Lease while verifying; B takes the expired Lease over and claims the Deployment. A's
    verification then fails, and its restore - its next write - is refused: A does not overwrite B."""
    newer = controller(env.server, env.root, "b")

    def stall_then_fail(kube):
        env.server.age_lease(kube.lease_seconds() + 60)
        newer.acquire(NAME)
        newer.claim_fence(NAME)
        raise TimeoutError("release never became Ready")

    script(monkeypatch, stall_then_fail)
    db = session()
    result = deploy(controller(env.server, env.root, "a"), NAME, "new:broken", db)
    assert result["status"] == "deployment_failed"
    assert result["recovery"]["status"] == fencing.FENCED_OUT
    assert env.server.image() == "new:broken"  # A's restore never reached the Deployment
    assert [e.status for e in events(db)] == [fencing.FENCED_OUT]
    assert "recovery stopped: fenced_out" in events(db)[0].reason
    assert env.server.lease.spec.holder_identity == newer.holder  # A's release never deleted B's Lease
    newer.release()


def test_a_stale_write_that_slips_past_the_lease_check_is_refused_by_the_fence(env, monkeypatch):
    """The race the Lease check alone cannot close: A's renewal succeeds, A pauses, B takes over and claims,
    then A's write arrives. The API server's `test` on the fence token refuses it atomically."""
    a, b = controller(env.server, env.root, "a"), controller(env.server, env.root, "b")
    a.acquire(NAME)
    a.claim_fence(NAME)
    monkeypatch.setattr(a, "renew", lambda: None)  # A's last renewal happened just before it paused
    env.server.age_lease(a.lease_seconds() + 60)
    b.acquire(NAME)
    b.claim_fence(NAME)
    with pytest.raises(FencedOut):
        a.patch(NAME, {"spec": {"template": {"spec": {"containers": [{"name": "app", "image": "stale:a"}]}}}},
                fence={"generation": None})
    assert env.server.image() == "old:healthy"
    b.release()
    a.local_lock.close()


def test_losing_the_lease_while_verifying_ends_the_release_without_restoring(env, monkeypatch):
    newer = controller(env.server, env.root, "b")

    def lose_lease(kube):
        env.server.age_lease(kube.lease_seconds() + 60)
        newer.acquire(NAME)
        kube.renewed_at = None
        kube.keep_alive()  # the verifier's next observation renews first: the Lease is gone

    script(monkeypatch, lose_lease)
    db = session()
    result = deploy(controller(env.server, env.root, "a"), NAME, "new:maybe", db)
    assert result["status"] == fencing.FENCED_OUT and "nothing was restored" in result["detail"]
    assert events(db) == []  # no restore attempted
    assert [r.status for r in db.scalars(select(Deployment))] == [fencing.FENCED_OUT]
    newer.release()


def test_operator_change_during_release_aborts_recovery_as_superseded(env, monkeypatch):
    def operator_hotfix(kube):
        env.server.operator_change("operator:hotfix")
        raise TimeoutError("release never became Ready")

    script(monkeypatch, operator_hotfix)
    db = session()
    result = deploy(controller(env.server, env.root, "a"), NAME, "new:broken", db)
    assert result["recovery"]["status"] == fencing.SUPERSEDED
    assert env.server.image() == "operator:hotfix"  # the operator's deployment is not overwritten
    (event,) = events(db)
    assert event.status == "superseded_by_newer_deployment" and "generation" in event.reason


def test_operator_change_while_the_restore_is_verified_is_superseded_not_recovered(env, monkeypatch):
    script(monkeypatch, broken, lambda kube: env.server.operator_change("operator:hotfix"))
    db = session()
    result = deploy(controller(env.server, env.root, "a"), NAME, "new:broken", db)
    assert result["recovery"]["status"] == fencing.SUPERSEDED
    assert env.server.image() == "operator:hotfix"
    assert [r.status for r in db.scalars(select(Deployment))] == ["failed"]  # no "recovered" row


def test_release_refused_when_the_deployment_changed_after_it_was_judged(env, monkeypatch):
    script(monkeypatch, None)
    kube = controller(env.server, env.root, "a")
    original = kube.claim_fence

    def claim_then_operator(name):
        token = original(name)
        env.server.operator_change("operator:hotfix")  # lands between the health check and the release patch
        return token

    monkeypatch.setattr(kube, "claim_fence", claim_then_operator)
    with pytest.raises(HTTPException) as refused:
        deploy(kube, NAME, "new:good", session())
    assert refused.value.status_code == 409 and fencing.SUPERSEDED in refused.value.detail
    assert env.server.image() == "operator:hotfix"
    assert env.server.lease is None


def test_concurrent_rollback_is_refused_while_a_release_holds_the_lock_then_recovers(env, monkeypatch):
    db = session()
    attempts = []

    def rollback_meanwhile(kube):
        try:
            rollback(controller(env.server, env.root, "b"), NAME, session(), "operator rollback")
        except HTTPException as exc:
            attempts.append(exc.status_code)

    script(monkeypatch, rollback_meanwhile)
    assert deploy(controller(env.server, env.root, "a"), NAME, "new:good", db)["status"] == "healthy"
    assert attempts == [409] and env.server.image() == "new:good"
    # With the lock free, the rollback restores the saved healthy template under its own fence.
    script(monkeypatch, None)
    result = rollback(controller(env.server, env.root, "b"), NAME, db, "operator rollback")
    assert result["status"] == fencing.RECOVERED and env.server.image() == "old:healthy"
    assert env.server.deployment["metadata"]["annotations"][fencing.FENCE] == "2"


def test_rollback_does_not_overwrite_a_change_made_after_it_read_the_deployment(env, monkeypatch):
    script(monkeypatch, None)
    deploy(controller(env.server, env.root, "a"), NAME, "new:good", session())
    kube = controller(env.server, env.root, "b")
    original = kube.claim_fence

    def claim_then_operator(name):
        token = original(name)
        env.server.operator_change("operator:hotfix")
        return token

    monkeypatch.setattr(kube, "claim_fence", claim_then_operator)
    db = session()
    result = rollback(kube, NAME, db, "operator rollback")
    assert result["status"] == fencing.SUPERSEDED and env.server.image() == "operator:hotfix"


# ----------------------------------------------------------------------------- DB failure isolation


def failing_commits(db, failures):
    """Make the next `failures` commits of `db` fail like a locked/unreachable database."""
    real, state = db.commit, {"left": failures}

    def commit():
        if state["left"]:
            state["left"] -= 1
            raise OperationalError("COMMIT", {}, Exception("database is locked"))
        return real()

    db.commit = commit
    return state


def test_transient_db_failure_recording_an_accepted_release_is_retried_never_rolled_back(env, monkeypatch):
    script(monkeypatch, None)
    db = session()
    failing_commits(db, 1)
    result = deploy(controller(env.server, env.root, "a"), NAME, "new:good", db)
    assert result["status"] == "healthy" and result["deployment_id"] and "record" not in result
    assert env.server.image() == "new:good" and events(db) == []
    (row,) = db.scalars(select(Deployment))
    assert row.status == "healthy" and row.id == result["deployment_id"]
    assert outcome_journal.pending() == []


def test_persistent_db_failure_journals_the_outcome_and_the_sweep_records_it_once(env, monkeypatch):
    script(monkeypatch, None)
    db = session()
    failing_commits(db, 100)
    result = deploy(controller(env.server, env.root, "a"), NAME, "new:good", db)
    assert result["status"] == "healthy" and result["deployment_id"] is None
    assert result["record"]["status"] == "pending"
    assert env.server.image() == "new:good" and len(env.server.writes) == 2  # claim + release: no restore
    (entry,) = outcome_journal.pending()
    assert entry["row"]["status"] == "healthy" and entry["row"]["image_reference"] == "new:good"
    healthy_db = session()
    assert recovery_sweep.sweep(healthy_db, cluster_for=lambda e: None)["replayed"] == 1
    assert [r.status for r in healthy_db.scalars(select(Deployment))] == ["healthy"]
    assert healthy_db.get(OperationReceipt, entry["key"]) is not None
    assert recovery_sweep.sweep(healthy_db, cluster_for=lambda e: None)["replayed"] == 0  # idempotent
    assert [r.status for r in healthy_db.scalars(select(Deployment))] == ["healthy"]


def test_db_failure_on_a_rejected_release_still_restores_the_cluster(env, monkeypatch):
    script(monkeypatch, broken)
    db = session()
    failing_commits(db, 100)
    result = deploy(controller(env.server, env.root, "a"), NAME, "new:broken", db)
    assert result["recovery"]["status"] == fencing.RECOVERED and env.server.image() == "old:healthy"
    kinds = sorted(e["kind"] for e in outcome_journal.pending())
    assert kinds == ["deployment", "deployment", "rollback_event"]  # failed row, rollback, recovered row
    healthy_db = session()
    recovery_sweep.sweep(healthy_db, cluster_for=lambda e: None)
    assert sorted(r.status for r in healthy_db.scalars(select(Deployment))) == ["failed", "recovered"]
    assert [e.status for e in events(healthy_db)] == [fencing.RECOVERED]


def test_a_commit_that_landed_but_reported_an_error_is_not_recorded_twice(env, monkeypatch):
    script(monkeypatch, None)
    db = session()
    real, state = db.commit, {"done": False}

    def commit_then_fail():
        real()
        if not state["done"]:
            state["done"] = True
            raise OperationalError("COMMIT", {}, Exception("connection lost after commit"))

    db.commit = commit_then_fail
    result = deploy(controller(env.server, env.root, "a"), NAME, "new:good", db)
    assert result["status"] == "healthy"
    assert [r.status for r in db.scalars(select(Deployment))] == ["healthy"]


# ----------------------------------------------------------------------------- interrupted operations


class Observed:
    def __init__(self, server, holder=None):
        self.server, self.holder = server, holder

    def operation_holder(self):
        return self.holder

    def raw(self, name):
        return copy.deepcopy(self.server.deployment)


class Killed(BaseException):
    """The process dies (SIGKILL): no except clause runs."""


def test_a_rollback_interrupted_by_process_death_is_marked_interrupted_with_what_runs(env, monkeypatch):
    def die_during_restore(kube):
        raise Killed()

    script(monkeypatch, broken, die_during_restore)
    db = session()
    with pytest.raises(Killed):
        deploy(controller(env.server, env.root, "a"), NAME, "new:broken", db)
    (event,) = events(db)
    assert event.status == fencing.ATTEMPTING
    writes = len(env.server.writes)
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    assert recovery_sweep.sweep(db, cluster_for=lambda e: Observed(env.server), now=later)["interrupted"] == [event.id]
    db.refresh(event)
    assert event.status == fencing.INTERRUPTED
    assert "running now: old:healthy" in event.reason and "nothing was redeployed" in event.reason
    assert len(env.server.writes) == writes  # the sweep never writes to the cluster


def test_sweep_leaves_recent_rows_and_rows_whose_operation_still_holds_the_lease(env):
    db = session()
    old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)
    live = RollbackEvent(deployment_name=NAME, failed_revision="4", reason="r", status="attempting", created_at=old)
    fresh = RollbackEvent(deployment_name=NAME, failed_revision="5", reason="r", status="attempting")
    db.add_all([live, fresh])
    db.commit()
    busy = Observed(env.server, {"holder": "ctrl:op:" + NAME, "live": True})
    assert recovery_sweep.sweep(db, cluster_for=lambda e: busy)["interrupted"] == []
    done = recovery_sweep.sweep(db, cluster_for=lambda e: Observed(env.server))
    assert done["interrupted"] == [live.id]
    assert {e.id: e.status for e in events(db)} == {live.id: "interrupted", fresh.id: "attempting"}


def test_sweep_still_marks_a_row_when_the_cluster_cannot_be_read(env):
    db = session()
    old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)
    db.add(RollbackEvent(deployment_name=NAME, failed_revision="4", reason="r", status="attempting", created_at=old))
    db.commit()

    def unreachable(environment):
        raise RuntimeError("no kubeconfig")

    recovery_sweep.sweep(db, cluster_for=unreachable)
    (event,) = events(db)
    assert event.status == "interrupted" and "could not be reached (RuntimeError)" in event.reason


# ----------------------------------------------------------------------------- verified recovery


def test_restore_is_verified_with_the_rollout_verifier_and_a_rejected_restore_is_rollback_failed(client, monkeypatch):
    """The restored template is judged by the phased verifier (startup/readiness/stability), not a bare rollout
    status: a restore that crash-loops is rollback_failed with its class, even though the old single-deadline
    wait is never consulted."""
    from tests.rollout_fixtures import rolling, terminated, waiting
    from tests.test_rollout_verification import Clock, ObservedCluster

    clock = Clock()
    monkeypatch.setattr("backend.services.rollout_verification.time", type("T", (), {
        "monotonic": staticmethod(clock), "sleep": staticmethod(clock.sleep)}))

    def never(*args):
        raise AssertionError("recovery must use the rollout verifier")

    monkeypatch.setattr(rollback_service, "wait_healthy", never)
    crash = rolling(state=waiting("CrashLoopBackOff", "back-off 20s restarting failed container=app"),
                    started=False, ready=False, restarts=3, last_state=terminated("Error", 1))

    class Everything(ObservedCluster):
        def rollout_snapshot(self, name):
            return self.broken  # the restored template crashes too

    db = session()
    result = deploy(Everything(crash), NAME, "new:broken", db)
    assert result["recovery"]["status"] == fencing.ROLLBACK_FAILED
    assert "recovery verification failed: crash_loop_backoff" in events(db)[0].reason


def test_keep_alive_renews_when_the_machine_booted_moments_ago(env, monkeypatch):
    """time.monotonic() starts near zero after boot: a lease never renewed must still renew."""
    import time

    kube = controller(env.server, env.root, "a")
    kube.acquire(NAME)
    version = env.server.lease.metadata.resource_version
    kube.renewed_at = None
    monkeypatch.setattr(time, "monotonic", lambda: 5.0)
    kube.keep_alive()
    assert env.server.lease.metadata.resource_version != version


def test_keep_alive_does_nothing_without_a_held_lease(env):
    """Waiting for a fixture before acquire (the trial harness) or after release must not renew anything."""
    kube = controller(env.server, env.root, "a")
    kube.keep_alive()  # never acquired: no Lease to renew, no error
    assert env.server.lease is None
    kube.acquire(NAME)
    kube.release()
    kube.keep_alive()  # released: does not try to renew the deleted Lease
    assert env.server.lease is None


def test_a_restore_by_an_operation_that_never_claimed_a_fence_is_fenced_out_not_a_crash(env, monkeypatch):
    """Live trial finding (17 Dec): the trial harness took the Lease but no fence token, and the refused
    restore crashed on int(None) and was recorded as a generic rollback_failed."""
    from backend.services.rollback_service import restore

    script(monkeypatch, None)
    kube = controller(env.server, env.root, "a")
    kube.acquire(NAME)
    previous = copy.deepcopy(env.server.deployment["spec"]["template"])
    result = restore(kube, NAME, session(), "restore without a fence", previous, "1")
    assert result["status"] == fencing.FENCED_OUT
    kube.release()


def test_a_restore_after_claiming_a_fence_recovers(env, monkeypatch):
    from backend.services.rollback_service import claim, restore

    script(monkeypatch, None)
    kube = controller(env.server, env.root, "a")
    kube.acquire(NAME)
    claim(kube, NAME)
    previous = copy.deepcopy(env.server.deployment["spec"]["template"])
    kube.patch(NAME, {"spec": {"template": {**previous, "metadata": {"labels": {"app": "x"}}}}})
    result = restore(kube, NAME, session(), "restore with a fence", previous, "1")
    assert result["status"] == fencing.RECOVERED
    kube.release()


def test_refused_without_a_token_reports_fenced_out():
    assert isinstance(fencing.refused({"metadata": {"annotations": {}}}, None, "holder"), fencing.FencedOut)
