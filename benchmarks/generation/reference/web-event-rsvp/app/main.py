"""Reference implementation of spec web-event-rsvp (benchmark self-check only; never shown to a model)."""


from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from time import perf_counter

app = FastAPI(title="web-event-rsvp")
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


class NewEvent(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    capacity: int = Field(ge=1, le=500)


class Rsvp(BaseModel):
    name: str = Field(min_length=1, max_length=80)


events: dict[int, dict] = {}


@app.post("/api/events", status_code=201)
def create_event(body: NewEvent):
    key = len(events) + 1
    events[key] = {"id": key, **body.model_dump(), "attendees": []}
    return events[key]


@app.get("/api/events")
def list_events():
    return list(events.values())


@app.post("/api/events/{event_id}/rsvps", status_code=201)
def rsvp(event_id: int, body: Rsvp):
    event = events.get(event_id) or missing("Event")
    if len(event["attendees"]) >= event["capacity"]:
        raise HTTPException(409, "Event is full")
    event["attendees"].append(body.name)
    return {"event_id": event_id, "name": body.name, "remaining": event["capacity"] - len(event["attendees"])}
