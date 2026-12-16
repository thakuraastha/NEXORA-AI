"""Durable job lifecycle (migration 0013): transition history, legal states, idempotency keys, durable runtime
validation, restart sweeps and fault injection with fakes. No test reaches a model, a cluster or the network."""
import json
import threading
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from backend.core.config import settings
from backend.core.database import Base, get_db
from backend.core.security import content_hash
from backend.main import app
from backend.models.tables import (ArtifactCheck, Deployment, GenerationJob, HealingRun, ImmutableRecordError, Project,
                                   ReleaseRequest, StateTransition, ValidationRun, now)
from backend.services import transitions
from tests.generation_helpers import AUTH, generate, plan

BODY = {"project_name": "lifecycle-app", "prompt": "Create a simple hello API", "template": "fastapi-hello"}


@pytest.fixture(autouse=True)
def template_mode(monkeypatch):
    monkeypatch.setattr(settings(), "generation_mode", "template")


@contextmanager
def session():
    with contextmanager(app.dependency_overrides[get_db])() as db:
        yield db


def memory_factory():
    from sqlalchemy.pool import StaticPool

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return engine, sessionmaker(engine, expire_on_commit=False)


def history(db, entity_type, entity_id):
    return [(row.from_state, row.to_state, row.actor) for row in transitions.history(db, entity_type, entity_id)]


# --------------------------------------------------------------------------- the helper and the state machine


def test_transition_writes_state_and_history_in_one_transaction():
    engine, factory = memory_factory()
    with factory() as db:
        job = GenerationJob(id="j1", status="queued", request_json={}, result_json=None)
        db.add(job)
        transitions.created(db, job, actor="olga", reason="submitted")
        transitions.change(db, job, "running", actor="system:generation-worker", reason="claimed")
        db.rollback()  # nothing committed: neither the state nor its history survives
        assert db.get(GenerationJob, "j1") is None
        assert db.scalar(select(func.count()).select_from(StateTransition)) == 0
        job = GenerationJob(id="j1", status="queued", request_json={}, result_json=None)
        db.add(job)
        transitions.created(db, job, actor="olga")
        transitions.change(db, job, "running", actor="system:generation-worker", reason="claimed")
        db.commit()
        assert history(db, "generation_job", "j1") == [("", "queued", "olga"),
                                                       ("queued", "running", "system:generation-worker")]
    engine.dispose()


@pytest.mark.parametrize("start, target", [("queued", "completed"), ("completed", "running"), ("failed", "queued"),
                                           ("cancelled", "running"), ("running", "awaiting_approval"),
                                           ("awaiting_approval", "completed")])
def test_illegal_generation_transitions_raise(start, target):
    engine, factory = memory_factory()
    with factory() as db:
        job = GenerationJob(id="j", status=start, request_json={}, result_json=None)
        db.add(job)
        db.commit()
        with pytest.raises(transitions.IllegalTransition):
            transitions.change(db, job, target, actor="system:test")
        assert db.get(GenerationJob, "j").status == start
    engine.dispose()


def test_compare_and_set_refuses_a_stale_expectation_and_an_actorless_change():
    engine, factory = memory_factory()
    with factory() as db, factory() as other:
        db.add(GenerationJob(id="j", status="queued", request_json={}, result_json=None))
        db.commit()
        job = db.get(GenerationJob, "j")
        transitions.change(other, other.get(GenerationJob, "j"), "cancelled", actor="dana")
        other.commit()
        with pytest.raises(transitions.TransitionConflict):
            transitions.change(db, job, "running", actor="system:generation-worker", expected="queued")
        db.add(GenerationJob(id="k", status="queued", request_json={}, result_json=None))
        db.commit()
        with pytest.raises(ValueError, match="actor"):
            transitions.change(db, db.get(GenerationJob, "k"), "running", actor="")
        assert db.get(GenerationJob, "k").status == "queued"
    engine.dispose()


def test_state_transitions_are_append_only_in_the_orm_and_the_database():
    engine, factory = memory_factory()
    with factory() as db:
        job = GenerationJob(id="j", status="queued", request_json={}, result_json=None)
        db.add(job)
        transitions.created(db, job, actor="olga")
        db.commit()
        row = db.scalar(select(StateTransition))
        row.actor = "mallory"
        with pytest.raises(ImmutableRecordError):
            db.flush()
        db.rollback()
        with pytest.raises(ImmutableRecordError):
            db.delete(db.scalar(select(StateTransition)))
            db.flush()
        db.rollback()
    for statement in ["UPDATE state_transitions SET actor = 'mallory'", "DELETE FROM state_transitions"]:
        with pytest.raises(Exception, match="append-only"), engine.begin() as connection:
            connection.execute(text(statement))
    engine.dispose()


