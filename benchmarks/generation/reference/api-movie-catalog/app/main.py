"""Reference implementation of spec api-movie-catalog (benchmark self-check only; never shown to a model)."""

from typing import Optional

from fastapi import FastAPI, HTTPException
from prometheus_client import Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from time import perf_counter

app = FastAPI(title="api-movie-catalog")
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
    return {"message": "api-movie-catalog API"}


def missing(what="Record"):
    raise HTTPException(404, what + " not found")


class NewMovie(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    genre: str = Field(pattern=r"^[a-z]{1,40}$")
    year: int = Field(ge=1888, le=2100)


movies: dict[int, dict] = {}


@app.post("/movies", status_code=201)
def add(body: NewMovie):
    key = len(movies) + 1
    movies[key] = {"id": key, **body.model_dump()}
    return movies[key]


@app.get("/movies")
def list_movies(genre: Optional[str] = None, min_year: Optional[int] = None):
    return [m for m in movies.values() if (genre is None or m["genre"] == genre) and (min_year is None or m["year"] >= min_year)]


@app.get("/movies/{movie_id}")
def read(movie_id: int):
    return movies.get(movie_id) or missing("Movie")
