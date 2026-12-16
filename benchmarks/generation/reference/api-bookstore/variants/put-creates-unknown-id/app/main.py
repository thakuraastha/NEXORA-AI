"""Reference implementation of spec api-bookstore (benchmark self-check only; never shown to a model)."""

from fastapi import FastAPI, HTTPException, Response
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from time import perf_counter

app = FastAPI(title="Bookstore")
REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("http_request_duration_seconds", "Request latency", ["method", "path"])
app.mount("/metrics", make_asgi_app())


@app.middleware("http")
async def metrics(request, call_next):
    start = perf_counter()
    response = await call_next(request)
    path = getattr(request.scope.get("route"), "path", "unmatched")
    REQUESTS.labels(request.method, path, str(response.status_code)).inc()
    LATENCY.labels(request.method, path).observe(perf_counter() - start)
    return response


class Book(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    author: str = Field(min_length=1, max_length=120)
    year: int = Field(ge=1450, le=2100)


books: dict[int, dict] = {}
next_id = 1


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return {"message": "Bookstore API"}


@app.get("/books")
def list_books():
    return list(books.values())


@app.post("/books", status_code=201)
def create_book(book: Book):
    global next_id
    books[next_id] = {"id": next_id, **book.model_dump()}
    next_id += 1
    return books[next_id - 1]


def existing(book_id):
    if book_id not in books:
        raise HTTPException(404, "Book not found")
    return books[book_id]


@app.get("/books/{book_id}")
def read_book(book_id: int):
    return existing(book_id)


@app.put("/books/{book_id}")
def replace_book(book_id: int, book: Book):
    # Deliberately broken variant: PUT to an unknown id creates the book instead of answering 404.
    books[book_id] = {"id": book_id, **book.model_dump()}
    return books[book_id]


@app.delete("/books/{book_id}", status_code=204)
def delete_book(book_id: int):
    existing(book_id)
    del books[book_id]
    return Response(status_code=204)
