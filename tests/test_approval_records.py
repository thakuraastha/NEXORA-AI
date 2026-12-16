"""Artifact-bound approvals: append-only records, operator-only approval endpoints, hash and digest binding,
single use, the healing compare-and-set and the system-only incident outcome."""
import json
import threading
from contextlib import contextmanager

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import create_engine, delete, select, text, update
from sqlalchemy.orm import sessionmaker

from backend.core.config import settings
from backend.core.database import Base, get_db
from backend.core.security import content_hash, operator_required
from backend.main import app
from backend.models.tables import ApprovalRecord, Deployment, HealingRun, ImmutableRecordError, Project
from backend.services import approvals
from backend.services.project_context import starter_files
from tests.test_self_healing import AUTH, FakeCluster, evidence, healing, pod, run_to_validation  # noqa: F401

OPERATOR = {"Authorization": "Bearer ops-token"}
DEVELOPER = {"Authorization": "Bearer dev-token"}
REPO = "ghcr.io/test/repo"
SHA_A, SHA_B = "a" * 40, "b" * 40
DIGEST, OTHER_DIGEST = "sha256:" + "d" * 64, "sha256:" + "e" * 64
# A minimal app that passes every generation gate (findings must not block approval here).
FILES = {path: source for path, source in starter_files("fastapi-hello").items() if path.startswith("app/")}


@pytest.fixture
def users(monkeypatch):
    monkeypatch.setattr(settings(), "access_users_json", json.dumps({
        "dana": {"token": "dev-token", "role": "developer"},
        "olga": {"token": "ops-token", "role": "operator"},
    }))


@contextmanager
def session():
    with contextmanager(app.dependency_overrides[get_db])() as db:
        yield db


def project_with_files(client, name="bound-app", files=FILES):
    pid = client.post("/api/projects", json={"project_name": name}, headers=AUTH).json()["id"]
    with session() as db:
        db.get(Project, pid).files = dict(files)
        db.commit()
    return pid


# --------------------------------------------------------------------------- immutability


def test_approval_records_are_append_only_in_the_orm_and_the_database(client):
    with session() as db:
        row = approvals.record(db, subject_type=approvals.SOURCE, subject_id=1, content_hash="c" * 64,
                               approver="olga", role="operator")
        db.commit()
        row.approver = "mallory"
        with pytest.raises(ImmutableRecordError):
            db.flush()
        db.rollback()
        db.delete(db.get(ApprovalRecord, row.id))
        with pytest.raises(ImmutableRecordError):
            db.flush()
        db.rollback()
        # Bulk statements bypass the ORM unit of work; the SQLite triggers refuse them.
        with pytest.raises(Exception, match="append-only"):
            db.execute(update(ApprovalRecord).values(approver="mallory"))
        db.rollback()
        with pytest.raises(Exception, match="append-only"):
            db.execute(delete(ApprovalRecord))
        db.rollback()
        with pytest.raises(Exception, match="append-only"):
            db.execute(text("UPDATE approval_records SET content_hash = 'x'"))
        db.rollback()
        assert db.get(ApprovalRecord, row.id).approver == "olga"


# --------------------------------------------------------------------------- role matrix


OPERATOR_ENDPOINTS = [
    ("POST", "/api/projects/{project_id}/approve"),
    ("POST", "/api/deployments/{name}/release"),
    ("POST", "/api/deployments/{name}/rollback"),
    ("POST", "/api/deliveries/{delivery_id}/approve"),
    ("POST", "/api/healing/runs/{run_id}/approve"),
    ("POST", "/api/healing/runs/{run_id}/reject"),
    ("PATCH", "/api/incidents/{incident_id}"),
]


@pytest.mark.parametrize("method,path", OPERATOR_ENDPOINTS)
def test_operator_role_is_an_explicit_dependency_not_a_path_rule(method, path):
    from backend.api import deployments, healing as healing_api, incidents, projects

    routes = [r for module in (projects, deployments, healing_api, incidents) for r in module.router.routes]
    route = next(r for r in routes if isinstance(r, APIRoute) and r.path == path and method in r.methods)
    assert any(dep.call is operator_required for dep in route.dependant.dependencies)


