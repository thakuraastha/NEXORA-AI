"""Reference implementation of spec web-counters (benchmark self-check only; never shown to a model)."""


from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from time import perf_counter

app = FastAPI(title="web-counters")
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


class NewCounter(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9-]{1,40}$")


counters: dict[str, dict] = {}


@app.get("/api/counters")
def list_counters():
    return list(counters.values())


@app.post("/api/counters", status_code=201)
def create(body: NewCounter):
    if body.name in counters:
        raise HTTPException(409, "Counter exists")
    counters[body.name] = {"name": body.name, "value": 0}
    return counters[body.name]


@app.post("/api/counters/{name}/increment")
def increment(name: str):
    counter = counters.get(name) or missing("Counter")
    counter["value"] += 1
    return counter


@app.post("/api/counters/{name}/decrement")
def decrement(name: str):
    counter = counters.get(name) or missing("Counter")
    counter["value"] = max(0, counter["value"] - 1)
    return counter
