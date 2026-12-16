from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health_and_page():
    assert client.get("/health").json() == {"status": "ok"}
    assert "/assets/app.js" in client.get("/").text


def test_task_lifecycle():
    created = client.post("/api/tasks", json={"title": "Write report"})
    assert created.status_code == 201
    task_id = created.json()["id"]
    assert client.patch(f"/api/tasks/{task_id}", json={"done": True}).json()["done"] is True
    assert client.delete(f"/api/tasks/{task_id}").status_code == 204