def test_developer_is_refused_and_operator_allowed_on_every_approval_endpoint(client, users, monkeypatch):
    from backend.api import deployments

    pid = project_with_files(client)
    version = content_hash(FILES)
    monkeypatch.setattr(deployments, "rollback", lambda *a: {"status": "recovered"})
    monkeypatch.setattr(deployments, "KubernetesService", lambda **kw: object())
    cases = [
        ("post", f"/api/projects/{pid}/approve", {"content_hash": version}),
        ("post", "/api/deployments/nexora-app/release", {"image": f"{REPO}:{SHA_A}", "project_id": pid}),
        ("post", "/api/deployments/nexora-app/rollback", {"reason": "operator rollback"}),
        ("post", "/api/deliveries/7/approve", {"commit_sha": SHA_A, "approved": True}),
        ("post", "/api/healing/runs/999/approve", {"content_hash": "x"}),
        ("patch", "/api/incidents/999", {"resolution": "noted"}),
    ]
    for method, path, body in cases:
        refused = getattr(client, method)(path, json=body, headers=DEVELOPER)
        assert refused.status_code == 403, (path, refused.text)
    with session() as db:
        assert db.scalar(select(ApprovalRecord)) is None, "a refused developer leaves no approval"
    approved = client.post(f"/api/projects/{pid}/approve", json={"content_hash": version}, headers=OPERATOR)
    assert approved.status_code == 200
    assert approved.json()["approval"]["approver"] == "olga" and approved.json()["approval"]["approver_role"] == "operator"
    assert client.post("/api/deployments/nexora-app/rollback", json={"reason": "operator rollback"},
                       headers=OPERATOR).status_code == 200
    # Past the role gate the operator meets the next check (missing runtime evidence, run or incident), not 403.
    for method, path, body in cases[1:2] + cases[4:]:
        assert getattr(client, method)(path, json=body, headers=OPERATOR).status_code in {404, 409}, path


def test_shared_admin_token_still_approves_and_is_recorded_as_its_resolved_identity(client):
    pid = project_with_files(client, "admin-app")
    response = client.post(f"/api/projects/{pid}/approve", json={"content_hash": content_hash(FILES)}, headers=AUTH)
    assert response.status_code == 200
    with session() as db:
        row = db.scalar(select(ApprovalRecord))
        assert (row.subject_type, row.subject_id, row.content_hash) == ("project_source", str(pid), content_hash(FILES))
        assert row.approver_role == "operator" and row.approver  # the owner identity ADMIN_TOKEN resolves to


# --------------------------------------------------------------------------- release binding


@pytest.fixture
def release_env(client, monkeypatch):
    """Runtime, GitHub and preflight gates pass; deploy is recorded and resolves DIGEST unless told otherwise."""
    calls, resolved = [], {"digest": DIGEST}

    class GitHub:
        def verify_image(self, image):
            assert image.startswith(REPO + ":")

    monkeypatch.setattr("backend.api.workflow.require_runtime", lambda db, project: None)
    monkeypatch.setattr("backend.api.workflow.verify_project_release", lambda gh, project, sha: None)
    monkeypatch.setattr("backend.services.github_connections.project_service", lambda db, pid: GitHub())
    monkeypatch.setattr("backend.services.preflight_service.preflight", lambda *a: {"passed": True, "checks": []})
    monkeypatch.setattr("backend.api.deployments.KubernetesService",
                        lambda write=False, environment="production": environment)

    def fake_deploy(environment, name, image, db, project_id, expected_digest):
        calls.append((environment, image, expected_digest))
        if expected_digest and resolved["digest"] != expected_digest:
            return {"status": "deployment_failed", "recovery": {"status": "recovered"}}
        db.add(Deployment(namespace="nexora-" + environment, environment=environment, deployment_name=name,
                          image_reference=image, image_digest=resolved["digest"], status="healthy"))
        db.commit()
        return {"status": "healthy", "image": image, "environment": environment, "image_digest": resolved["digest"]}

    monkeypatch.setattr("backend.api.deployments.deploy", fake_deploy)
    pid = project_with_files(client)
    assert client.post(f"/api/projects/{pid}/approve", json={"content_hash": content_hash(FILES)},
                       headers=AUTH).status_code == 200
    return pid, calls, resolved


def release(client, pid, sha=SHA_A, environment="staging"):
    return client.post("/api/deployments/nexora-app/release",
                       json={"image": f"{REPO}:{sha}", "project_id": pid, "environment": environment}, headers=AUTH)


