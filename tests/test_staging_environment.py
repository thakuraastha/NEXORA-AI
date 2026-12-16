"""Staging and production release environments (spec 3.3/3.4, CD-7, F3-4)."""

from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException
from sqlalchemy import select

from backend.models.tables import Deployment
from backend.services import environments
from backend.services.environments import environment, for_namespace, require_staging_pass, running_digest
from backend.services.rollback_service import deploy
from tests.test_rollback import FakeCluster

ROOT = Path(__file__).resolve().parents[1]
AUTH = {"Authorization": "Bearer test-secret"}
IMAGE = "ghcr.io/test/repo:" + "a" * 40
DIGEST = "sha256:" + "d" * 64


def session():
    from backend.core.database import get_db
    from backend.main import app

    return next(app.dependency_overrides[get_db]())


class EnvCluster(FakeCluster):
    """Fake release target in one environment; its pods report the digest the node resolved."""

    def __init__(self, name, digest=DIGEST):
        super().__init__()
        self.environment = name
        self.namespace = environment(name).namespace
        self.digest = digest
        self.patches = []

    def patch(self, name, body):
        self.patches.append(body)
        super().patch(name, body)

    def pods(self, name):
        image = self.data["spec"]["template"]["spec"]["containers"][0]["image"]
        return [{"name": "pod-1", "phase": "Running", "images": [image],
                 "containers": [{"name": "app", "image": image, "imageID": "ghcr.io/test/repo@" + self.digest}]}]


@pytest.fixture
def ready(monkeypatch):
    def wait(kube, name):
        kube.data["status"]["observedGeneration"] = kube.data["metadata"]["generation"]
        return kube.raw(name)

    monkeypatch.setattr("backend.services.rollback_service.wait_healthy", wait)


def test_environment_values_live_in_one_place():
    staging, production = environment("staging"), environment("production")
    assert staging.namespace == "nexora-staging" and production.namespace == "nexora"
    assert staging.replicas == 1 and production.replicas == 1
    assert staging.resources["limits"] == {"cpu": "250m", "memory": "256Mi"}
    assert production.resources["limits"] == {"cpu": "500m", "memory": "256Mi"}
    assert for_namespace("nexora-staging") == "staging" and for_namespace("nexora") == "production"
    assert for_namespace("nexora-chaos") == ""
    with pytest.raises(ValueError):
        environment("qa")


def test_running_digest_requires_one_resolved_digest():
    kube = EnvCluster("staging")
    assert running_digest(kube, "nexora-app", "old:healthy") == DIGEST
    assert running_digest(kube, "nexora-app", "other:image") == ""
    assert running_digest(FakeCluster(), "nexora-app", "old:healthy") == ""  # no pod view: no digest


def test_promotion_refused_without_staging_pass(client):
    db = session()
    with pytest.raises(HTTPException) as refused:
        require_staging_pass(db, IMAGE)
    assert refused.value.status_code == 409
    # A failed staging rollout, a pass without a digest, or another image never counts.
    db.add_all([
        Deployment(namespace="nexora-staging", environment="staging", deployment_name="nexora-app",
                   image_reference=IMAGE, image_digest=DIGEST, status="failed"),
        Deployment(namespace="nexora-staging", environment="staging", deployment_name="nexora-app",
                   image_reference=IMAGE, image_digest="", status="healthy"),
        Deployment(namespace="nexora", environment="production", deployment_name="nexora-app",
                   image_reference=IMAGE, image_digest=DIGEST, status="healthy"),
    ])
    db.commit()
    with pytest.raises(HTTPException):
        require_staging_pass(db, IMAGE)


def test_staging_pass_then_promotion_records_environment(client, ready):
    db = session()
    staging = EnvCluster("staging")
    staged = deploy(staging, "nexora-app", IMAGE, db, None)
    assert staged["status"] == "healthy" and staged["environment"] == "staging"
    assert staged["image_digest"] == DIGEST
    # Staging-specific values are applied to the release target.
    applied = staging.patches[-1]["spec"]
    assert applied["replicas"] == 1
    assert applied["template"]["spec"]["containers"][0]["resources"] == environment("staging").resources

    production = EnvCluster("production")
    promoted = deploy(production, "nexora-app", IMAGE, db, None, require_staging_pass(db, IMAGE))
    assert promoted["status"] == "healthy" and promoted["environment"] == "production"

    rows = db.scalars(select(Deployment).order_by(Deployment.id)).all()
    assert [(r.environment, r.namespace, r.image_digest, r.status) for r in rows] == [
        ("staging", "nexora-staging", DIGEST, "healthy"),
        ("production", "nexora", DIGEST, "healthy"),
    ]
    history = client.get("/api/deployment-history").json()
    assert [item["environment"] for item in history] == ["production", "staging"]
    assert [item["environment"] for item in client.get("/api/deployment-history?environment=staging").json()] == [
        "staging"
    ]


