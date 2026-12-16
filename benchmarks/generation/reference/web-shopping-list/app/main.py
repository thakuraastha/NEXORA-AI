"""Reference implementation of spec web-shopping-list (benchmark self-check only; never shown to a model)."""


from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field, StrictBool
from time import perf_counter

app = FastAPI(title="web-shopping-list")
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


class NewItem(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    quantity: int = Field(ge=1, le=99)


class Purchased(BaseModel):
    purchased: StrictBool


items: dict[int, dict] = {}
counter = {"next": 1}


@app.get("/api/items")
def list_items():
    return list(items.values())


@app.post("/api/items", status_code=201)
def add_item(body: NewItem):
    key = counter["next"]
    counter["next"] += 1
    items[key] = {"id": key, **body.model_dump(), "purchased": False}
    return items[key]


@app.post("/api/items/clear-purchased")
def clear_purchased():
    done = [key for key, item in items.items() if item["purchased"]]
    for key in done:
        del items[key]
    return {"removed": len(done)}


@app.patch("/api/items/{item_id}")
def mark(item_id: int, body: Purchased):
    if item_id not in items:
        missing("Item")
    items[item_id]["purchased"] = body.purchased
    return items[item_id]