def test_release_binds_the_approval_to_the_resolved_digest_and_pins_later_deploys(client, release_env):
    pid, calls, _ = release_env
    first = release(client, pid)
    assert first.status_code == 200, first.text
    assert first.json()["approval"]["image_digest"] == DIGEST and first.json()["approval"]["source_revision"] == SHA_A
    assert calls[-1] == ("staging", f"{REPO}:{SHA_A}", ""), "the first release learns the digest"
    assert release(client, pid).status_code == 200
    assert calls[-1] == ("staging", f"{REPO}@{DIGEST}", DIGEST), "a redeploy is pinned to the approved digest"
    promoted = release(client, pid, environment="production")
    assert promoted.status_code == 200, promoted.text
    assert calls[-1] == ("production", f"{REPO}@{DIGEST}", DIGEST), "production uses the digest approved in staging"
    with session() as db:
        source = db.scalar(select(ApprovalRecord).where(ApprovalRecord.subject_type == "project_source"))
        bound = db.scalars(select(ApprovalRecord).where(ApprovalRecord.parent_id == source.id)).all()
        assert [(r.subject_id, r.source_revision, r.image_digest) for r in bound] == [
            ("staging/nexora-app", SHA_A, DIGEST), ("staging/nexora-app", SHA_A, DIGEST),
            ("production/nexora-app", SHA_A, DIGEST)]
    journey_review = client.get(f"/api/projects/{pid}/review", headers=AUTH).json()["project"]
    assert journey_review["approval"]["image_digest"] == DIGEST and journey_review["approval"]["approver_role"] == "operator"


def test_production_requires_a_digest_bound_in_staging(client, release_env):
    pid, calls, _ = release_env
    with session() as db:  # a staging pass of the tag recorded outside this approval (e.g. before migration 0012)
        db.add(Deployment(namespace="nexora-staging", environment="staging", deployment_name="nexora-app",
                          image_reference=f"{REPO}:{SHA_A}", image_digest=DIGEST, status="healthy"))
        db.commit()
    refused = release(client, pid, environment="production")
    assert refused.status_code == 409 and "staging" in refused.json()["detail"] and calls == []


def test_changed_artifact_is_refused_naming_both_hashes(client, release_env):
    pid, calls, _ = release_env
    approved = content_hash(FILES)
    changed = {"app/main.py": FILES["app/main.py"] + "# edited after approval\n"}
    with session() as db:
        db.get(Project, pid).files = changed
        db.commit()
    for response in [release(client, pid),
                     client.post(f"/api/projects/{pid}/publish", json={"content_hash": content_hash(changed)}, headers=AUTH)]:
        assert response.status_code == 409
        assert approved in response.json()["detail"] and content_hash(changed) in response.json()["detail"]
    assert calls == []


def test_an_approval_cannot_authorise_a_different_build(client, release_env):
    pid, calls, resolved = release_env
    assert release(client, pid).status_code == 200
    other_commit = release(client, pid, sha=SHA_B)
    assert other_commit.status_code == 409 and SHA_A in other_commit.json()["detail"] and len(calls) == 1
    # The same tag rebuilt into another image: the pinned redeploy verifies the bound digest and is refused.
    resolved["digest"] = OTHER_DIGEST
    assert release(client, pid).status_code == 502
    assert calls[-1] == ("staging", f"{REPO}@{DIGEST}", DIGEST)
    # A new operator approval of the same source starts a new binding.
    assert client.post(f"/api/projects/{pid}/approve", json={"content_hash": content_hash(FILES)},
                       headers=AUTH).status_code == 200
    assert release(client, pid, sha=SHA_B).status_code == 200


def test_production_refuses_a_staging_digest_that_differs_from_the_approved_one(client, release_env):
    pid, calls, _ = release_env
    assert release(client, pid).status_code == 200
    with session() as db:  # a later staging pass of the same tag that resolved another digest
        db.add(Deployment(namespace="nexora-staging", environment="staging", deployment_name="nexora-app",
                          image_reference=f"{REPO}:{SHA_A}", image_digest=OTHER_DIGEST, status="healthy"))
        db.commit()
    refused = release(client, pid, environment="production")
    assert refused.status_code == 409
    assert DIGEST in refused.json()["detail"] and OTHER_DIGEST in refused.json()["detail"]
    assert [c[0] for c in calls] == ["staging"]


# --------------------------------------------------------------------------- delivery replay


