from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_book_lifecycle():
    book = client.post("/books", json={"title": "Emma", "author": "Jane Austen", "year": 1815}).json()
    assert client.get(f"/books/{book['id']}").json() == book
    assert client.delete(f"/books/{book['id']}").status_code == 204
