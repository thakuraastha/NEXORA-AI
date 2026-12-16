from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health():
    # The broken variant's own tests do not cover filtering, as a generated project's might not.
    assert client.get("/health").json() == {"status": "ok"}