# --------------------------------------------------------------------------- generation jobs


def test_generated_job_waits_for_approval_with_its_full_history(client):
    result = generate(client, BODY)
    assert result.status_code == 201 and result.json()["job_status"] == "awaiting_approval"
    with session() as db:
        job = db.scalar(select(GenerationJob))
        assert job.project_id == result.json()["project_id"]
        assert [(f, t) for f, t, _ in history(db, "generation_job", job.id)] == [
            ("", "queued"), ("queued", "running"), ("running", "validating"), ("validating", "awaiting_approval")]
    view = client.get(f"/api/generation-jobs/{job.id}", headers=AUTH).json()
    assert view["project_id"] == job.project_id and [t["to"] for t in view["transitions"]][-1] == "awaiting_approval"
    assert view["transitions"][0]["actor"] == "local-admin"
    assert view["transitions"][1]["actor"] == "system:generation-worker"


def submit(client, body, key=None):
    headers = {**AUTH, **({"Idempotency-Key": key} if key else {})}
    return client.post("/api/generation-jobs", json=body, headers=headers)


def test_idempotency_key_returns_the_original_job_and_refuses_a_different_body(client):
    body = plan(client, BODY)
    first = submit(client, body, "plan-key-1")
    again = submit(client, body, "plan-key-1")
    assert first.status_code == again.status_code == 202
    assert again.json() == first.json() and again.headers["Idempotent-Replayed"] == "true"
    other = plan(client, {**BODY, "project_name": "other-app"})
    conflict = submit(client, other, "plan-key-1")
    assert conflict.status_code == 409 and "different generation request" in conflict.json()["detail"]
    with session() as db:
        assert db.scalar(select(func.count()).select_from(GenerationJob)) == 1


def test_duplicate_submission_without_a_key_keeps_the_single_use_plan_refusal(client):
    body = plan(client, BODY)
    assert submit(client, body).status_code == 202
    refused = submit(client, body)
    assert refused.status_code == 409 and "single-use" in refused.json()["detail"]