def test_production_digest_mismatch_is_recovered(client, ready):
    db = session()
    production = EnvCluster("production", digest="sha256:" + "e" * 64)
    result = deploy(production, "nexora-app", IMAGE, db, None, DIGEST)
    assert result["status"] == "deployment_failed" and result["recovery"]["status"] == "recovered"
    assert production.data["spec"]["template"]["spec"]["containers"][0]["image"] == "old:healthy"
    assert {r.environment for r in db.scalars(select(Deployment))} == {"production"}


def release_env(client, monkeypatch):
    """A reviewed, operator-approved project whose runtime, image and preflight gates pass; records cluster calls."""
    from backend.core.security import content_hash
    from backend.models.tables import Project

    project = client.post("/api/projects", json={"project_name": "staged-app"}, headers=AUTH).json()
    db = session()
    from backend.services.project_context import starter_files

    # A minimal app that passes every generation gate, so findings do not block approval.
    files = {path: source for path, source in starter_files("fastapi-hello").items() if path.startswith("app/")}
    db.get(Project, project["id"]).files = files
    db.commit()
    assert client.post(f"/api/projects/{project['id']}/approve", json={"content_hash": content_hash(files)},
                       headers=AUTH).status_code == 200
    calls = []

    class GitHub:
        def verify_image(self, image):
            assert image == IMAGE

    monkeypatch.setattr("backend.api.workflow.require_runtime", lambda db, project: None)
    monkeypatch.setattr("backend.api.workflow.verify_project_release", lambda gh, project, sha: None)
    monkeypatch.setattr("backend.services.github_connections.project_service", lambda db, pid: GitHub())
    monkeypatch.setattr("backend.services.preflight_service.preflight", lambda *a: {"passed": True, "checks": []})
    monkeypatch.setattr("backend.api.deployments.KubernetesService",
                        lambda write=False, environment="production": calls.append(("kube", environment)) or object())

    def fake_deploy(kube, name, image, db, project_id, expected_digest):
        calls.append(("deploy", expected_digest))
        return {"status": "healthy", "image": image, "image_digest": DIGEST}

    monkeypatch.setattr("backend.api.deployments.deploy", fake_deploy)
    return project["id"], calls


def test_release_api_refuses_production_before_staging(client, monkeypatch):
    project_id, calls = release_env(client, monkeypatch)
    body = {"image": IMAGE, "project_id": project_id}  # environment defaults to production
    refused = client.post("/api/deployments/nexora-app/release", json=body, headers=AUTH)
    assert refused.status_code == 409 and "staging" in refused.json()["detail"]
    assert calls == []

    assert client.post("/api/deployments/nexora-app/release", json={**body, "environment": "staging"},
                       headers=AUTH).status_code == 200
    assert calls == [("kube", "staging"), ("deploy", "")]
    assert client.post("/api/deployments/nexora-app/release", json={**body, "environment": "qa"},
                       headers=AUTH).status_code == 422


def test_release_api_promotes_with_staging_pass(client, monkeypatch):
    project_id, calls = release_env(client, monkeypatch)
    # The staging release binds the approval to the digest it resolved (the fake deploy records no row).
    assert client.post("/api/deployments/nexora-app/release",
                       json={"image": IMAGE, "project_id": project_id, "environment": "staging"}, headers=AUTH).status_code == 200
    db = session()
    db.add(Deployment(namespace="nexora-staging", environment="staging", deployment_name="nexora-app",
                      image_reference=IMAGE, image_digest=DIGEST, status="healthy"))
    db.commit()
    result = client.post("/api/deployments/nexora-app/release",
                         json={"image": IMAGE, "project_id": project_id, "environment": "production"}, headers=AUTH)
    assert result.status_code == 200
    assert calls == [("kube", "staging"), ("deploy", ""), ("kube", "production"), ("deploy", DIGEST)]
    assert result.json()["image"] == "ghcr.io/test/repo@" + DIGEST, "production runs the digest approved in staging"


def docs(path):
    return [d for d in yaml.safe_load_all((ROOT / path).read_text()) if d]


