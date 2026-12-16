"""Reference implementation of spec api-temperature (benchmark self-check only; never shown to a model)."""

from typing import Literal

from fastapi import FastAPI, HTTPException
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel
from time import perf_counter

app = FastAPI(title="api-temperature")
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
    return {"message": "api-temperature API"}


def missing(what="Record"):
    raise HTTPException(404, what + " not found")


Unit = Literal["C", "F", "K"]
ZERO = {"C": -273.15, "F": -459.67, "K": 0.0}


class Conversion(BaseModel):
    value: float
    from_unit: Unit
    to_unit: Unit


@app.post("/convert/temperature")
def convert(body: Conversion):
    if body.value < ZERO[body.from_unit]:
        raise HTTPException(422, "Below absolute zero")
    kelvin = {"C": body.value + 273.15, "F": (body.value - 32) * 5 / 9 + 273.15, "K": body.value}[body.from_unit]
    result = {"C": kelvin - 273.15, "F": (kelvin - 273.15) * 9 / 5 + 32, "K": kelvin}[body.to_unit]
    return {**body.model_dump(), "result": round(result, 2)}