def test_concurrent_duplicate_submissions_create_one_job(tmp_path, monkeypatch):
    """Two threads send the same keyed request at once against a file database: one job, both get its id."""
    from fastapi.testclient import TestClient

    engine = create_engine(f"sqlite:///{tmp_path / 'race.db'}", connect_args={"check_same_thread": False,
                                                                                "timeout": 15})
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)

    def db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db] = db
    settings().admin_token = "test-secret"
    try:
        with TestClient(app) as client:
            body = plan(client, BODY)
            barrier, answers = threading.Barrier(4), []

            def send():
                barrier.wait()
                answers.append(submit(client, body, "same-key"))

            threads = [threading.Thread(target=send) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
    finally:
        app.dependency_overrides.clear()
    assert [a.status_code for a in answers] == [202] * 4, [a.text for a in answers]
    assert len({a.json()["job_id"] for a in answers}) == 1
    with factory() as s:
        assert s.scalar(select(func.count()).select_from(GenerationJob)) == 1
    engine.dispose()


def test_recoverable_job_can_be_retried_a_bounded_number_of_times(client, monkeypatch):
    from backend.services import job_service

    job_id = submit(client, plan(client, BODY)).json()["job_id"]
    assert client.post(f"/api/generation-jobs/{job_id}/retry", headers=AUTH).status_code == 409  # still queued
    for _ in range(job_service.MAX_REQUEUES):
        with session() as db:
            job = db.get(GenerationJob, job_id)
            transitions.change(db, job, "running", actor="system:generation-worker")
            job_service.interrupt_in_flight(db, "Backend restarted (test)")
            assert db.get(GenerationJob, job_id).status == "recoverable"
        retried = client.post(f"/api/generation-jobs/{job_id}/retry", headers=AUTH)
        assert retried.status_code == 200 and retried.json()["status"] == "queued"
    with session() as db:
        job = db.get(GenerationJob, job_id)
        transitions.change(db, job, "running", actor="system:generation-worker")
        job_service.interrupt_in_flight(db, "Backend restarted (test)")
    refused = client.post(f"/api/generation-jobs/{job_id}/retry", headers=AUTH)
    assert refused.status_code == 409 and "already retried" in refused.json()["detail"]


def test_ui_status_mapping_covers_the_lifecycle_states():
    import importlib.util

    from backend.core.config import ROOT
    from backend.services.transitions import MACHINES

    spec = importlib.util.spec_from_file_location("ui_status", ROOT / "frontend" / "status.py")
    status = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(status)
    states = {state for _, machine in MACHINES.values() for key, targets in machine.items() for state in {key, *targets}}
    unknown = sorted(state for state in states - {""} if status.resolve(state) == "unknown")
    assert unknown == []
    assert status.resolve("recoverable") == "blocked" and status.resolve("releasing") == "running"


# --------------------------------------------------------------------------- the generation worker (fakes)


def worker_harness(monkeypatch, tmp_path, factory, generate_fn, stop_after=1, sessions=None):
    """Run start_worker's loop in this thread until stop_after jobs finished (SystemExit ends it)."""
    from backend.services import job_service

    finished, targets = [], []

    def wrapped(body, db, job_id):
        try:
            return generate_fn(body, db, job_id)
        finally:
            finished.append(job_id)

    def default_sessions():
        if len(finished) >= stop_after:
            raise SystemExit()
        return factory()

    monkeypatch.setattr(job_service, "ROOT", tmp_path)
    (tmp_path / "data").mkdir(exist_ok=True)
    # A fresh lock file per simulated process: a "dead" earlier worker in this test still holds its flock.
    lock = tmp_path / f"worker-{len(list(tmp_path.glob('worker-*.lock')))}.lock"
    lock.touch()
    monkeypatch.setattr(job_service, "worker_lock_path", lambda: lock)
    monkeypatch.setattr(job_service, "SessionLocal", sessions or default_sessions)
    monkeypatch.setattr(job_service, "_started", False)
    monkeypatch.setattr(job_service, "RETRY_SECONDS", 0)
    monkeypatch.setattr(job_service.threading, "Thread",
                        lambda target, **kw: targets.append(target) or SimpleNamespace(start=lambda: None))
    monkeypatch.setattr("backend.api.generator.generation", wrapped)
    job_service.start_worker()
    with pytest.raises(SystemExit):
        targets[0]()
    return finished


def queued_job(db, job_id="job", status="queued"):
    db.add(GenerationJob(id=job_id, status=status, request_json=dict(BODY), result_json=None))
    db.commit()


def test_restart_sweep_marks_in_flight_jobs_recoverable_and_resumes_queued_ones(tmp_path, monkeypatch):
    """Backend restart after submission: a queued job runs after the restart; in-flight ones are not replayed."""
    engine, factory = memory_factory()
    with factory() as db:
        for identifier, status in [("was-running", "running"), ("was-validating", "validating"),
                                   ("was-saving", "saving")]:
            queued_job(db, identifier, status)
        queued_job(db, "submitted")

    def fake_generation(body, db, job_id):
        job = db.get(GenerationJob, job_id)
        transitions.change(db, job, "validating", actor="system:generation-worker")
        transitions.change(db, job, "awaiting_approval", actor="system:generation-worker")
        db.commit()

    assert worker_harness(monkeypatch, tmp_path, factory, fake_generation) == ["submitted"]
    with factory() as db:
        for identifier in ["was-running", "was-validating", "was-saving"]:
            job = db.get(GenerationJob, identifier)
            assert job.status == "recoverable" and "restarted" in job.message
            assert history(db, "generation_job", identifier)[-1][2] == "system:generation-worker"
        assert db.get(GenerationJob, "submitted").status == "awaiting_approval"
        assert db.scalar(select(func.count()).select_from(Project)) == 0
    engine.dispose()


def test_worker_retries_after_a_locked_database(tmp_path, monkeypatch):
    engine, factory = memory_factory()
    with factory() as db:
        queued_job(db)
    calls = {"n": 0}
    finished = []

    def flaky_sessions():
        calls["n"] += 1
        if finished:
            raise SystemExit()
        if calls["n"] == 2:  # the first loop iteration hits a locked database
            raise OperationalError("SELECT 1", {}, Exception("database is locked"))
        return factory()

    def fake_generation(body, db, job_id):
        finished.append(job_id)
        job = db.get(GenerationJob, job_id)
        transitions.change(db, job, "validating", actor="system:generation-worker")
        transitions.change(db, job, "awaiting_approval", actor="system:generation-worker")
        db.commit()

    worker_harness(monkeypatch, tmp_path, factory, fake_generation, sessions=flaky_sessions)
    with factory() as db:
        assert db.get(GenerationJob, "job").status == "awaiting_approval"
    assert calls["n"] >= 3
    engine.dispose()


def test_worker_termination_during_generation_saves_nothing_and_becomes_recoverable(tmp_path, monkeypatch):
    """The process dies mid-inference (SystemExit escapes the worker); the next start sweeps the job."""
    engine, factory = memory_factory()
    with factory() as db:
        queued_job(db)

    def dies(body, db, job_id):
        raise SystemExit()  # the worker thread ends here, the job row is left running

    from backend.services import job_service

    targets = []
    monkeypatch.setattr(job_service, "ROOT", tmp_path)
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(job_service, "worker_lock_path", lambda: tmp_path / "first-process.lock")
    monkeypatch.setattr(job_service, "SessionLocal", factory)
    monkeypatch.setattr(job_service, "_started", False)
    monkeypatch.setattr(job_service.threading, "Thread",
                        lambda target, **kw: targets.append(target) or SimpleNamespace(start=lambda: None))
    monkeypatch.setattr("backend.api.generator.generation", dies)
    job_service.start_worker()
    with pytest.raises(SystemExit):
        targets[0]()
    with factory() as db:
        assert db.get(GenerationJob, "job").status == "running"
    # Restart: the startup sweep runs, then the loop's first session request ends the test.
    calls = []

    def restart_sessions():
        calls.append(1)
        if len(calls) > 1:
            raise SystemExit()
        return factory()

    assert worker_harness(monkeypatch, tmp_path, factory, lambda *a: None, sessions=restart_sessions) == []
    with factory() as db:
        assert db.get(GenerationJob, "job").status == "recoverable"
        assert db.scalar(select(func.count()).select_from(Project)) == 0
    engine.dispose()


def test_database_interruption_on_commit_leaves_no_project_and_a_terminal_state(client, monkeypatch):
    """OperationalError on the commit that saves the project: no project, no artifact, the job is not left running."""
    from backend.api.generator import generation
    from backend.schemas.requests import GenerateRequest
    from backend.services import job_service

    body = plan(client, BODY)
    job_id = submit(client, body).json()["job_id"]
    with session() as db:
        transitions.change(db, db.get(GenerationJob, job_id), "running", actor="system:generation-worker")
        db.commit()
        original = db.commit
        state = {"failed": False}

        def interrupted_commit():
            if not state["failed"]:
                state["failed"] = True
                raise OperationalError("COMMIT", {}, Exception("disk I/O error"))
            return original()

        monkeypatch.setattr(db, "commit", interrupted_commit)
        with pytest.raises(OperationalError):
            generation(GenerateRequest(**body), db, job_id=job_id)
        db.rollback()
        assert db.get(GenerationJob, job_id).status == "running"
        assert db.scalar(select(func.count()).select_from(Project)) == 0
        assert db.scalar(select(func.count()).select_from(ArtifactCheck)) == 0
        # The worker's next iteration sweeps it: a consistent terminal state, nothing to replay by itself.
        job_service.interrupt_in_flight(db, "Worker iteration failed (test)")
        assert db.get(GenerationJob, job_id).status == "recoverable"


def test_watchdog_cancels_a_stalled_validating_job_with_a_system_actor():
    from backend.services.watchdog import check_generation_jobs

    engine, factory = memory_factory()
    with factory() as db:
        db.add(GenerationJob(id="slow", status="validating", request_json={}, result_json=None,
                             created_at=now() - timedelta(hours=2), updated_at=now() - timedelta(hours=1)))
        db.commit()
        cfg = SimpleNamespace(watchdog_job_heartbeat_seconds=60, watchdog_generation_deadline_seconds=600)
        (finding,) = check_generation_jobs(db, cfg)
        assert finding.recover() == "cancelled stalled generation"
        db.commit()
        assert db.get(GenerationJob, "slow").status == "cancelled"
        assert history(db, "generation_job", "slow")[-1] == ("validating", "cancelled", "system:watchdog")
    engine.dispose()


def test_recover_scans_marks_unfinished_scans_interrupted():
    from backend.models.tables import DeadScan
    from backend.services.deadcode.scans import recover_scans

    engine, factory = memory_factory()
    with factory() as db:
        for identifier, status in [("q", "queued"), ("r", "running"), ("c", "completed")]:
            db.add(DeadScan(id=identifier, source_key="k", configuration={}, status=status))
        db.commit()
    recover_scans(factory)
    with factory() as db:
        assert [db.get(DeadScan, i).status for i in ["q", "r", "c"]] == ["interrupted", "interrupted", "completed"]
        assert "Backend restarted" in db.get(DeadScan, "r").error and db.get(DeadScan, "r").completed_at
    engine.dispose()


# --------------------------------------------------------------------------- durable runtime validation


@pytest.fixture
def approved_project(client):
    output = generate(client, BODY).json()
    pid, version = output["project_id"], output["content_hash"]
    assert client.post(f"/api/projects/{pid}/approve", json={"content_hash": version}, headers=AUTH).status_code == 200
    return pid, version


def factory_of_client():
    return lambda: contextmanager(app.dependency_overrides[get_db])()


def queue_only(monkeypatch):
    """The request does not wait: it answers 202 with the run id, as when the worker is busy."""
    monkeypatch.setattr("backend.api.workflow.await_run", lambda db, run: run)


def validate(client, pid, version):
    return client.post(f"/api/projects/{pid}/validate", json={"content_hash": version, "approved": True}, headers=AUTH)


def test_validation_is_queued_durably_and_the_worker_records_the_release_gate_evidence(client, approved_project,
                                                                                       monkeypatch):
    from backend.api.workflow import require_runtime
    from backend.services import validation_runs

    pid, version = approved_project
    queue_only(monkeypatch)
    accepted = validate(client, pid, version)
    assert accepted.status_code == 202 and accepted.json()["run_status"] == "queued"
    run_id = accepted.json()["validation_run_id"]
    assert validate(client, pid, version).json()["validation_run_id"] == run_id, "one active run per artifact"
    seen = []

    def fake_runtime(files):
        seen.append(content_hash(files))
        return {"status": "passed", "executor": "kubernetes", "detail": "test double"}

    assert validation_runs.run_one(factory_of_client(), validate=fake_runtime) == run_id
    assert seen == [version]
    view = client.get(f"/api/validation-runs/{run_id}", headers=AUTH).json()
    assert view["run_status"] == "passed" and view["attempts"] == 1
    assert [t["to"] for t in view["transitions"]] == ["queued", "running", "passed"]
    assert view["transitions"][1]["actor"] == "system:validation-worker"
    with session() as db:
        check = db.scalar(select(ArtifactCheck).where(ArtifactCheck.kind == "runtime"))
        assert check.result["validation_run_id"] == run_id and check.content_hash == version
        require_runtime(db, db.get(Project, pid))  # the release gate reads the passed run's evidence


def test_validate_answers_with_the_result_when_the_run_finishes_in_time(client, approved_project, monkeypatch):
    monkeypatch.setattr("backend.services.artifact_validation.validate_runtime",
                        lambda files: {"status": "failed", "executor": "kubernetes", "detail": "tests failed"})
    pid, version = approved_project
    answer = validate(client, pid, version)
    assert answer.status_code == 200
    assert answer.json()["status"] == "failed" and answer.json()["run_status"] == "failed"


def test_validation_errors_are_recorded_as_unavailable(client, approved_project, monkeypatch):
    def broken(files):
        raise ConnectionError("cluster down")

    monkeypatch.setattr("backend.services.artifact_validation.validate_runtime", broken)
    pid, version = approved_project
    answer = validate(client, pid, version).json()
    assert answer["run_status"] == "unavailable" and "ConnectionError" in answer["detail"]


def test_interrupted_validation_is_requeued_once_then_left_recoverable(client, approved_project, monkeypatch):
    from backend.services import validation_runs

    pid, version = approved_project
    queue_only(monkeypatch)
    run_id = validate(client, pid, version).json()["validation_run_id"]

    def claim():  # the worker claims the run, then the backend dies before the result is written
        with session() as db:
            run = db.get(ValidationRun, run_id)
            transitions.change(db, run, "running", actor="system:validation-worker", attempts=run.attempts + 1)
            db.commit()

    claim()
    assert validation_runs.recover(factory_of_client()) == [run_id]
    with session() as db:
        run = db.get(ValidationRun, run_id)
        assert run.status == "queued" and run.attempts == 1
        assert [t for _, t, _ in history(db, "validation_run", run_id)][-2:] == ["recoverable", "queued"]
    claim()
    validation_runs.recover(factory_of_client())
    with session() as db:
        run = db.get(ValidationRun, run_id)
        assert run.status == "recoverable" and "request a new validation" in run.message
    # The user asks again: a new run is created, the interrupted one stays as evidence.
    again = validate(client, pid, version).json()["validation_run_id"]
    assert again != run_id


def test_validation_of_changed_source_is_not_executed(client, approved_project, monkeypatch):
    from backend.services import validation_runs

    pid, version = approved_project
    queue_only(monkeypatch)
    run_id = validate(client, pid, version).json()["validation_run_id"]
    with session() as db:
        project = db.get(Project, pid)
        project.files = {**project.files, "README.md": "changed"}
        db.commit()
    executed = []
    validation_runs.run_one(factory_of_client(), validate=lambda files: executed.append(files))
    assert executed == []
    with session() as db:
        assert db.get(ValidationRun, run_id).status == "failed"


# --------------------------------------------------------------------------- direct releases


REPO, SHA = "ghcr.io/test/repo", "a" * 40
DIGEST = "sha256:" + "d" * 64


@pytest.fixture
def release_env(client, monkeypatch, approved_project):
    calls = []

    class GitHub:
        def verify_image(self, image):
            return None

    monkeypatch.setattr("backend.api.workflow.require_runtime", lambda db, project: None)
    monkeypatch.setattr("backend.api.workflow.verify_project_release", lambda gh, project, sha: None)
    monkeypatch.setattr("backend.services.github_connections.project_service", lambda db, pid: GitHub())
    monkeypatch.setattr("backend.services.preflight_service.preflight", lambda *a: {"passed": True, "checks": []})
    monkeypatch.setattr("backend.api.deployments.KubernetesService",
                        lambda write=False, environment="production": environment)
    outcome = {"status": "healthy"}

    def fake_deploy(environment, name, image, db, project_id, expected_digest):
        calls.append(image)
        if outcome["status"] == "crash":
            # The backend process dies mid-release: nothing after this point runs, so no outcome is recorded.
            monkeypatch.setattr("backend.services.release_requests.finish", lambda *a: None)
            raise RuntimeError("process killed")
        db.add(Deployment(namespace="nexora-" + environment, environment=environment, deployment_name=name,
                          image_reference=image, image_digest=DIGEST, status=outcome["status"]))
        db.commit()
        if outcome["status"] == "deployment_failed":
            return {"status": "deployment_failed", "recovery": {"status": "recovered"}}
        return {"status": "healthy", "image": image, "environment": environment, "image_digest": DIGEST}

    monkeypatch.setattr("backend.api.deployments.deploy", fake_deploy)
    return approved_project[0], calls, outcome


def release(client, pid, key=None, environment="staging"):
    headers = {**AUTH, **({"Idempotency-Key": key} if key else {})}
    return client.post("/api/deployments/nexora-app/release",
                       json={"image": f"{REPO}:{SHA}", "project_id": pid, "environment": environment}, headers=headers)


def test_release_with_a_key_is_recorded_once_and_replayed(client, release_env):
    pid, calls, _ = release_env
    first = release(client, pid, "release-1")
    assert first.status_code == 200, first.text
    again = release(client, pid, "release-1")
    assert again.status_code == 200 and again.json() == first.json()
    assert again.headers["Idempotent-Replayed"] == "true"
    assert len(calls) == 1, "a replay never deploys again"
    different = release(client, pid, "release-1", environment="production")
    assert different.status_code == 409 and "different release request" in different.json()["detail"]
    with session() as db:
        assert db.scalar(select(func.count()).select_from(Deployment)) == 1
        request = db.scalar(select(ReleaseRequest))
        assert request.status == "completed" and request.response_status == 200
        job = db.scalar(select(GenerationJob))
        assert job.status == "completed"
        assert [t for _, t, _ in history(db, "generation_job", job.id)][-2:] == ["releasing", "completed"]


def test_release_without_a_key_keeps_todays_behaviour(client, release_env):
    pid, calls, _ = release_env
    assert release(client, pid).status_code == 200
    assert release(client, pid).status_code == 200
    assert len(calls) == 2
    with session() as db:
        assert db.scalar(select(func.count()).select_from(ReleaseRequest)) == 2


def test_failed_release_is_replayed_as_the_same_failure_and_the_job_can_release_again(client, release_env):
    pid, calls, outcome = release_env
    outcome["status"] = "deployment_failed"
    first = release(client, pid, "release-f")
    assert first.status_code == 502
    replay = release(client, pid, "release-f")
    assert replay.status_code == 502 and replay.json() == first.json() and len(calls) == 1
    with session() as db:
        assert db.scalar(select(GenerationJob)).status == "awaiting_approval"


def test_concurrent_duplicate_release_loses_on_the_unique_key_and_never_deploys(client, release_env, monkeypatch):
    """The second request passed the replay check before the first claimed the key: the database refuses it."""
    from backend.services import release_requests

    pid, calls, _ = release_env
    with session() as db:
        project = db.get(Project, pid)
        db.add(ReleaseRequest(workspace_id=project.workspace_id, idempotency_key="race", deployment_name="nexora-app",
                              request_hash="0" * 64, environment="staging", project_id=pid, image="x",
                              status="releasing", actor="olga"))
        db.commit()
    real_find, state = release_requests.find, {"first": True}

    def blind_find(db, workspace, key):  # the in-flight request is not visible yet at the replay check
        if state.pop("first", False):
            return None
        return real_find(db, workspace, key)

    monkeypatch.setattr(release_requests, "find", blind_find)
    answer = release(client, pid, "race")
    assert answer.status_code == 409 and calls == []


def test_restart_during_release_is_recoverable_and_never_redeployed(client, release_env, monkeypatch):
    from backend.services import lifecycle_recovery, release_requests

    real_finish = release_requests.finish

    pid, calls, outcome = release_env
    outcome["status"] = "crash"
    release(client, pid, "release-c")  # the response is lost with the process; only the claim was committed
    monkeypatch.setattr(release_requests, "finish", real_finish)  # the restarted backend records outcomes again
    with session() as db:
        assert db.scalar(select(ReleaseRequest)).status == "releasing"
        assert db.scalar(select(GenerationJob)).status == "releasing"
    lifecycle_recovery.sweep(factory_of_client(), startup=True)  # the backend starts again
    with session() as db:
        request = db.scalar(select(ReleaseRequest))
        assert request.status == "recoverable"
        assert history(db, "release_request", request.id)[-1][2] == "system:lifecycle-recovery"
        assert db.scalar(select(GenerationJob)).status == "recoverable"
    outcome["status"] = "healthy"
    replay = release(client, pid, "release-c")
    assert replay.status_code == 409 and "not repeated" in replay.json()["detail"] and len(calls) == 1
    assert release(client, pid, "release-c2").status_code == 200, "a new key releases again, deliberately"
    with session() as db:
        assert db.scalar(select(GenerationJob)).status == "completed"
        assert db.scalar(select(func.count()).select_from(Deployment)) == 1


def test_platform_release_race_is_answered_as_already_recorded(client, monkeypatch):
    from backend.api import platform_releases

    body = {"commit_sha": "c" * 40, "image": "ghcr.io/test/platform@sha256:" + "f" * 64,
            "started_at": "2026-12-01T10:00:00Z", "finished_at": "2026-12-01T10:05:00Z", "result": "success"}
    raw = json.dumps(body)
    headers = {**AUTH, "Content-Type": "application/json", "Content-Length": str(len(raw))}
    assert client.post("/api/platform-releases", content=raw, headers=headers).status_code == 201
    monkeypatch.setattr(platform_releases, "recorded", lambda db, sha, started, real=platform_releases.recorded,
                        state={"n": 0}: None if state.update(n=state["n"] + 1) or state["n"] == 1
                        else real(db, sha, started))
    raced = client.post("/api/platform-releases", content=raw, headers=headers)
    assert raced.status_code == 200 and raced.json()["commit_sha"] == "c" * 40
    with session() as db:
        assert db.scalar(select(func.count()).select_from(Deployment).where(Deployment.environment == "platform")) == 1


# --------------------------------------------------------------------------- self-healing sweeps and revert


def healing_run(db, status, age):
    run = HealingRun(fingerprint="f", namespace="nexora-chaos", deployment="shop", status=status,
                     updated_at=now() - timedelta(seconds=age))
    db.add(run)
    db.commit()
    db.execute(HealingRun.__table__.update().where(HealingRun.id == run.id)
               .values(updated_at=now() - timedelta(seconds=age)))  # onupdate would refresh it otherwise
    db.commit()
    return run.id


def test_stuck_healing_runs_are_swept_and_never_applied():
    from backend.services import lifecycle_recovery

    engine, factory = memory_factory()
    with factory() as db:
        old = lifecycle_recovery.HEALING_STUCK_SECONDS + 60
        ids = {status: healing_run(db, status, old) for status in ["diagnosing", "validating", "approved"]}
        fresh = healing_run(db, "validating", 10)
        waiting = healing_run(db, "awaiting_approval", old)
    result = lifecycle_recovery.sweep(factory)
    assert sorted(result["healing_runs"]) == sorted([(ids["diagnosing"], "recoverable"),
                                                     (ids["validating"], "recoverable"),
                                                     (ids["approved"], "needs_human")])
    with factory() as db:
        assert db.get(HealingRun, fresh).status == "validating"
        assert db.get(HealingRun, waiting).status == "awaiting_approval", "a decision pending is not stuck work"
        assert "will not apply it automatically" in db.get(HealingRun, ids["approved"]).message
        assert history(db, "healing_run", ids["approved"])[-1] == ("approved", "needs_human",
                                                                   "system:lifecycle-recovery")
    engine.dispose()


def test_revert_after_a_failed_redeploy_is_read_back_and_recorded(client, monkeypatch):
    from backend.models.tables import Incident
    from tests.test_self_healing import FakeCluster, evidence, pod, run_to_validation
    from tests.test_self_healing import healing as _healing  # noqa: F401
    from backend.services import healing_service

    monkeypatch.setattr(healing_service, "diagnose", __import__("tests.test_self_healing",
                                                                fromlist=["fake_diagnose"]).fake_diagnose)
    monkeypatch.setattr(healing_service, "schedule", lambda run_id: None)
    monkeypatch.setattr(healing_service, "REVERT_VERIFY_SECONDS", 0)

    class SlowRevert(FakeCluster):
        def deployment(self, namespace, name):
            current = super().deployment(namespace, name)
            if len(self.patches) >= 2:  # the revert was applied but its pods never become ready
                current["status"] = {"observedGeneration": self.spec_generation, "updatedReplicas": 1,
                                     "readyReplicas": 0}
            return current

    cluster = SlowRevert(evidence([pod(last_terminated_reason="OOMKilled")]), healthy_after_patch=False)
    db, run = run_to_validation(client, healing_service, cluster)
    monkeypatch.setattr(healing_service, "Cluster", lambda: cluster)
    result = client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": run.content_hash},
                         headers=AUTH).json()
    assert result["status"] == "redeploy_failed" and "revert was not verified" in result["message"]
    db.refresh(run)
    revert = run.validation_json["revert_verification"]
    assert revert["applied"] and not revert["verified"] and revert["ready_replicas"] == 0
    assert db.get(Incident, run.incident_id).deployment_status == "unverified"
    assert [t for _, t, _ in history(db, "healing_run", run.id)][-2:] == ["approved", "redeploy_failed"]


