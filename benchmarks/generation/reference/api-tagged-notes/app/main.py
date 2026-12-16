"""Reference implementation of spec api-tagged-notes (benchmark self-check only; never shown to a model)."""

import re
from typing import Optional

from fastapi import FastAPI, HTTPException, Response
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field, field_validator
from time import perf_counter

app = FastAPI(title="api-tagged-notes")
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
    return {"message": "api-tagged-notes API"}


def missing(what="Record"):
    raise HTTPException(404, what + " not found")


class NoteBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=5000)
    tags: list[str] = Field(default_factory=list, max_length=5)

    @field_validator("tags")
    @classmethod
    def words(cls, value):
        if len(set(value)) != len(value) or not all(re.fullmatch(r"[a-z]{1,20}", tag) for tag in value):
            raise ValueError("tags must be distinct lowercase words")
        return value


notes: dict[int, dict] = {}
counter = {"next": 1}


@app.post("/notes", status_code=201)
def create(body: NoteBody):
    key = counter["next"]
    counter["next"] += 1
    notes[key] = {"id": key, **body.model_dump()}
    return notes[key]


@app.get("/notes")
def list_notes(tag: Optional[str] = None):
    return [n for n in notes.values() if tag is None or tag in n["tags"]]


@app.get("/notes/{note_id}")
def read(note_id: int):
    return notes.get(note_id) or missing("Note")


@app.put("/notes/{note_id}")
def replace(note_id: int, body: NoteBody):
    if note_id not in notes:
        missing("Note")
    notes[note_id] = {"id": note_id, **body.model_dump()}
    return notes[note_id]


@app.delete("/notes/{note_id}", status_code=204)
def delete(note_id: int):
    if notes.pop(note_id, None) is None:
        missing("Note")
    return Response(status_code=204)