def test_staging_manifest_quota_posture_and_rbac_mirror():
    staging = docs("kubernetes/staging.yaml")
    kinds = {d["kind"]: d for d in staging}
    assert all(d["metadata"].get("namespace", d["metadata"]["name"]) == "nexora-staging" for d in staging)
    chaos_ns = next(d for d in docs("kubernetes/chaos/lab.yaml") if d["kind"] == "Namespace")
    assert kinds["Namespace"]["metadata"]["labels"] == chaos_ns["metadata"]["labels"]
    assert kinds["NetworkPolicy"]["spec"] == {"podSelector": {}, "policyTypes": ["Egress"]}

    from kubernetes.utils.quantity import parse_quantity

    hard = kinds["ResourceQuota"]["spec"]["hard"]
    chaos_quota = next(d for d in docs("kubernetes/chaos/lab.yaml") if d["kind"] == "ResourceQuota")["spec"]["hard"]
    # Small enough for the VM (no larger than the chaos lab) yet fits one replica plus one surge pod.
    for key in ("requests.cpu", "requests.memory", "limits.memory"):
        assert parse_quantity(hard[key]) <= parse_quantity(chaos_quota[key])
    pods = environment("staging").replicas + 1
    resources = environment("staging").resources
    for scope in ("requests", "limits"):
        for resource in ("cpu", "memory"):
            assert pods * parse_quantity(resources[scope][resource]) <= parse_quantity(hard[f"{scope}.{resource}"])
    limit = kinds["LimitRange"]["spec"]["limits"][0]
    assert all(parse_quantity(resources["limits"][r]) <= parse_quantity(limit["max"][r]) for r in ("cpu", "memory"))

    def roles(documents, namespace):
        return {d["metadata"]["name"]: d["rules"] for d in documents
                if d["kind"] == "Role" and d["metadata"]["namespace"] == namespace}

    platform = roles(docs("kubernetes/rbac.yaml"), "nexora")
    mirrored = roles(staging, "nexora-staging")
    assert mirrored["nexora-reader"] == platform["nexora-reader"]
    # Same target rules; the operation Lease stays in the platform namespace.
    assert mirrored["nexora-deployer"] == [r for r in platform["nexora-deployer"]
                                           if r["apiGroups"] != ["coordination.k8s.io"]]
    deployer = {"kind": "ServiceAccount", "name": "nexora-deployer", "namespace": "nexora"}
    assert {d["roleRef"]["name"] for d in staging if d["kind"] == "RoleBinding" and deployer in d["subjects"]} == {
        "nexora-reader", "nexora-deployer"}
    assert "kubernetes/staging.yaml" in (ROOT / "deploy/gcp/deploy_on_vm.sh").read_text()


def test_bootstrap_seeds_staging_target_with_environment_values():
    import importlib.util

    spec = importlib.util.spec_from_file_location("bootstrap", ROOT / "scripts/bootstrap_release_target.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    deployment, service = module.manifests("ghcr.io/test/repo@" + DIGEST, "staging")
    assert deployment["metadata"]["namespace"] == service["metadata"]["namespace"] == "nexora-staging"
    assert deployment["spec"]["replicas"] == environments.environment("staging").replicas
    assert deployment["spec"]["template"]["spec"]["containers"][0]["resources"] == environment("staging").resources
    assert module.manifests("ghcr.io/test/repo@" + DIGEST)[0]["metadata"]["namespace"] == "nexora"


def test_existing_release_history_migrates_to_production(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect, text

    from backend.core.migrations import HEAD, upgrade

    engine = create_engine("sqlite:///" + str(tmp_path / "nexora.db"))
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    with engine.connect() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "0006_vulnerability_scans")
    with engine.begin() as connection:
        columns = {c["name"] for c in inspect(connection).get_columns("deployments")}
        if "environment" in columns:  # the baseline may create the current schema; rebuild the old one
            connection.execute(text("DROP INDEX IF EXISTS uq_deployments_platform_release"))  # 0013's index
            connection.execute(text("ALTER TABLE deployments DROP COLUMN environment"))
            connection.execute(text("ALTER TABLE deployments DROP COLUMN image_digest"))
        connection.execute(text("INSERT INTO deployments (namespace, deployment_name, image_reference, revision, status, "
                                "deployed_at) VALUES ('nexora', 'nexora-app', 'old:healthy', '3', 'healthy', "
                                "CURRENT_TIMESTAMP)"))
    upgrade(engine)
    assert HEAD == "0013_job_lifecycle"
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
        assert connection.execute(text("SELECT environment, image_digest FROM deployments")).one() == ("production", "")