def test_delivery_approval_is_single_use_and_pinned_to_the_staging_digest(client, monkeypatch):
    from backend.api import deployments, pipelines
    from tests.test_delivery import STAGED_DIGEST, FakeGitHub, stage

    gh = FakeGitHub()
    stage(f"ghcr.io/{gh.repo}:{SHA_A}")
    monkeypatch.setattr("backend.services.preflight_service.preflight", lambda *a: {"passed": True, "checks": []})
    monkeypatch.setattr(deployments, "GitHubService", lambda: gh)
    monkeypatch.setattr(pipelines, "GitHubService", lambda: gh)
    monkeypatch.setattr(deployments, "KubernetesService", lambda **kwargs: object())
    images = []
    monkeypatch.setattr(deployments, "deploy", lambda *a: images.append(a[2]) or {"status": "healthy", "image": a[2]})
    body = {"commit_sha": SHA_A, "approved": True}
    result = client.post("/api/deliveries/7/approve", json=body, headers=AUTH)
    assert result.status_code == 200, result.text
    assert images == [f"ghcr.io/{gh.repo}@{STAGED_DIGEST}"]
    assert result.json()["approval"]["image_digest"] == STAGED_DIGEST
    assert result.json()["approval"]["source_revision"] == SHA_A
    gh.state = "pending"
    assert client.post("/api/deliveries/7/approve", json=body, headers=AUTH).status_code == 409
    assert len(images) == 1
    with session() as db:
        with pytest.raises(approvals.AlreadyApproved):  # the database refuses a second approval of delivery 7
            approvals.record(db, subject_type=approvals.DELIVERY, subject_id=7, approver="x", role="operator",
                             use_key="delivery:7")
    assert client.get("/api/deliveries", headers=AUTH).json()[0]["approval"]["approver_role"] == "operator"


# --------------------------------------------------------------------------- healing approval


def test_concurrent_healing_approvals_exactly_one_wins(client, healing):  # noqa: F811
    cluster = FakeCluster(evidence([pod(last_terminated_reason="OOMKilled")]))
    db, run = run_to_validation(client, healing, cluster)
    assert run.status == "awaiting_approval" and run.validation_json["target"]["generation"] == 1
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    # Two requests both read the run while it awaits approval, then decide.
    first, second = factory(), factory()
    one, two = first.get(HealingRun, run.id), second.get(HealingRun, run.id)
    assert one.status == two.status == "awaiting_approval"
    winner = healing.approve(first, one, run.content_hash, "olga", cluster=cluster)
    with pytest.raises(ValueError, match="another request|already approved"):
        healing.approve(second, two, run.content_hash, "oscar", cluster=cluster)
    assert winner.status == "healed" and len(cluster.patches) == 1
    db.expire_all()
    stored = db.get(HealingRun, run.id)
    assert stored.approved_by == "olga"
    rows = db.scalars(select(ApprovalRecord).where(ApprovalRecord.subject_type == "healing_run")).all()
    assert [(r.subject_id, r.approver, r.content_hash) for r in rows] == [(str(run.id), "olga", run.content_hash)]
    first.close()
    second.close()


