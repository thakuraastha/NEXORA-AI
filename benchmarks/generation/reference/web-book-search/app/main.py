"""Reference implementation of spec web-book-search (benchmark self-check only; never shown to a model)."""

from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from time import perf_counter

app = FastAPI(title="web-book-search")
REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("http_request_duration_seconds", "Request latency", ["method", "path"])
app.mount("/metrics", make_asgi_app())
app.mount("/assets", StaticFiles(directory="web/assets"), name="assets")


@app.middleware("http")
async def metrics(request, call_next):
    start = perf_counter()
    response = await call_next(request)
    path = getattr(request.scope.get("route"), "path", "unmatched")
    REQUESTS.labels(request.method, path, str(response.status_code)).inc()
    LATENCY.labels(request.method, path).observe(perf_counter() - start)
    return response


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return FileResponse("web/index.html")


def missing(what="Record"):
    raise HTTPException(404, what + " not found")


class NewBook(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    author: str = Field(min_length=1, max_length=120)


books: dict[int, dict] = {}


@app.post("/api/books", status_code=201)
def add_book(body: NewBook):
    key = len(books) + 1
    books[key] = {"id": key, **body.model_dump()}
    return books[key]


@app.get("/api/books")
def search_books(q: Optional[str] = None):
    needle = (q or "").lower()
    return [b for b in books.values() if needle in b["title"].lower() or needle in b["author"].lower()]


@app.get("/api/books/{book_id}")
def read_book(book_id: int):
    return books.get(book_id) or missing("Book")
