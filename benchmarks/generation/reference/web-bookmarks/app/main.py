"""Reference implementation of spec web-bookmarks (benchmark self-check only; never shown to a model)."""

from typing import Optional

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from time import perf_counter

app = FastAPI(title="web-bookmarks")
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


class NewBookmark(BaseModel):
    url: str = Field(max_length=500, pattern=r"^https?://\S+$")
    title: str = Field(min_length=1, max_length=100)
    tag: str = Field(pattern=r"^[a-z]{1,30}$")


bookmarks: dict[int, dict] = {}
counter = {"next": 1}


@app.post("/api/bookmarks", status_code=201)
def save(body: NewBookmark):
    key = counter["next"]
    counter["next"] += 1
    bookmarks[key] = {"id": key, **body.model_dump()}
    return bookmarks[key]


@app.get("/api/bookmarks")
def list_bookmarks(tag: Optional[str] = None):
    return [b for b in bookmarks.values() if tag is None or b["tag"] == tag]


@app.delete("/api/bookmarks/{bookmark_id}", status_code=204)
def delete(bookmark_id: int):
    if bookmarks.pop(bookmark_id, None) is None:
        missing("Bookmark")
    return Response(status_code=204)
