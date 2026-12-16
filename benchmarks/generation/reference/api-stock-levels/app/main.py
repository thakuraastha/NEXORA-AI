"""Reference implementation of spec api-stock-levels (benchmark self-check only; never shown to a model)."""


from fastapi import FastAPI, HTTPException
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field, StrictInt
from time import perf_counter

app = FastAPI(title="api-stock-levels")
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
    return {"message": "api-stock-levels API"}


def missing(what="Record"):
    raise HTTPException(404, what + " not found")


class NewItem(BaseModel):
    sku: str = Field(pattern=r"^[A-Z]{3}-[0-9]{3}$")
    quantity: int = Field(ge=0)


class Adjust(BaseModel):
    delta: StrictInt


items: dict[str, dict] = {}


@app.post("/items", status_code=201)
def register(body: NewItem):
    if body.sku in items:
        raise HTTPException(409, "SKU exists")
    items[body.sku] = body.model_dump()
    return items[body.sku]


@app.get("/items/{sku}")
def read(sku: str):
    return items.get(sku) or missing("Item")


@app.post("/items/{sku}/adjust")
def adjust(sku: str, body: Adjust):
    item = items.get(sku) or missing("Item")
    if body.delta == 0 or item["quantity"] + body.delta < 0:
        raise HTTPException(422, "Invalid adjustment")
    item["quantity"] += body.delta
    return item
