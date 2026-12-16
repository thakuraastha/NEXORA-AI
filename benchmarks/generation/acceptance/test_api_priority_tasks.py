"""Acceptance tests for spec api-priority-tasks (hand-written from the spec, before any generation)."""

import pytest

from support import expect_status, find, json_of, unique

SPEC_ID = "api-priority-tasks"


def create(api, **fields):
    body = {"title": unique("Task"), **fields}
    return json_of(expect_status(api.post("/tasks", json=body), 201), dict)


def listing(api, **params):
    return json_of(expect_status(api.get("/tasks", params=params), 200), list)


def test_starts_empty(api):
    assert listing(api) == []


def test_create_defaults(api):
    task = create(api)
    assert isinstance(task["id"], int) and task["priority"] == "medium" and task["done"] is False


@pytest.mark.parametrize("priority", ["low", "medium", "high"])
def test_create_each_priority(api, priority):
    assert create(api, priority=priority)["priority"] == priority


@pytest.mark.parametrize("body", [{"title": ""}, {"title": "t" * 201}, {"title": "x", "priority": "urgent"}, {}, {"priority": "low"}])
def test_create_rejects_invalid(api, body):
    expect_status(api.post("/tasks", json=body), 422)


def test_filters_by_priority_and_done(api):
    high_open = create(api, priority="high")
    high_done = create(api, priority="high")
    low_open = create(api, priority="low")
    expect_status(api.patch(f"/tasks/{high_done['id']}", json={"done": True}), 200)
    high = listing(api, priority="high")
    assert find(high, id=high_open["id"]) and find(high, id=high_done["id"]) and not find(high, id=low_open["id"])
    assert all(task["priority"] == "high" for task in high)
    open_high = listing(api, priority="high", done="false")
    assert find(open_high, id=high_open["id"]) and not find(open_high, id=high_done["id"])
    assert all(task["done"] is False and task["priority"] == "high" for task in open_high)
    finished = listing(api, done="true")
    assert find(finished, id=high_done["id"]) and all(task["done"] is True for task in finished)
    assert len(listing(api)) >= 3


def test_filter_rejects_unknown_priority(api):
    expect_status(api.get("/tasks", params={"priority": "urgent"}), 422)


def test_patch_changes_only_given_fields(api):
    task = create(api, priority="low")
    renamed = json_of(expect_status(api.patch(f"/tasks/{task['id']}", json={"title": "Renamed"}), 200), dict)
    assert renamed == {**task, "title": "Renamed"}
    raised = json_of(expect_status(api.patch(f"/tasks/{task['id']}", json={"priority": "high"}), 200), dict)
    assert raised == {**task, "title": "Renamed", "priority": "high"}


def test_patch_rejects_invalid_values(api):
    task = create(api)
    expect_status(api.patch(f"/tasks/{task['id']}", json={"priority": "urgent"}), 422)
    expect_status(api.patch(f"/tasks/{task['id']}", json={"title": ""}), 422)
    assert find(listing(api), id=task["id"], title=task["title"], priority="medium")


def test_unknown_ids_return_404(api):
    expect_status(api.patch("/tasks/555555", json={"done": True}), 404)
    expect_status(api.delete("/tasks/555555"), 404)


def test_delete(api):
    task = create(api)
    expect_status(api.delete(f"/tasks/{task['id']}"), 204)
    assert not find(listing(api), id=task["id"])
    expect_status(api.delete(f"/tasks/{task['id']}"), 404)
