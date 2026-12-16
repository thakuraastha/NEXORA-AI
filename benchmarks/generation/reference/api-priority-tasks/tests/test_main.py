from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_filter():
    client.post("/tasks", json={"title": "A", "priority": "high"})
    client.post("/tasks", json={"title": "B", "priority": "low"})
    assert [task["title"] for task in client.get("/tasks", params={"priority": "high"}).json()] == ["A"]
