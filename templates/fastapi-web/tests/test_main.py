from fastapi.testclient import TestClient
from app.main import app
client = TestClient(app)

def test_health():
    assert client.get("/health").json() == {"status": "ok"}

def test_web_assets_are_connected():
    page = client.get("/")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "/assets/app.js" in page.text
    assert client.get("/assets/app.js").status_code == 200
    assert client.get("/assets/style.css").status_code == 200


def test_browser_greeting_api():
    response = client.post("/api/greet", json={"name": "developer"})
    assert response.status_code == 200
    assert response.json() == {"message": "Hello, developer!"}
    assert client.post("/api/greet", json={"name": ""}).status_code == 422
