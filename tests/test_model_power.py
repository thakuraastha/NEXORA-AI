"""On-demand inference must preserve approval and operator access boundaries."""

from types import SimpleNamespace
from contextlib import contextmanager
from backend.main import app
from backend.core.database import get_db
from backend.models.tables import GenerationJob
from backend.core.config import settings

AUTH = {"Authorization": "Bearer test-secret"}


def test_operator_can_start_and_pause_only_the_fixed_model_workload(client, monkeypatch):
    from backend.api import deployments
    from backend.services import model_service

    monkeypatch.setattr(model_service, "in_cluster_ollama", lambda: True)

    calls = []
    apps = SimpleNamespace(patch_namespaced_deployment_scale=lambda *args, **kw: calls.append((args, kw)))
    monkeypatch.setattr(deployments, "KubernetesService", lambda **kw: SimpleNamespace(apps=apps, namespace="nexora"))
    for enabled in [True, False]:
        response = client.post("/api/deployments/ollama/power", json={"enabled": enabled}, headers=AUTH)
        assert response.status_code == 200
    assert [call[0] for call in calls] == [
        ("ollama", "nexora", {"spec": {"replicas": 1}}),
        ("ollama", "nexora", {"spec": {"replicas": 0}}),
    ]
    assert client.post("/api/deployments/ollama/power", json={"enabled": "true"}, headers=AUTH).status_code == 422
    assert client.post("/api/deployments/ollama/power", json={"enabled": True}).status_code == 401


def test_pause_does_not_interrupt_active_generation(client, monkeypatch):
    from backend.api import deployments

    with contextmanager(app.dependency_overrides[get_db])() as db:
        db.add(GenerationJob(id="a" * 32, request_json={}, status="running"))
        db.commit()
    monkeypatch.setattr(
        deployments, "KubernetesService", lambda **kw: (_ for _ in ()).throw(AssertionError("No scaling while busy"))
    )
    assert client.post("/api/deployments/ollama/power", json={"enabled": False}, headers=AUTH).status_code == 409


def test_model_controls_require_operator_role(client, monkeypatch):
    monkeypatch.setattr(settings(), "access_users_json", '{"developer":{"token":"dev-token","role":"developer"}}')
    response = client.post(
        "/api/deployments/ollama/power", json={"enabled": True}, headers={"Authorization": "Bearer dev-token"}
    )
    assert response.status_code == 403


def test_paused_models_are_an_intentional_state_without_http_probe(monkeypatch):
    from backend.services import model_service

    monkeypatch.setattr(model_service, "model_workload", lambda: "paused")
    monkeypatch.setattr(
        model_service.httpx,
        "get",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("No network probe while paused")),
    )
    result = model_service.installed_models()
    assert result["paused"] and not result["connected"]
    assert "keep your Mac light" in result["message"]


def test_paused_display_does_not_weaken_release_readiness():
    from backend.services.kubernetes_service import KubernetesService, healthy

    data = {
        "metadata": {"name": "ollama", "namespace": "nexora", "generation": 1},
        "spec": {"replicas": 0, "template": {"spec": {"containers": [{"image": "local/model"}]}}},
        "status": {"observedGeneration": 1, "replicas": 0, "readyReplicas": 0},
    }
    assert KubernetesService.summarize(data)["status"] == "paused"
    assert not healthy(data)


def test_scaled_up_but_unready_models_report_starting_not_unavailable(monkeypatch):
    from backend.services import model_service

    monkeypatch.setattr(model_service, "model_workload", lambda: "starting")
    monkeypatch.setattr(
        model_service.httpx, "get", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("No probe while starting"))
    )
    result = model_service.installed_models()
    assert result["starting"] and not result["connected"]
    assert "starting" in result["message"] and "unavailable" not in result["message"]


def test_workload_state_follows_replicas_and_readiness(monkeypatch):
    from backend.services import kubernetes_service, model_service

    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    monkeypatch.setattr(settings(), "ollama_url", "http://ollama:11434")
    states = []
    for spec, status in [({"replicas": 0}, {}), ({"replicas": 1}, {}), ({"replicas": 1}, {"readyReplicas": 1})]:
        fake = SimpleNamespace(raw=lambda name, spec=spec, status=status: {"spec": spec, "status": status})
        monkeypatch.setattr(kubernetes_service, "KubernetesService", lambda fake=fake: fake)
        states.append(model_service.model_workload())
    assert states == ["paused", "starting", "ready"]


def test_host_ollama_runtime_is_detected_and_not_powered_from_nexora(client, monkeypatch):
    from backend.services import model_service

    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    for url, expected in [("http://ollama:11434", "kubernetes"), ("http://host.lima.internal:11434", "host")]:
        monkeypatch.setattr(settings(), "ollama_url", url)
        assert model_service.runtime_name() == expected
    assert model_service.model_workload() is None
    response = client.post("/api/deployments/ollama/power", json={"enabled": True}, headers=AUTH)
    assert response.status_code == 409 and "Mac's Ollama" in response.json()["detail"]
