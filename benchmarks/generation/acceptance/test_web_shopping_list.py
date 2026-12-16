"""Acceptance tests for spec web-shopping-list (hand-written from the spec, before any generation)."""

import pytest

from support import assert_fits_viewport, expect_call, expect_status, find, home, json_of, text, unique

SPEC_ID = "web-shopping-list"
ITEM_PATH = r"/api/items/\d+"


def add(api, name, quantity=1):
    return json_of(expect_status(api.post("/api/items", json={"name": name, "quantity": quantity}), 201), dict)


def items(api):
    return json_of(expect_status(api.get("/api/items"), 200), list)


def test_api_starts_empty(api):
    assert items(api) == []


def test_api_add_and_mark(api):
    item = add(api, unique("Milk"), 2)
    assert isinstance(item["id"], int) and item["quantity"] == 2 and item["purchased"] is False
    marked = json_of(expect_status(api.patch(f"/api/items/{item['id']}", json={"purchased": True}), 200), dict)
    assert marked == {**item, "purchased": True}
    assert find(items(api), id=item["id"], purchased=True)
    expect_status(api.patch(f"/api/items/{item['id']}", json={"purchased": "yes"}), 422)


@pytest.mark.parametrize(
    "body", [{"name": "", "quantity": 1}, {"name": "n" * 81, "quantity": 1}, {"name": "Eggs", "quantity": 0},
             {"name": "Eggs", "quantity": 100}, {"name": "Eggs", "quantity": 1.5}, {"name": "Eggs"}],
)
def test_api_rejects_invalid_items(api, body):
    expect_status(api.post("/api/items", json=body), 422)


def test_api_clear_purchased_removes_only_purchased(api):
    keep, drop = add(api, unique("Bread")), add(api, unique("Jam"), 99)
    expect_status(api.patch(f"/api/items/{drop['id']}", json={"purchased": True}), 200)
    purchased = len(find(items(api), purchased=True))
    removed = json_of(expect_status(api.post("/api/items/clear-purchased"), 200), dict)
    assert removed == {"removed": purchased}
    remaining = items(api)
    assert find(remaining, id=keep["id"]) and not find(remaining, id=drop["id"]) and not find(remaining, purchased=True)
    assert json_of(api.post("/api/items/clear-purchased"), dict) == {"removed": 0}


def test_api_unknown_id_returns_404(api):
    expect_status(api.patch("/api/items/404404", json={"purchased": True}), 404)


@pytest.mark.browser
def test_ui_empty_state(ui):
    page = ui.page
    home(page)
    page.get_by_text(text("your list is empty")).first.wait_for()


@pytest.mark.browser
def test_ui_add_mark_clear_through_api(ui, api):
    page, name = ui.page, unique("Apples")
    home(page)
    page.get_by_label(text("^\\s*item")).fill(name)
    page.get_by_label(text("^\\s*quantity")).fill("3")
    response = expect_call(page, "POST", "/api/items", lambda: page.get_by_role("button", name=text("add item")).click())
    assert response.status == 201
    row = page.get_by_role("listitem").filter(has_text=name)
    row.wait_for()
    stored = find(api.get("/api/items").json(), name=name, quantity=3)
    assert len(stored) == 1, "The item added in the page is not stored by the API"
    marked = expect_call(page, "PATCH", ITEM_PATH, lambda: row.get_by_role("checkbox").click())
    assert marked.ok and marked.request.post_data_json == {"purchased": True}
    assert find(api.get("/api/items").json(), id=stored[0]["id"], purchased=True)
    cleared = expect_call(
        page, "POST", "/api/items/clear-purchased", lambda: page.get_by_role("button", name=text("clear purchased")).click()
    )
    assert cleared.status == 200
    page.get_by_role("listitem").filter(has_text=name).wait_for(state="detached")
    assert not find(api.get("/api/items").json(), id=stored[0]["id"])
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_items_survive_reload(ui, api):
    name = unique("Rice")
    add(api, name, 5)
    page = ui.page
    home(page)
    page.get_by_role("listitem").filter(has_text=name).wait_for()
    page.reload()
    page.get_by_role("listitem").filter(has_text=name).wait_for()


@pytest.mark.browser
def test_ui_fits_narrow_viewport(narrow_ui):
    page = narrow_ui.page
    home(page)
    assert_fits_viewport(
        page, page.get_by_label(text("^\\s*item")), page.get_by_label(text("^\\s*quantity")),
        page.get_by_role("button", name=text("add item")),
    )
