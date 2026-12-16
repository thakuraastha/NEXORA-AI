"""Reference implementation of spec api-notes-search (benchmark self-check only; never shown to a model)."""


from fastapi import FastAPI, HTTPException, Query
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from time import perf_counter

app = FastAPI(title="api-notes-search")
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


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return {"message": "api-notes-search API"}


def missing(what="Record"):
    raise HTTPException(404, what + " not found")


class NewNote(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=5000)


notes: dict[int, dict] = {}


@app.post("/notes", status_code=201)
def create(body: NewNote):
    key = len(notes) + 1
    notes[key] = {"id": key, **body.model_dump()}
    return notes[key]


@app.get("/notes/search")
def search(q: str = Query(min_length=1, max_length=100), limit: int = Query(10, ge=1, le=50), offset: int = Query(0, ge=0)):
    needle = q.lower()
    found = [n for n in notes.values() if needle in n["title"].lower() or needle in n["body"].lower()]
    return {"total": len(found), "items": found[offset:offset + limit]}


@app.get("/notes/{note_id}")
def read(note_id: int):
    return notes.get(note_id) or missing("Note")
