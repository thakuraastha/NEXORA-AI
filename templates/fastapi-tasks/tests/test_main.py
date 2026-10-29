from fastapi.testclient import TestClient
from app.main import app
client = TestClient(app)

def test_health():
    assert client.get("/health").json() == {"status": "ok"}

def test_root():
    assert client.get("/").status_code == 200

def test_crud():
    created = client.post("/tasks", json={"title":"Example"})
    assert created.status_code == 201
    item_id = created.json()["id"]
    assert any(i["id"] == item_id for i in client.get("/tasks").json())
    assert client.put(f"/tasks/{item_id}", json={"title":"Updated"}).json()["title"] == "Updated"
    assert client.delete(f"/tasks/{item_id}").status_code == 204
    assert client.put(f"/tasks/{item_id}", json={"title":"Missing"}).status_code == 404
    assert client.post("/tasks", json={"title":""}).status_code == 422
