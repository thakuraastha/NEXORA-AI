"""Acceptance tests for spec web-expense-tracker (hand-written from the spec, before any generation)."""

import re

import pytest

from support import assert_fits_viewport, expect_call, expect_status, find, home, json_of, text, unique

SPEC_ID = "web-expense-tracker"
EXPENSE_PATH = r"/api/expenses/\d+"


def add(api, description, amount):
    body = {"description": description, "amount": amount}
    return json_of(expect_status(api.post("/api/expenses", json=body), 201), dict)


def summary(api):
    return json_of(expect_status(api.get("/api/expenses/summary"), 200), dict)


def test_api_summary_starts_at_zero(api):
    assert summary(api) == {"count": 0, "total": 0}
    assert json_of(expect_status(api.get("/api/expenses"), 200), list) == []


def test_api_add_list_and_summary(api):
    before = summary(api)
    first = add(api, unique("Lunch"), 12.5)
    second = add(api, unique("Bus"), 2.25)
    assert isinstance(first["id"], int) and first["amount"] == pytest.approx(12.5)
    assert find(json_of(api.get("/api/expenses"), list), id=second["id"], description=second["description"])
    after = summary(api)
    assert after["count"] == before["count"] + 2
    assert after["total"] == pytest.approx(before["total"] + 14.75)


@pytest.mark.parametrize(
    "body",
    [{"description": "Zero", "amount": 0}, {"description": "Negative", "amount": -1}, {"description": "Huge", "amount": 1000000.01},
     {"description": "", "amount": 1}, {"description": "d" * 101, "amount": 1}, {"description": "Text", "amount": "ten"},
     {"amount": 3}, {"description": "No amount"}],
)
def test_api_rejects_invalid_expenses(api, body):
    before = summary(api)["count"]
    expect_status(api.post("/api/expenses", json=body), 422)
    assert summary(api)["count"] == before


def test_api_accepts_upper_limit(api):
    expense = add(api, unique("Car"), 1000000)
    expect_status(api.delete(f"/api/expenses/{expense['id']}"), 204)


def test_api_delete_updates_summary(api):
    expense = add(api, unique("Coffee"), 3.4)
    before = summary(api)
    response = expect_status(api.delete(f"/api/expenses/{expense['id']}"), 204)
    assert not response.content
    after = summary(api)
    assert after["count"] == before["count"] - 1 and after["total"] == pytest.approx(before["total"] - 3.4)
    expect_status(api.delete(f"/api/expenses/{expense['id']}"), 404)


def test_api_unknown_id_returns_404(api):
    expect_status(api.delete("/api/expenses/123123"), 404)


def shown_total(page, total):
    page.get_by_text(re.compile(r"total:?\s*\$?\s*" + re.escape(f"{total:.2f}"), re.I)).first.wait_for()


@pytest.mark.browser
def test_ui_add_updates_total_from_api(ui, api):
    page, description = ui.page, unique("Groceries")
    home(page)
    page.get_by_label(text("^\\s*description")).fill(description)
    page.get_by_label(text("^\\s*amount")).fill("12.50")
    response = expect_call(page, "POST", "/api/expenses", lambda: page.get_by_role("button", name=text("add expense")).click())
    assert response.status == 201 and response.request.post_data_json["amount"] == pytest.approx(12.5)
    page.get_by_role("listitem").filter(has_text=description).wait_for()
    shown_total(page, summary(api)["total"])
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_rejects_zero_amount(ui, api):
    page, description = ui.page, unique("Nothing")
    home(page)
    before = summary(api)["count"]
    page.get_by_label(text("^\\s*description")).fill(description)
    page.get_by_label(text("^\\s*amount")).fill("0")
    page.get_by_role("button", name=text("add expense")).click()
    page.get_by_text(text("invalid|error")).first.wait_for()
    assert summary(api)["count"] == before


@pytest.mark.browser
def test_ui_delete_through_api(ui, api):
    expense = add(api, unique("Taxi"), 7.0)
    page = ui.page
    home(page)
    item = page.get_by_role("listitem").filter(has_text=expense["description"])
    response = expect_call(page, "DELETE", EXPENSE_PATH, lambda: item.get_by_role("button", name=text("delete")).click())
    assert response.status == 204 and response.url.endswith(f"/api/expenses/{expense['id']}")
    item.wait_for(state="detached")
    shown_total(page, summary(api)["total"])


@pytest.mark.browser
def test_ui_fits_narrow_viewport(narrow_ui):
    page = narrow_ui.page
    home(page)
    assert_fits_viewport(
        page, page.get_by_label(text("^\\s*description")), page.get_by_label(text("^\\s*amount")),
        page.get_by_role("button", name=text("add expense")),
    )
