"""Reference implementation of spec web-unit-converter (benchmark self-check only; never shown to a model)."""

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, make_asgi_app
from time import perf_counter

app = FastAPI(title="Unit converter")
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


# Kilograms or kilometres per unit; conversions stay within one dimension.
UNITS = {"km": ("length", 1.0), "mi": ("length", 1.609344), "kg": ("weight", 1.0), "lb": ("weight", 0.45359237)}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return FileResponse("web/index.html")


@app.get("/api/convert")
def convert(value: float = Query(...), from_unit: str = Query(...), to_unit: str = Query(...)):
    if from_unit not in UNITS or to_unit not in UNITS:
        raise HTTPException(422, "Unknown unit; use km, mi, kg or lb")
    if UNITS[from_unit][0] != UNITS[to_unit][0]:
        raise HTTPException(422, f"Cannot convert {from_unit} to {to_unit}")
    result = round(value * UNITS[from_unit][1] / UNITS[to_unit][1], 3)
    return {"value": value, "from_unit": from_unit, "to_unit": to_unit, "result": result}
