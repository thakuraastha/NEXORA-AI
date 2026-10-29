from fastapi import HTTPException
from pydantic import BaseModel, Field
from fastapi import FastAPI
from prometheus_client import Counter, Histogram, make_asgi_app
from time import perf_counter

app = FastAPI(title="NEXORA AI Generated API")
REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("http_request_duration_seconds", "Request latency", ["method", "path"])
app.mount("/metrics", make_asgi_app())

@app.middleware("http")
async def metrics(request, call_next):
    """Measure bounded route labels and HTTP status."""
    start = perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    path = getattr(route, "path", "unmatched")
    REQUESTS.labels(request.method, path, str(response.status_code)).inc()
    LATENCY.labels(request.method, path).observe(perf_counter() - start)
    return response

@app.get("/health")
def health():
    """Return application readiness."""
    return {"status": "ok"}

@app.get("/")
def root():
    """Greet the caller."""
    return {"message": "Hello from NEXORA AI"}


class Item(BaseModel):
    """Validated input record."""
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(default="", max_length=5000)

items: dict[int, dict] = {}
next_id = 1

@app.post("/notes", status_code=201)
def create_item(item: Item):
    """Create a record in this demo process's memory."""
    global next_id
    item_id = next_id
    next_id += 1
    items[item_id] = {"id": item_id, **item.model_dump()}
    return items[item_id]

@app.get("/notes")
def list_items():
    """List records held by this process."""
    return list(items.values())

@app.put("/notes/{item_id}")
def update_item(item_id: int, item: Item):
    """Replace an existing record."""
    if item_id not in items:
        raise HTTPException(404, "Record not found")
    items[item_id] = {"id": item_id, **item.model_dump()}
    return items[item_id]

@app.delete("/notes/{item_id}", status_code=204)
def delete_item(item_id: int):
    """Delete a record."""
    if item_id not in items:
        raise HTTPException(404, "Record not found")
    del items[item_id]
