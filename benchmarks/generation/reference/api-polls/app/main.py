"""Reference implementation of spec api-polls (benchmark self-check only; never shown to a model)."""


from fastapi import FastAPI, HTTPException
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field, field_validator
from time import perf_counter

app = FastAPI(title="api-polls")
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
    return {"message": "api-polls API"}


def missing(what="Record"):
    raise HTTPException(404, what + " not found")


class NewPoll(BaseModel):
    question: str = Field(min_length=1, max_length=200)
    options: list[str] = Field(min_length=2, max_length=6)

    @field_validator("options")
    @classmethod
    def distinct(cls, value):
        if any(not item.strip() for item in value) or len(set(value)) != len(value):
            raise ValueError("options must be distinct and non-empty")
        return value


class Vote(BaseModel):
    option_id: int


polls: dict[int, dict] = {}


@app.post("/polls", status_code=201)
def create(body: NewPoll):
    key = len(polls) + 1
    polls[key] = {"id": key, "question": body.question,
                  "options": [{"id": index, "text": text, "votes": 0} for index, text in enumerate(body.options, 1)]}
    return polls[key]


@app.post("/polls/{poll_id}/votes")
def vote(poll_id: int, body: Vote):
    poll = polls.get(poll_id) or missing("Poll")
    option = next((o for o in poll["options"] if o["id"] == body.option_id), None)
    if option is None:
        raise HTTPException(422, "Unknown option")
    option["votes"] += 1
    return {"option_id": option["id"], "votes": option["votes"]}


@app.get("/polls/{poll_id}/results")
def results(poll_id: int):
    poll = polls.get(poll_id) or missing("Poll")
    return {"poll_id": poll_id, "total_votes": sum(o["votes"] for o in poll["options"]), "options": poll["options"]}
