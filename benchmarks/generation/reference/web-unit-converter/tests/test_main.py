from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health_and_page():
    assert client.get("/health").json() == {"status": "ok"}
    assert "/assets/app.js" in client.get("/").text


def test_conversion():
    assert client.get("/api/convert", params={"value": 10, "from_unit": "km", "to_unit": "mi"}).json()["result"] == 6.214
    assert client.get("/api/convert", params={"value": 1, "from_unit": "km", "to_unit": "kg"}).status_code == 422
