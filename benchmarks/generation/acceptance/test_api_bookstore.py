"""Acceptance tests for spec api-bookstore (hand-written from the spec, before any generation)."""

import pytest

from support import expect_status, find, json_of, unique

SPEC_ID = "api-bookstore"


def add(api, **fields):
    body = {"title": unique("Emma"), "author": "Jane Austen", "year": 1815, **fields}
    return json_of(expect_status(api.post("/books", json=body), 201), dict)


def test_starts_empty(api):
    assert json_of(expect_status(api.get("/books"), 200), list) == []


def test_create_read_and_list(api):
    book = add(api, year=1960)
    assert isinstance(book["id"], int) and book["author"] == "Jane Austen" and book["year"] == 1960
    assert json_of(expect_status(api.get(f"/books/{book['id']}"), 200), dict) == book
    assert find(json_of(api.get("/books"), list), id=book["id"], title=book["title"])


def test_ids_are_distinct(api):
    first, second = add(api), add(api)
    assert first["id"] != second["id"]


@pytest.mark.parametrize(
    "change",
    [{"year": 1449}, {"year": 2101}, {"year": "old"}, {"title": ""}, {"title": "t" * 201}, {"author": ""},
     {"author": "a" * 121}],
)
def test_create_rejects_invalid_fields(api, change):
    body = {"title": "Valid title", "author": "Valid author", "year": 2000, **change}
    expect_status(api.post("/books", json=body), 422)


@pytest.mark.parametrize("missing", ["title", "author", "year"])
def test_create_requires_every_field(api, missing):
    body = {"title": "Valid title", "author": "Valid author", "year": 2000}
    body.pop(missing)
    expect_status(api.post("/books", json=body), 422)


def test_boundary_years_are_accepted(api):
    assert add(api, year=1450)["year"] == 1450
    assert add(api, year=2100)["year"] == 2100


def test_put_replaces_all_fields(api):
    book = add(api)
    title = unique("Persuasion")
    replaced = json_of(
        expect_status(api.put(f"/books/{book['id']}", json={"title": title, "author": "J. Austen", "year": 1817}), 200),
        dict,
    )
    assert replaced == {"id": book["id"], "title": title, "author": "J. Austen", "year": 1817}
    assert json_of(api.get(f"/books/{book['id']}"), dict) == replaced


def test_put_validates_and_keeps_the_book(api):
    book = add(api)
    expect_status(api.put(f"/books/{book['id']}", json={"title": "X", "author": "Y", "year": 1000}), 422)
    assert json_of(api.get(f"/books/{book['id']}"), dict) == book


def test_unknown_ids_return_404(api):
    expect_status(api.get("/books/424242"), 404)
    expect_status(api.put("/books/424242", json={"title": "X", "author": "Y", "year": 2000}), 404)
    expect_status(api.delete("/books/424242"), 404)


def test_delete_removes_book(api):
    book = add(api)
    response = expect_status(api.delete(f"/books/{book['id']}"), 204)
    assert not response.content
    expect_status(api.get(f"/books/{book['id']}"), 404)
    assert not find(json_of(api.get("/books"), list), id=book["id"])
