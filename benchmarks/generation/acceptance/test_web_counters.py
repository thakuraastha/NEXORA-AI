"""Acceptance tests for spec web-counters (hand-written from the spec, before any generation)."""

import uuid

import pytest

from support import assert_fits_viewport, expect_call, expect_status, find, home, json_of, text

SPEC_ID = "web-counters"


def name():
    # Letters only, so a digit in the list item can only be the counter's value.
    return "c-" + "".join(chr(97 + int(c, 16) % 26) for c in uuid.uuid4().hex[:10])


def create(api, counter):
    return json_of(expect_status(api.post("/api/counters", json={"name": counter}), 201), dict)


def step(api, counter, direction, status=200):
    return expect_status(api.post(f"/api/counters/{counter}/{direction}"), status)


def test_api_create_increment_decrement(api):
    counter = name()
    assert create(api, counter) == {"name": counter, "value": 0}
    assert json_of(step(api, counter, "increment"), dict) == {"name": counter, "value": 1}
    assert json_of(step(api, counter, "increment"), dict)["value"] == 2
    assert json_of(step(api, counter, "decrement"), dict)["value"] == 1
    assert find(json_of(expect_status(api.get("/api/counters"), 200), list), name=counter, value=1)


def test_api_decrement_stops_at_zero(api):
    counter = name()
    create(api, counter)
    assert json_of(step(api, counter, "decrement"), dict) == {"name": counter, "value": 0}


def test_api_duplicate_name_conflicts(api):
    counter = name()
    create(api, counter)
    expect_status(api.post("/api/counters", json={"name": counter}), 409)


@pytest.mark.parametrize("bad", ["", "Bad Name", "UPPER", "under_score", "x" * 41])
def test_api_rejects_invalid_names(api, bad):
    expect_status(api.post("/api/counters", json={"name": bad}), 422)


def test_api_unknown_counter_returns_404(api):
    step(api, "no-such-counter", "increment", 404)
    step(api, "no-such-counter", "decrement", 404)


@pytest.mark.browser
def test_ui_create_and_step_through_api(ui, api):
    page, counter = ui.page, name()
    home(page)
    page.get_by_label(text("counter name")).fill(counter)
    response = expect_call(page, "POST", "/api/counters", lambda: page.get_by_role("button", name=text("create counter")).click())
    assert response.status == 201 and response.request.post_data_json == {"name": counter}
    row = page.get_by_role("listitem").filter(has_text=counter)
    row.wait_for()
    response = expect_call(page, "POST", rf"/api/counters/{counter}/increment",
                           lambda: row.get_by_role("button", name=text("increment")).click())
    assert response.status == 200
    response = expect_call(page, "POST", rf"/api/counters/{counter}/increment",
                           lambda: row.get_by_role("button", name=text("increment")).click())
    assert response.json()["value"] == 2
    page.get_by_role("listitem").filter(has_text=counter).filter(has_text="2").wait_for()
    response = expect_call(page, "POST", rf"/api/counters/{counter}/decrement",
                           lambda: row.get_by_role("button", name=text("decrement")).click())
    assert response.json()["value"] == 1
    assert find(api.get("/api/counters").json(), name=counter, value=1)
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_value_survives_reload(ui, api):
    counter = name()
    create(api, counter)
    for _ in range(3):
        step(api, counter, "increment")
    page = ui.page
    home(page)
    page.get_by_role("listitem").filter(has_text=counter).filter(has_text="3").wait_for()
    page.reload()
    page.get_by_role("listitem").filter(has_text=counter).filter(has_text="3").wait_for()


@pytest.mark.browser
def test_ui_fits_narrow_viewport(narrow_ui):
    page = narrow_ui.page
    home(page)
    assert_fits_viewport(page, page.get_by_label(text("counter name")), page.get_by_role("button", name=text("create counter")))
