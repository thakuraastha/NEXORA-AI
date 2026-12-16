"""Acceptance tests for spec web-recipe-browser (hand-written from the spec, before any generation)."""

import pytest

from support import BASE_URL, assert_fits_viewport, expect_call, expect_status, find, home, json_of, text, unique

SPEC_ID = "web-recipe-browser"


def add(api, name, ingredients=("flour", "milk")):
    body = {"name": name, "ingredients": list(ingredients)}
    return json_of(expect_status(api.post("/api/recipes", json=body), 201), dict)


def test_api_starts_empty(api):
    assert json_of(expect_status(api.get("/api/recipes"), 200), list) == []


def test_api_add_read_list(api):
    name = unique("Pancakes")
    recipe = add(api, name, ["flour", "milk", "egg"])
    assert isinstance(recipe["id"], int) and recipe["name"] == name and recipe["ingredients"] == ["flour", "milk", "egg"]
    assert json_of(expect_status(api.get(f"/api/recipes/{recipe['id']}"), 200), dict) == recipe
    assert find(json_of(api.get("/api/recipes"), list), id=recipe["id"])


@pytest.mark.parametrize(
    "body",
    [{"name": "", "ingredients": ["a"]}, {"name": "n" * 101, "ingredients": ["a"]}, {"name": "Toast", "ingredients": []},
     {"name": "Toast", "ingredients": [""]}, {"name": "Toast", "ingredients": ["x"] * 31}, {"name": "Toast"},
     {"name": "Toast", "ingredients": "bread"}],
)
def test_api_rejects_invalid_recipes(api, body):
    expect_status(api.post("/api/recipes", json=body), 422)


def test_api_unknown_id_returns_404(api):
    expect_status(api.get("/api/recipes/313131"), 404)


@pytest.mark.browser
def test_ui_empty_state(ui):
    page = ui.page
    with page.expect_response(lambda r: r.request.method == "GET" and r.url.split("?")[0].endswith("/api/recipes")):
        home(page)
    page.get_by_text(text("no recipes yet")).first.wait_for()


@pytest.mark.browser
def test_ui_navigates_to_detail_and_back(ui, api):
    name = unique("Soup")
    recipe = add(api, name, ["leek", "potato"])
    page = ui.page
    home(page)
    link = page.get_by_role("link", name=name)
    response = expect_call(page, "GET", rf"/api/recipes/{recipe['id']}", lambda: link.click())
    assert response.status == 200
    page.wait_for_url(f"**/#/recipes/{recipe['id']}")
    page.get_by_role("heading", name=name).wait_for()
    for ingredient in ["leek", "potato"]:
        page.get_by_role("listitem").filter(has_text=ingredient).first.wait_for()
    page.get_by_role("link", name=text("back to recipes")).click()
    page.get_by_role("link", name=name).wait_for()
    assert "#/recipes/" not in page.url
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_direct_link_to_detail(ui, api):
    name = unique("Stew")
    recipe = add(api, name, ["beans"])
    page = ui.page
    page.goto(f"{BASE_URL}/#/recipes/{recipe['id']}")
    page.get_by_role("heading", name=name).wait_for()


@pytest.mark.browser
def test_ui_unknown_recipe(ui):
    page = ui.page
    response = expect_call(page, "GET", r"/api/recipes/9898989", lambda: page.goto(f"{BASE_URL}/#/recipes/9898989"))
    assert response.status == 404
    page.get_by_text(text("recipe not found")).first.wait_for()


@pytest.mark.browser
def test_ui_detail_fits_narrow_viewport(narrow_ui, api):
    recipe = add(api, unique("Salad"), ["lettuce", "tomato", "a rather long ingredient description to wrap"])
    page = narrow_ui.page
    page.goto(f"{BASE_URL}/#/recipes/{recipe['id']}")
    heading = page.get_by_role("heading", name=recipe["name"])
    heading.wait_for()
    assert_fits_viewport(page, heading, page.get_by_role("link", name=text("back to recipes")))