# --------------------------------------------------------------------------- migration 0013


def test_migration_0013_upgrades_downgrades_and_upgrades_again(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    from backend.core.config import ROOT
    from backend.core.migrations import HEAD

    assert HEAD == "0013_job_lifecycle"
    engine = create_engine("sqlite:///" + str(tmp_path / "scratch.db"))
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))

    def run(action, target):
        with engine.connect() as connection:
            cfg.attributes["connection"] = connection
            action(cfg, target)

    def version():
        with engine.connect() as connection:
            return connection.execute(text("SELECT version_num FROM alembic_version")).scalar()

    run(command.upgrade, "head")
    run(command.downgrade, "-1")
    assert version() == "0012_approval_records"
    tables = set(inspect(engine).get_table_names())
    assert not {"state_transitions", "validation_runs", "release_requests"} & tables
    assert "idempotency_key" not in {c["name"] for c in inspect(engine).get_columns("generation_jobs")}
    # A database written by the previous release: an interrupted job, a saved job, platform releases.
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO generation_jobs (id, status, request_json, result_json, message, "
                                "created_at, updated_at, workspace_id) VALUES ('old', 'interrupted', '{}', NULL, 'x', "
                                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1), ('done', 'completed', '{}', "
                                "'{\"project_id\": 7}', 'x', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1)"))
    run(command.upgrade, "head")
    assert version() == HEAD
    with engine.connect() as connection:
        assert connection.execute(text("SELECT status FROM generation_jobs WHERE id = 'old'")).scalar() == "recoverable"
        assert connection.execute(text("SELECT project_id FROM generation_jobs WHERE id = 'done'")).scalar() == 7
        assert connection.execute(text("SELECT from_state, to_state, actor FROM state_transitions")).one() == (
            "interrupted", "recoverable", "system:migration-0013")
    with pytest.raises(Exception, match="append-only"), engine.begin() as connection:
        connection.execute(text("DELETE FROM state_transitions"))
    with pytest.raises(Exception), engine.begin() as connection:  # one job per key and workspace
        connection.execute(text("UPDATE generation_jobs SET idempotency_key = 'k'"))
    with pytest.raises(RuntimeError, match="restore the pre-migration"):
        run(command.downgrade, "-1")
    engine.dispose()


def test_migration_0013_refuses_duplicate_platform_releases_without_deleting_them(tmp_path):
    from alembic import command
    from alembic.config import Config

    from backend.core.config import ROOT

    engine = create_engine("sqlite:///" + str(tmp_path / "dupes.db"))
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))

    def run(action, target):
        with engine.connect() as connection:
            cfg.attributes["connection"] = connection
            action(cfg, target)

    run(command.upgrade, "head")
    run(command.downgrade, "-1")
    insert = ("INSERT INTO deployments (namespace, deployment_name, image_reference, revision, status, deployed_at, "
              "environment, image_digest, commit_sha, started_at) VALUES ('nexora', 'nexora-platform', 'i', '', "
              "'success', CURRENT_TIMESTAMP, 'platform', '', :sha, '2026-12-01 10:00:00')")
    with engine.begin() as connection:
        connection.execute(text(insert), {"sha": "c" * 40})
        connection.execute(text(insert), {"sha": "c" * 40})
    with pytest.raises(RuntimeError, match="Duplicate platform release"):
        run(command.upgrade, "head")
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM deployments")).scalar() == 2
    engine.dispose()
