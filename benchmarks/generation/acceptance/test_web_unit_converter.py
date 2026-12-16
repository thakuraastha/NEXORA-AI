"""Acceptance tests for spec web-unit-converter (hand-written from the spec, before any generation)."""

import pytest

from support import assert_fits_viewport, expect_call, expect_status, home, json_of, query_of, set_field, text

SPEC_ID = "web-unit-converter"


def convert(api, value, from_unit, to_unit):
    return api.get("/api/convert", params={"value": value, "from_unit": from_unit, "to_unit": to_unit})


@pytest.mark.parametrize(
    "value, from_unit, to_unit, result",
    [(10, "km", "mi", 6.214), (1, "mi", "km", 1.609), (5, "kg", "lb", 11.023), (2.5, "lb", "kg", 1.134),
     (3, "km", "km", 3.0), (0, "kg", "lb", 0.0)],
)
def test_api_converts_with_three_decimals(api, value, from_unit, to_unit, result):
    body = json_of(expect_status(convert(api, value, from_unit, to_unit), 200), dict)
    assert body["result"] == pytest.approx(result, abs=1e-9), body
    assert body["from_unit"] == from_unit and body["to_unit"] == to_unit and body["value"] == pytest.approx(value)


@pytest.mark.parametrize(
    "params",
    [{"value": 1, "from_unit": "km", "to_unit": "kg"}, {"value": 1, "from_unit": "lb", "to_unit": "mi"},
     {"value": 1, "from_unit": "m", "to_unit": "km"}, {"value": "ten", "from_unit": "km", "to_unit": "mi"},
     {"from_unit": "km", "to_unit": "mi"}, {"value": 1, "to_unit": "mi"}],
)
def test_api_rejects_invalid_conversions(api, params):
    expect_status(api.get("/api/convert", params=params), 422)


@pytest.mark.browser
def test_ui_converts_through_api(ui):
    page = ui.page
    home(page)
    set_field(page.get_by_label(text("^\\s*value")), "10")
    set_field(page.get_by_label(text("^\\s*from")), "km")
    set_field(page.get_by_label(text("^\\s*to")), "mi")
    response = expect_call(page, "GET", "/api/convert", lambda: page.get_by_role("button", name=text("convert")).click())
    assert response.status == 200
    query = query_of(response)
    assert query.get("from_unit") == "km" and query.get("to_unit") == "mi" and float(query.get("value", "nan")) == 10
    page.get_by_text(text("result:?\\s*6\\.214")).first.wait_for()
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_shows_api_rejection(ui):
    page = ui.page
    home(page)
    set_field(page.get_by_label(text("^\\s*value")), "4")
    set_field(page.get_by_label(text("^\\s*from")), "km")
    set_field(page.get_by_label(text("^\\s*to")), "kg")
    response = expect_call(page, "GET", "/api/convert", lambda: page.get_by_role("button", name=text("convert")).click())
    assert response.status == 422
    page.get_by_text(text("cannot|invalid|error")).first.wait_for()


@pytest.mark.browser
def test_ui_fits_narrow_viewport(narrow_ui):
    page = narrow_ui.page
    home(page)
    assert_fits_viewport(
        page, page.get_by_label(text("^\\s*value")), page.get_by_label(text("^\\s*from")),
        page.get_by_label(text("^\\s*to")), page.get_by_role("button", name=text("convert")),
    )
