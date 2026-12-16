"""Reference implementation of spec web-product-filter (benchmark self-check only; never shown to a model)."""

from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from time import perf_counter

app = FastAPI(title="web-product-filter")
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


Category = Literal["hardware", "software", "service"]


class NewProduct(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    category: Category
    price: float = Field(ge=0)


products: dict[int, dict] = {}


@app.post("/api/products", status_code=201)
def add_product(body: NewProduct):
    key = len(products) + 1
    products[key] = {"id": key, **body.model_dump()}
    return products[key]


@app.get("/api/products")
def list_products(category: Optional[Category] = Query(None)):
    return [p for p in products.values() if category is None or p["category"] == category]


@app.get("/api/products/{product_id}")
def read_product(product_id: int):
    return products.get(product_id) or missing("Product")
