"""Acceptance tests for spec web-task-board (hand-written from the spec, before any generation)."""

import pytest

from support import assert_fits_viewport, expect_call, expect_status, find, home, json_of, text, unique

SPEC_ID = "web-task-board"
TASK_PATH = r"/api/tasks/\d+"


def create(api, title):
    return json_of(expect_status(api.post("/api/tasks", json={"title": title}), 201), dict)


# ---- API (runtime stage; tests run in file order against one fresh app) ----


def test_api_starts_empty(api):
    assert json_of(expect_status(api.get("/api/tasks"), 200), list) == []


def test_api_create_returns_task_and_lists_it(api):
    title = unique("Write report")
    task = create(api, title)
    assert isinstance(task.get("id"), int) and task["title"] == title and task["done"] is False
    assert find(json_of(api.get("/api/tasks"), list), id=task["id"], title=title, done=False)


def test_api_title_is_trimmed(api):
    title = unique("Padded")
    assert create(api, "  " + title + "  ")["title"] == title


@pytest.mark.parametrize("body", [{}, {"title": ""}, {"title": "   "}, {"title": "x" * 121}, {"title": None}])
def test_api_rejects_invalid_title(api, body):
    before = len(json_of(api.get("/api/tasks"), list))
    expect_status(api.post("/api/tasks", json=body), 422)
    assert len(json_of(api.get("/api/tasks"), list)) == before


def test_api_accepts_120_character_title(api):
    assert create(api, "y" * 120)["title"] == "y" * 120


def test_api_patch_sets_done_both_ways(api):
    task = create(api, unique("Toggle"))
    done = json_of(expect_status(api.patch(f"/api/tasks/{task['id']}", json={"done": True}), 200), dict)
    assert done["id"] == task["id"] and done["done"] is True and done["title"] == task["title"]
    undone = json_of(expect_status(api.patch(f"/api/tasks/{task['id']}", json={"done": False}), 200), dict)
    assert undone["done"] is False
    assert find(json_of(api.get("/api/tasks"), list), id=task["id"], done=False)


def test_api_patch_rejects_non_boolean_done(api):
    task = create(api, unique("Strict"))
    expect_status(api.patch(f"/api/tasks/{task['id']}", json={"done": "maybe"}), 422)
    expect_status(api.patch(f"/api/tasks/{task['id']}", json={}), 422)


def test_api_unknown_ids_return_404(api):
    expect_status(api.patch("/api/tasks/987654", json={"done": True}), 404)
    expect_status(api.delete("/api/tasks/987654"), 404)


def test_api_delete_removes_task(api):
    task = create(api, unique("Remove me"))
    response = expect_status(api.delete(f"/api/tasks/{task['id']}"), 204)
    assert not response.content
    assert not find(json_of(api.get("/api/tasks"), list), id=task["id"])
    expect_status(api.delete(f"/api/tasks/{task['id']}"), 404)


# ---- Browser (browser stage; fresh app, so the first test sees no tasks) ----


@pytest.mark.browser
def test_ui_shows_empty_state(ui):
    home(ui.page)
    ui.page.get_by_text(text("no tasks yet")).first.wait_for()


@pytest.mark.browser
def test_ui_add_complete_delete_through_api(ui, api):
    page, title = ui.page, unique("Buy milk")
    home(page)
    page.get_by_label(text("task title")).fill(title)
    created = expect_call(page, "POST", "/api/tasks", lambda: page.get_by_role("button", name=text("add task")).click())
    assert created.status == 201 and created.request.post_data_json["title"].strip() == title
    item = page.get_by_role("listitem").filter(has_text=title)
    item.wait_for()
    stored = find(api.get("/api/tasks").json(), title=title)
    assert len(stored) == 1, "The task added in the page is not stored by the API"

    toggled = expect_call(page, "PATCH", TASK_PATH, lambda: item.get_by_role("checkbox").click())
    assert toggled.ok and toggled.request.post_data_json == {"done": True}
    assert find(api.get("/api/tasks").json(), id=stored[0]["id"], done=True)

    deleted = expect_call(page, "DELETE", TASK_PATH, lambda: item.get_by_role("button", name=text("delete")).click())
    assert deleted.status == 204 and deleted.url.endswith(f"/api/tasks/{stored[0]['id']}")
    page.get_by_role("listitem").filter(has_text=title).wait_for(state="detached")
    assert not find(api.get("/api/tasks").json(), title=title)
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_reload_shows_tasks_from_api(ui, api):
    title = unique("Created elsewhere")
    create(api, title)
    page = ui.page
    with page.expect_response(lambda r: r.request.method == "GET" and r.url.split("?")[0].endswith("/api/tasks")):
        home(page)
    page.get_by_role("listitem").filter(has_text=title).wait_for()
    page.reload()
    page.get_by_role("listitem").filter(has_text=title).wait_for()


@pytest.mark.browser
def test_ui_fits_narrow_viewport(narrow_ui):
    page = narrow_ui.page
    home(page)
    assert_fits_viewport(page, page.get_by_label(text("task title")), page.get_by_role("button", name=text("add task")))
