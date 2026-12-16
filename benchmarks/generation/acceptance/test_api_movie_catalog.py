"""Acceptance tests for spec api-movie-catalog (hand-written from the spec, before any generation)."""

import uuid

import pytest

from support import expect_status, find, json_of, unique

SPEC_ID = "api-movie-catalog"


def genre():
    return "".join(chr(97 + int(c, 16) % 26) for c in uuid.uuid4().hex[:10])


def add(api, title, genre_name, year):
    body = {"title": title, "genre": genre_name, "year": year}
    return json_of(expect_status(api.post("/movies", json=body), 201), dict)


def listing(api, **params):
    return json_of(expect_status(api.get("/movies", params=params), 200), list)


def test_starts_empty(api):
    assert listing(api) == []


def test_add_and_read(api):
    movie = add(api, unique("Alien"), "scifi", 1979)
    assert isinstance(movie["id"], int) and movie["genre"] == "scifi" and movie["year"] == 1979
    assert json_of(expect_status(api.get(f"/movies/{movie['id']}"), 200), dict) == movie
    assert find(listing(api), id=movie["id"])


def test_filters_by_genre_and_min_year(api):
    mine = genre()
    old, new = add(api, unique("Old"), mine, 1950), add(api, unique("New"), mine, 2010)
    other = add(api, unique("Other"), genre(), 2010)
    by_genre = listing(api, genre=mine)
    assert {m["id"] for m in by_genre} == {old["id"], new["id"]}
    both = listing(api, genre=mine, min_year=2000)
    assert [m["id"] for m in both] == [new["id"]]
    recent = listing(api, min_year=2010)
    assert find(recent, id=new["id"]) and find(recent, id=other["id"]) and not find(recent, id=old["id"])
    assert all(m["year"] >= 2010 for m in recent)


def test_filters_without_match_return_empty_list(api):
    assert listing(api, genre=genre()) == []
    assert all(m["year"] >= 2100 for m in listing(api, min_year=2100))


def test_rejects_non_integer_min_year(api):
    expect_status(api.get("/movies", params={"min_year": "recent"}), 422)


@pytest.mark.parametrize(
    "body",
    [{"title": "", "genre": "drama", "year": 2000}, {"title": "t" * 201, "genre": "drama", "year": 2000},
     {"title": "Early", "genre": "drama", "year": 1887}, {"title": "Late", "genre": "drama", "year": 2101},
     {"title": "Caps", "genre": "Drama", "year": 2000}, {"title": "Digits", "genre": "sci-fi", "year": 2000},
     {"title": "Long", "genre": "g" * 41, "year": 2000}, {"title": "Missing", "genre": "drama"}],
)
def test_rejects_invalid_movies(api, body):
    expect_status(api.post("/movies", json=body), 422)


def test_unknown_id_returns_404(api):
    expect_status(api.get("/movies/747474"), 404)
