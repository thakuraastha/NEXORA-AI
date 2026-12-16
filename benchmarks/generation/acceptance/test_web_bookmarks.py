"""Acceptance tests for spec web-bookmarks (hand-written from the spec, before any generation)."""

import uuid

import pytest

from support import assert_fits_viewport, expect_call, expect_status, find, home, json_of, query_of, text, unique

SPEC_ID = "web-bookmarks"
BOOKMARK_PATH = r"/api/bookmarks/\d+"


def tag():
    return "t" + "".join(chr(97 + int(c, 16) % 26) for c in uuid.uuid4().hex[:8])


def save(api, title, tag_name, url="https://example.com/page"):
    body = {"url": url, "title": title, "tag": tag_name}
    return json_of(expect_status(api.post("/api/bookmarks", json=body), 201), dict)


def listing(api, **params):
    return json_of(expect_status(api.get("/api/bookmarks", params=params), 200), list)


def test_api_save_and_list(api):
    bookmark = save(api, unique("Docs"), "docs", "http://example.org/a")
    assert isinstance(bookmark["id"], int) and bookmark["url"] == "http://example.org/a" and bookmark["tag"] == "docs"
    assert find(listing(api), id=bookmark["id"], title=bookmark["title"])


def test_api_filter_by_tag(api):
    mine, other = tag(), tag()
    wanted, unwanted = save(api, unique("Wanted"), mine), save(api, unique("Other"), other)
    only = listing(api, tag=mine)
    assert find(only, id=wanted["id"]) and not find(only, id=unwanted["id"]) and all(b["tag"] == mine for b in only)


@pytest.mark.parametrize(
    "change",
    [{"url": "ftp://example.com"}, {"url": "example.com"}, {"url": "https://" + "a" * 500}, {"title": ""},
     {"title": "t" * 101}, {"tag": "Docs"}, {"tag": "two words"}, {"tag": "tag1"}, {"tag": ""}, {"tag": "a" * 31}],
)
def test_api_rejects_invalid_bookmarks(api, change):
    body = {"url": "https://example.com", "title": "Valid", "tag": "valid", **change}
    expect_status(api.post("/api/bookmarks", json=body), 422)


def test_api_delete_and_unknown_id(api):
    bookmark = save(api, unique("Temporary"), "temp")
    response = expect_status(api.delete(f"/api/bookmarks/{bookmark['id']}"), 204)
    assert not response.content
    assert not find(listing(api), id=bookmark["id"])
    expect_status(api.delete(f"/api/bookmarks/{bookmark['id']}"), 404)


@pytest.mark.browser
def test_ui_save_and_delete_through_api(ui, api):
    page, title = ui.page, unique("Python docs")
    home(page)
    page.get_by_label(text("^\\s*url")).fill("https://docs.python.org/3/")
    page.get_by_label(text("^\\s*title")).fill(title)
    page.get_by_label(text("^\\s*tag")).fill("python")
    response = expect_call(page, "POST", "/api/bookmarks", lambda: page.get_by_role("button", name=text("save bookmark")).click())
    assert response.status == 201
    link = page.get_by_role("link", name=title)
    link.wait_for()
    assert link.get_attribute("href") == "https://docs.python.org/3/"
    stored = find(api.get("/api/bookmarks").json(), title=title, tag="python")
    assert len(stored) == 1, "The bookmark saved in the page is not stored by the API"
    item = page.get_by_role("listitem").filter(has_text=title)
    deleted = expect_call(page, "DELETE", BOOKMARK_PATH, lambda: item.get_by_role("button", name=text("delete")).click())
    assert deleted.status == 204 and deleted.url.endswith(f"/api/bookmarks/{stored[0]['id']}")
    link.wait_for(state="detached")
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_invalid_url_shows_error(ui, api):
    page, title = ui.page, unique("Old protocol")
    home(page)
    page.get_by_label(text("^\\s*url")).fill("ftp://files.example.com")
    page.get_by_label(text("^\\s*title")).fill(title)
    page.get_by_label(text("^\\s*tag")).fill("files")
    page.get_by_role("button", name=text("save bookmark")).click()
    page.get_by_text(text("invalid|error")).first.wait_for()
    assert not find(api.get("/api/bookmarks").json(), title=title)


@pytest.mark.browser
def test_ui_filter_through_api(ui, api):
    mine, other = tag(), tag()
    wanted, unwanted = save(api, unique("Keep"), mine), save(api, unique("Hide"), other)
    page = ui.page
    home(page)
    page.get_by_label(text("filter by tag")).fill(mine)
    response = expect_call(page, "GET", "/api/bookmarks", lambda: page.get_by_role("button", name=text("^\\s*filter")).click())
    assert query_of(response).get("tag") == mine
    page.get_by_role("link", name=wanted["title"]).wait_for()
    assert not page.get_by_role("link", name=unwanted["title"]).is_visible()


@pytest.mark.browser
def test_ui_fits_narrow_viewport(narrow_ui):
    page = narrow_ui.page
    home(page)
    assert_fits_viewport(
        page, page.get_by_label(text("^\\s*url")), page.get_by_label(text("^\\s*title")), page.get_by_label(text("^\\s*tag")),
        page.get_by_role("button", name=text("save bookmark")),
    )
