"""Acceptance tests for spec web-product-filter (hand-written from the spec, before any generation)."""

import pytest

from support import assert_fits_viewport, expect_call, expect_status, find, home, json_of, query_of, set_field, text, unique

SPEC_ID = "web-product-filter"


def add(api, name, category, price=10.0):
    body = {"name": name, "category": category, "price": price}
    return json_of(expect_status(api.post("/api/products", json=body), 201), dict)


def listing(api, **params):
    return json_of(expect_status(api.get("/api/products", params=params), 200), list)


def test_api_add_read_list(api):
    product = add(api, unique("Router"), "hardware", 49.0)
    assert isinstance(product["id"], int) and product["category"] == "hardware" and product["price"] == pytest.approx(49.0)
    assert json_of(expect_status(api.get(f"/api/products/{product['id']}"), 200), dict) == product
    assert find(listing(api), id=product["id"])


def test_api_filters_by_category(api):
    software = add(api, unique("Editor"), "software")
    service = add(api, unique("Support"), "service", 0)
    only = listing(api, category="software")
    assert find(only, id=software["id"]) and not find(only, id=service["id"])
    assert all(item["category"] == "software" for item in only)
    assert find(listing(api), id=service["id"])


def test_api_rejects_unknown_category_filter(api):
    expect_status(api.get("/api/products", params={"category": "food"}), 422)


@pytest.mark.parametrize(
    "body",
    [{"name": "Thing", "category": "food", "price": 1}, {"name": "", "category": "hardware", "price": 1},
     {"name": "n" * 101, "category": "hardware", "price": 1}, {"name": "Cheap", "category": "hardware", "price": -0.01},
     {"name": "No price", "category": "service"}],
)
def test_api_rejects_invalid_products(api, body):
    expect_status(api.post("/api/products", json=body), 422)


def test_api_unknown_id_returns_404(api):
    expect_status(api.get("/api/products/565656"), 404)


@pytest.mark.browser
def test_ui_empty_category_message(ui, api):
    # Fresh app: nothing is in "service" until a test adds it.
    add(api, unique("Keyboard"), "hardware")
    page = ui.page
    home(page)
    response = expect_call(page, "GET", "/api/products", lambda: set_field(page.get_by_label(text("^\\s*category")), "service"))
    assert query_of(response).get("category") == "service"
    page.get_by_text(text("no products in this category")).first.wait_for()


@pytest.mark.browser
def test_ui_filter_and_all_use_api(ui, api):
    software, hardware = add(api, unique("Compiler"), "software"), add(api, unique("Mouse"), "hardware")
    page = ui.page
    home(page)
    select = page.get_by_label(text("^\\s*category"))
    response = expect_call(page, "GET", "/api/products", lambda: set_field(select, "software"))
    assert response.status == 200 and query_of(response).get("category") == "software"
    page.get_by_text(software["name"]).first.wait_for()
    assert not page.get_by_text(hardware["name"]).is_visible()
    response = expect_call(page, "GET", "/api/products", lambda: set_field(select, "All"))
    assert "category" not in query_of(response) or query_of(response)["category"] == ""
    page.get_by_text(hardware["name"]).first.wait_for()
    page.get_by_text(software["name"]).first.wait_for()
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_fits_narrow_viewport(narrow_ui):
    page = narrow_ui.page
    home(page)
    assert_fits_viewport(page, page.get_by_label(text("^\\s*category")))
