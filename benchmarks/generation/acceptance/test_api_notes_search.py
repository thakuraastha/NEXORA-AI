"""Acceptance tests for spec api-notes-search (hand-written from the spec, before any generation)."""

import uuid

import pytest

from support import expect_status, json_of

SPEC_ID = "api-notes-search"


def create(api, title, body=None):
    payload = {"title": title} if body is None else {"title": title, "body": body}
    return json_of(expect_status(api.post("/notes", json=payload), 201), dict)


def search(api, **params):
    return json_of(expect_status(api.get("/notes/search", params=params), 200), dict)


def test_search_with_no_match_is_empty(api):
    assert search(api, q="zz" + uuid.uuid4().hex) == {"total": 0, "items": []}


def test_create_and_read(api):
    note = create(api, "Groceries", "milk and bread")
    assert isinstance(note["id"], int) and note == {"id": note["id"], "title": "Groceries", "body": "milk and bread"}
    assert json_of(expect_status(api.get(f"/notes/{note['id']}"), 200), dict) == note
    assert create(api, "No body")["body"] == ""


def test_search_title_or_body_case_insensitive_ordered_by_id(api):
    token = uuid.uuid4().hex[:8]
    first = create(api, f"Plan {token.upper()}")
    second = create(api, "Other", f"mentions {token} here")
    create(api, "Unrelated", "nothing")
    result = search(api, q=token)
    assert result["total"] == 2 and [n["id"] for n in result["items"]] == [first["id"], second["id"]]


def test_pagination(api):
    token = uuid.uuid4().hex[:8]
    notes = [create(api, f"{token} {index}") for index in range(5)]
    page = search(api, q=token, limit=2, offset=1)
    assert page["total"] == 5 and [n["id"] for n in page["items"]] == [notes[1]["id"], notes[2]["id"]]
    assert [n["id"] for n in search(api, q=token, offset=4)["items"]] == [notes[4]["id"]]
    assert search(api, q=token, offset=10) == {"total": 5, "items": []}


def test_default_limit_is_ten(api):
    token = uuid.uuid4().hex[:8]
    for index in range(12):
        create(api, f"{token} {index}")
    result = search(api, q=token)
    assert result["total"] == 12 and len(result["items"]) == 10
    assert len(search(api, q=token, limit=50)["items"]) == 12


@pytest.mark.parametrize(
    "params", [{}, {"q": ""}, {"q": "q" * 101}, {"q": "a", "limit": 0}, {"q": "a", "limit": 51}, {"q": "a", "offset": -1},
               {"q": "a", "limit": "many"}],
)
def test_rejects_invalid_parameters(api, params):
    expect_status(api.get("/notes/search", params=params), 422)


@pytest.mark.parametrize("body", [{"title": ""}, {"title": "t" * 201}, {"title": "ok", "body": "b" * 5001}, {"body": "no title"}])
def test_rejects_invalid_notes(api, body):
    expect_status(api.post("/notes", json=body), 422)


def test_unknown_id_returns_404(api):
    expect_status(api.get("/notes/393939"), 404)