def test_concurrent_healing_approvals_on_threads(tmp_path, monkeypatch):
    """Two threads with their own sessions on one file database: exactly one approval is applied."""
    from backend.services import healing_service

    engine = create_engine(f"sqlite:///{tmp_path / 'race.db'}", connect_args={"check_same_thread": False, "timeout": 15})
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    plan = {"kind": "increase_memory", "summary": "more memory", "template": {"spec": {"containers": []}}}
    with factory() as db:
        run = HealingRun(fingerprint="f" * 64, namespace="nexora-chaos", deployment="shop", status="awaiting_approval",
                         plan_json=plan, content_hash=healing_service.plan_hash(plan),
                         validation_json={"passed": True, "target": {"generation": 1}})
        db.add(run)
        db.commit()
        run_id, plan_hash = run.id, run.content_hash
    cluster = FakeCluster(evidence([pod()]))
    barrier, outcomes = threading.Barrier(2), []

    def attempt(actor):
        with factory() as db:
            item = db.get(HealingRun, run_id)
            barrier.wait()
            try:
                healing_service.approve(db, item, plan_hash, actor, cluster=cluster)
                outcomes.append(("won", actor))
            except ValueError:
                outcomes.append(("lost", actor))

    threads = [threading.Thread(target=attempt, args=(name,)) for name in ("olga", "oscar")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(kind for kind, _ in outcomes) == ["lost", "won"]
    assert len(cluster.patches) == 1
    with factory() as db:
        winner = next(actor for kind, actor in outcomes if kind == "won")
        assert db.get(HealingRun, run_id).approved_by == winner
        assert len(db.scalars(select(ApprovalRecord)).all()) == 1
    engine.dispose()


def test_healing_plan_is_refused_as_stale_when_the_deployment_changed(client, healing):  # noqa: F811
    from backend.models.tables import Incident

    cluster = FakeCluster(evidence([pod(last_terminated_reason="OOMKilled")]))
    db, run = run_to_validation(client, healing, cluster)
    healing.Cluster = lambda: cluster
    cluster.spec_generation += 1  # someone edited the Deployment after its evidence was collected
    response = client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": run.content_hash}, headers=AUTH)
    assert response.status_code == 409 and "Stale" in response.json()["detail"]
    assert cluster.patches == []
    db.refresh(run)
    assert run.status == "stale" and "not applied" in run.message
    assert db.get(Incident, run.incident_id).deployment_status == "not_deployed"
    # The stale run no longer blocks detection: a new run for the same Deployment can open.
    assert healing.detect(db, [{"labels": {"namespace": "nexora-chaos", "deployment": "shop", "alertname": "manual"}}],
                          trigger="manual")


def test_generation_change_between_approval_and_apply_is_not_overwritten(client, healing):  # noqa: F811
    class Racing(FakeCluster):
        def replace_template(self, namespace, name, template, expected_generation=None):
            self.spec_generation += 1  # another actor's edit lands just before NEXORA's patch
            return super().replace_template(namespace, name, template, expected_generation)

    cluster = Racing(evidence([pod(last_terminated_reason="OOMKilled")]))
    db, run = run_to_validation(client, healing, cluster)
    healing.Cluster = lambda: cluster
    response = client.post(f"/api/healing/runs/{run.id}/approve", json={"content_hash": run.content_hash}, headers=AUTH)
    assert response.status_code == 409 and "not applied" in response.json()["detail"]
    assert cluster.patches == []
    db.refresh(run)
    assert run.status == "redeploy_failed" and run.approved_by  # the approval stays recorded


def test_reject_never_overwrites_approved_by(client, healing):  # noqa: F811
    cluster = FakeCluster(evidence([pod(last_terminated_reason="OOMKilled")]))
    db, run = run_to_validation(client, healing, cluster)
    response = client.post(f"/api/healing/runs/{run.id}/reject", json={"reason": "not now"}, headers=AUTH)
    assert response.status_code == 200 and response.json()["status"] == "rejected"
    db.refresh(run)
    assert run.approved_by == "" and "Rejected by operator" in run.message


# --------------------------------------------------------------------------- incident trust


def test_incident_outcomes_cannot_be_declared_through_the_api(client, users, monkeypatch):
    from backend.api import diagnostics
    from tests.test_incident_memory import CRASH, fake_diagnosis

    monkeypatch.setattr(diagnostics, "diagnose", fake_diagnosis([]))
    incident_id = client.post("/api/diagnose", json={"log": CRASH}, headers=AUTH).json()["incident_id"]
    url = f"/api/incidents/{incident_id}"
    assert client.patch(url, json={"resolution": "noted"}, headers=DEVELOPER).status_code == 403
    forged = client.patch(url, json={"validation_status": "passed", "deployment_status": "deployed"}, headers=OPERATOR)
    assert forged.status_code == 422
    noted = client.patch(url, json={"resolution": "noted by the operator"}, headers=OPERATOR)
    assert noted.status_code == 200 and noted.json()["trusted"] is False
    detail = client.get(url, headers=AUTH).json()
    assert (detail["validation_status"], detail["deployment_status"]) == ("not_run", "not_deployed")


# --------------------------------------------------------------------------- migration


def test_migration_0012_upgrades_downgrades_and_keeps_recorded_approvals(tmp_path):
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
    assert version() == HEAD and "approval_records" in inspect(engine).get_table_names()
    run(command.downgrade, "0011_platform_release_history")
    assert version() == "0011_platform_release_history"
    assert "approval_records" not in inspect(engine).get_table_names()
    run(command.upgrade, "head")
    assert version() == HEAD
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO approval_records (subject_type, subject_id, approver, approver_role) "
                                "VALUES ('project_source', '1', 'olga', 'operator')"))
    with pytest.raises(Exception, match="append-only"), engine.begin() as connection:
        connection.execute(text("UPDATE approval_records SET approver = 'mallory'"))
    run(command.downgrade, "0012_approval_records")  # 0013 holds no lifecycle rows here
    with pytest.raises(RuntimeError, match="restore the pre-migration"):
        run(command.downgrade, "-1")
    assert version() == "0012_approval_records"
    engine.dispose()
