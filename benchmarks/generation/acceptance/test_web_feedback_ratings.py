"""Acceptance tests for spec web-feedback-ratings (hand-written from the spec, before any generation)."""

import re

import pytest

from support import assert_fits_viewport, expect_call, expect_status, find, home, json_of, set_field, text, unique

SPEC_ID = "web-feedback-ratings"


def stats(api):
    return json_of(expect_status(api.get("/api/feedback/stats"), 200), dict)


def test_api_stats_start_empty(api):
    assert stats(api) == {"count": 0, "average": None}
    assert json_of(expect_status(api.get("/api/feedback"), 200), list) == []


def test_api_submit_list_and_average(api):
    first = json_of(expect_status(api.post("/api/feedback", json={"rating": 4, "comment": "Good"}), 201), dict)
    second = json_of(expect_status(api.post("/api/feedback", json={"rating": 5}), 201), dict)
    third = json_of(expect_status(api.post("/api/feedback", json={"rating": 2, "comment": ""}), 201), dict)
    assert isinstance(first["id"], int) and first["rating"] == 4 and first["comment"] == "Good"
    assert second["comment"] == "" and third["rating"] == 2
    assert find(json_of(api.get("/api/feedback"), list), id=second["id"], rating=5)
    assert stats(api) == {"count": 3, "average": pytest.approx(3.7)}


@pytest.mark.parametrize(
    "body", [{"rating": 0}, {"rating": 6}, {"rating": 3.5}, {"rating": "five"}, {}, {"rating": 3, "comment": "c" * 501}],
)
def test_api_rejects_invalid_feedback(api, body):
    before = stats(api)["count"]
    expect_status(api.post("/api/feedback", json=body), 422)
    assert stats(api)["count"] == before


def test_api_accepts_comment_limit(api):
    assert json_of(expect_status(api.post("/api/feedback", json={"rating": 1, "comment": "c" * 500}), 201), dict)["rating"] == 1


@pytest.mark.browser
def test_ui_shows_no_ratings_yet(ui):
    page = ui.page
    home(page)
    page.get_by_text(text("no ratings yet")).first.wait_for()


@pytest.mark.browser
def test_ui_submit_updates_average(ui, api):
    page, comment = ui.page, unique("Lovely")
    home(page)
    set_field(page.get_by_label(text("^\\s*rating")), "4")
    page.get_by_label(text("^\\s*comment")).fill(comment)
    response = expect_call(page, "POST", "/api/feedback", lambda: page.get_by_role("button", name=text("submit feedback")).click())
    assert response.status == 201 and response.request.post_data_json["rating"] in (4, "4")
    assert find(api.get("/api/feedback").json(), comment=comment, rating=4)
    average = stats(api)["average"]
    page.get_by_text(re.compile(r"average rating:?\s*" + re.escape(f"{average:.1f}"), re.I)).first.wait_for()
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_fits_narrow_viewport(narrow_ui):
    page = narrow_ui.page
    home(page)
    assert_fits_viewport(
        page, page.get_by_label(text("^\\s*rating")), page.get_by_label(text("^\\s*comment")),
        page.get_by_role("button", name=text("submit feedback")),
    )
