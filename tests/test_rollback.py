import copy
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from backend.models.tables import RollbackEvent
from backend.services.kubernetes_service import healthy, KubernetesService
from backend.services.rollback_service import deploy

BASE = {
    "metadata": {
        "name": "nexora-app",
        "namespace": "nexora",
        "generation": 1,
        "annotations": {"deployment.kubernetes.io/revision": "1"},
    },
    "spec": {
        "replicas": 1,
        "template": {
            "metadata": {"labels": {"app": "nexora-app"}},
            "spec": {"containers": [{"name": "app", "image": "old:healthy"}]},
        },
    },
    "status": {
        "observedGeneration": 1,
        "replicas": 1,
        "updatedReplicas": 1,
        "readyReplicas": 1,
        "availableReplicas": 1,
    },
}


class FakeCluster:
    def smoke(self, name):
        return {"status": "ok"}

    namespace = "nexora"

    def __init__(self):
        self.data = copy.deepcopy(BASE)
        self.locked = False
        self.fail_recovery = False

    def raw(self, name):
        return copy.deepcopy(self.data)

    def patch(self, name, body):
        if "metadata" in body:
            self.data["metadata"]["annotations"].update(body["metadata"]["annotations"])
        self.data["spec"]["template"] = copy.deepcopy(body["spec"]["template"])
        self.data["metadata"]["generation"] += 1
        self.data["metadata"]["annotations"]["deployment.kubernetes.io/revision"] = str(
            self.data["metadata"]["generation"]
        )

    def acquire(self, name):
        assert not self.locked
        self.locked = True

    def release(self):
        self.locked = False


def test_health_and_status():
    assert healthy(BASE)
    unready = copy.deepcopy(BASE)
    unready["status"]["readyReplicas"] = 0
    assert not healthy(unready)
    unready = copy.deepcopy(BASE)
    unready["status"]["observedGeneration"] = 0
    assert not healthy(unready)
    assert KubernetesService.summarize(BASE)["status"] == "healthy"


def test_rollback_after_failure(client, monkeypatch):
    from backend.core.database import get_db
    from backend.main import app

    factory = app.dependency_overrides[get_db]
    db = next(factory())
    kube = FakeCluster()

    def wait(k, name):
        if k.data["spec"]["template"]["spec"]["containers"][0]["image"] != "old:healthy":
            raise TimeoutError("bad release")
        k.data["status"]["observedGeneration"] = k.data["metadata"]["generation"]
        return k.raw(name)

    monkeypatch.setattr("backend.services.rollback_service.wait_healthy", wait)
    result = deploy(kube, "nexora-app", "new:broken", db)
    assert result["status"] == "deployment_failed"
    assert result["recovery"]["status"] == "recovered"
    assert kube.data["spec"]["template"]["spec"]["containers"][0]["image"] == "old:healthy"
    assert not kube.locked
    assert db.scalar(select(RollbackEvent)).status == "recovered"


def test_rollback_failure_is_not_recovery(client, monkeypatch):
    from backend.core.database import get_db
    from backend.main import app

    db = next(app.dependency_overrides[get_db]())
    kube = FakeCluster()

    def fail(*args):
        raise TimeoutError("unhealthy")

    monkeypatch.setattr("backend.services.rollback_service.wait_healthy", fail)
    result = deploy(kube, "nexora-app", "new:broken", db)
    assert result["recovery"]["status"] == "rollback_failed"
    assert not kube.locked


def test_unhealthy_baseline_blocked(client):
    from backend.core.database import get_db
    from backend.main import app

    db = next(app.dependency_overrides[get_db]())
    kube = FakeCluster()
    kube.data["status"]["readyReplicas"] = 0
    with pytest.raises(HTTPException) as exc:
        deploy(kube, "nexora-app", "new:broken", db)
    assert exc.value.status_code == 409
    assert not kube.locked


def test_sensitive_api_requires_auth(client):
    response = client.post("/api/deployments/nexora-app/rollback", json={"reason": "test rollback"})
    assert response.status_code == 401


def test_old_ready_replica_cannot_mask_unready_new_release():
    rolling = copy.deepcopy(BASE)
    rolling["status"].update(replicas=2, updatedReplicas=1, readyReplicas=1, availableReplicas=1)
    assert not healthy(rolling)
    terminating = copy.deepcopy(BASE)
    terminating["status"]["terminatingReplicas"] = 1
    assert not healthy(terminating)
