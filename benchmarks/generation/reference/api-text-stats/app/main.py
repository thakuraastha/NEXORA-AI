"""Reference implementation of spec api-text-stats (benchmark self-check only; never shown to a model)."""

import re

from fastapi import FastAPI, HTTPException
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from time import perf_counter

app = FastAPI(title="api-text-stats")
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
    return {"message": "api-text-stats API"}


def missing(what="Record"):
    raise HTTPException(404, what + " not found")


class Text(BaseModel):
    text: str = Field(min_length=1, max_length=10000)


@app.post("/text/stats")
def stats(body: Text):
    words = [word.lower().strip(".,!?;:") for word in body.text.split()]
    words = [word for word in words if word]
    if not re.search(r"\w", body.text) or not words:
        raise HTTPException(422, "Text has no words")
    counts = {}
    for word in words:
        counts[word] = counts.get(word, 0) + 1
    top = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[0][0]
    return {"characters": len(body.text), "words": len(body.text.split()), "lines": body.text.count("\n") + 1, "top_word": top}
