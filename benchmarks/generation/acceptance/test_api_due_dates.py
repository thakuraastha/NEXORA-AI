"""Acceptance tests for spec api-due-dates (hand-written from the spec, before any generation)."""

import pytest

from support import expect_status, find, json_of, unique

SPEC_ID = "api-due-dates"


def create(api, due, title=None):
    body = {"title": title or unique("Task"), "due": due}
    return json_of(expect_status(api.post("/tasks", json=body), 201), dict)


def overdue(api, today):
    return json_of(expect_status(api.get("/tasks/overdue", params={"today": today}), 200), list)


def test_starts_empty(api):
    assert json_of(expect_status(api.get("/tasks"), 200), list) == []
    assert overdue(api, "2030-01-01") == []


def test_create_returns_date_string(api):
    task = create(api, "2026-01-15")
    assert isinstance(task["id"], int) and task["due"] == "2026-01-15" and task["done"] is False
    assert find(json_of(api.get("/tasks"), list), id=task["id"], due="2026-01-15")


def test_overdue_excludes_future_today_and_done_and_is_ordered(api):
    late = create(api, "1999-03-01")
    later = create(api, "1999-01-01")
    today = create(api, "1999-06-01")
    future = create(api, "1999-12-31")
    finished = create(api, "1998-05-05")
    completed = json_of(expect_status(api.post(f"/tasks/{finished['id']}/complete"), 200), dict)
    assert completed["done"] is True and completed["id"] == finished["id"]
    ids = [task["id"] for task in overdue(api, "1999-06-01") if task["due"].startswith(("1998", "1999"))]
    assert ids == [later["id"], late["id"]]
    assert today["id"] not in ids and future["id"] not in ids


def test_overdue_rows_have_the_full_shape(api):
    task = create(api, "1990-01-01")
    row = find(overdue(api, "1990-01-02"), id=task["id"])
    assert row == [{"id": task["id"], "title": task["title"], "due": "1990-01-01", "done": False}]


@pytest.mark.parametrize("due", ["2026-02-30", "2026-13-01", "15-01-2026", "2026/01/15", "tomorrow", ""])
def test_rejects_invalid_due_dates(api, due):
    expect_status(api.post("/tasks", json={"title": "Bad", "due": due}), 422)


def test_rejects_invalid_title(api):
    expect_status(api.post("/tasks", json={"title": "", "due": "2026-01-01"}), 422)
    expect_status(api.post("/tasks", json={"title": "t" * 201, "due": "2026-01-01"}), 422)


@pytest.mark.parametrize("params", [{}, {"today": "2026-02-30"}, {"today": "soon"}])
def test_overdue_rejects_invalid_today(api, params):
    expect_status(api.get("/tasks/overdue", params=params), 422)


def test_complete_unknown_id_returns_404(api):
    expect_status(api.post("/tasks/252525/complete"), 404)
