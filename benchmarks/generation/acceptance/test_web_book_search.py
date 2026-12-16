"""Acceptance tests for spec web-book-search (hand-written from the spec, before any generation)."""

import uuid

import pytest

from support import assert_fits_viewport, expect_call, expect_status, find, home, json_of, query_of, text

SPEC_ID = "web-book-search"


def add(api, title, author="Anon"):
    return json_of(expect_status(api.post("/api/books", json={"title": title, "author": author}), 201), dict)


def search(api, q):
    return json_of(expect_status(api.get("/api/books", params={"q": q}), 200), list)


def test_api_add_read_list(api):
    token = uuid.uuid4().hex[:8]
    book = add(api, f"Dune {token}", "Frank Herbert")
    assert isinstance(book["id"], int) and book["title"] == f"Dune {token}" and book["author"] == "Frank Herbert"
    assert json_of(expect_status(api.get(f"/api/books/{book['id']}"), 200), dict) == book
    assert find(json_of(expect_status(api.get("/api/books"), 200), list), id=book["id"])


def test_api_search_matches_title_or_author_case_insensitively(api):
    token = uuid.uuid4().hex[:8]
    by_title = add(api, f"The {token} Garden", "Someone")
    by_author = add(api, "Unrelated title", f"Author {token.upper()}")
    other = add(api, "Completely different", "Nobody")
    found = search(api, token.upper())
    assert find(found, id=by_title["id"]) and find(found, id=by_author["id"]) and not find(found, id=other["id"])
    assert len(search(api, token.lower())) == 2


def test_api_search_without_match_is_empty(api):
    assert search(api, "zz" + uuid.uuid4().hex) == []


@pytest.mark.parametrize("body", [{"title": "", "author": "A"}, {"title": "T", "author": ""}, {"title": "t" * 201, "author": "A"}, {"title": "T", "author": "a" * 121}, {"title": "T"}])
def test_api_rejects_invalid_books(api, body):
    expect_status(api.post("/api/books", json=body), 422)


def test_api_unknown_id_returns_404(api):
    expect_status(api.get("/api/books/909090"), 404)


@pytest.mark.browser
def test_ui_search_queries_api_and_lists_matches(ui, api):
    token = uuid.uuid4().hex[:8]
    match = add(api, f"Atlas {token}", "Cartographer")
    other = add(api, "Unmatched volume", "Someone else")
    page = ui.page
    home(page)
    page.get_by_label(text("^\\s*search")).fill(token)
    response = expect_call(page, "GET", "/api/books", lambda: page.get_by_role("button", name=text("^\\s*search")).click())
    assert response.status == 200 and query_of(response).get("q") == token
    page.get_by_text(match["title"]).first.wait_for()
    assert not page.get_by_text(other["title"]).is_visible()
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_no_results_message(ui):
    page = ui.page
    home(page)
    page.get_by_label(text("^\\s*search")).fill("zz" + uuid.uuid4().hex)
    expect_call(page, "GET", "/api/books", lambda: page.get_by_role("button", name=text("^\\s*search")).click())
    page.get_by_text(text("no books found")).first.wait_for()


@pytest.mark.browser
def test_ui_fits_narrow_viewport(narrow_ui):
    page = narrow_ui.page
    home(page)
    assert_fits_viewport(page, page.get_by_label(text("^\\s*search")), page.get_by_role("button", name=text("^\\s*search")))
