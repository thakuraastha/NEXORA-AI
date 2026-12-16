from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health_and_root():
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/").status_code == 200
