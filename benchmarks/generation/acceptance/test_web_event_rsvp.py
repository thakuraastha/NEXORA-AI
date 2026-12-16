"""Acceptance tests for spec web-event-rsvp (hand-written from the spec, before any generation)."""

import pytest

from support import assert_fits_viewport, expect_call, expect_status, find, home, json_of, set_field, text, unique

SPEC_ID = "web-event-rsvp"
RSVP_PATH = r"/api/events/\d+/rsvps"


def create(api, title, capacity):
    return json_of(expect_status(api.post("/api/events", json={"title": title, "capacity": capacity}), 201), dict)


def test_api_create_and_list(api):
    event = create(api, unique("Meetup"), 3)
    assert isinstance(event["id"], int) and event["capacity"] == 3 and event["attendees"] == []
    assert find(json_of(expect_status(api.get("/api/events"), 200), list), id=event["id"])


def test_api_rsvp_counts_down_then_full(api):
    event = create(api, unique("Workshop"), 2)
    first = json_of(expect_status(api.post(f"/api/events/{event['id']}/rsvps", json={"name": "Ada"}), 201), dict)
    assert first == {"event_id": event["id"], "name": "Ada", "remaining": 1}
    second = json_of(expect_status(api.post(f"/api/events/{event['id']}/rsvps", json={"name": "Grace"}), 201), dict)
    assert second["remaining"] == 0
    expect_status(api.post(f"/api/events/{event['id']}/rsvps", json={"name": "Linus"}), 409)
    listed = find(api.get("/api/events").json(), id=event["id"])[0]
    assert listed["attendees"] == ["Ada", "Grace"]


@pytest.mark.parametrize("body", [{"title": "", "capacity": 5}, {"title": "t" * 101, "capacity": 5}, {"title": "Big", "capacity": 0},
                                  {"title": "Big", "capacity": 501}, {"title": "No capacity"}])
def test_api_rejects_invalid_events(api, body):
    expect_status(api.post("/api/events", json=body), 422)


@pytest.mark.parametrize("body", [{"name": ""}, {"name": "n" * 81}, {}])
def test_api_rejects_invalid_rsvp(api, body):
    event = create(api, unique("Talk"), 10)
    expect_status(api.post(f"/api/events/{event['id']}/rsvps", json=body), 422)


def test_api_unknown_event_returns_404(api):
    expect_status(api.post("/api/events/868686/rsvps", json={"name": "Ada"}), 404)


def rsvp(page, title, name):
    set_field(page.get_by_label(text("^\\s*event")), title)
    page.get_by_label(text("your name")).fill(name)
    return expect_call(page, "POST", RSVP_PATH, lambda: page.get_by_role("button", name=text("^\\s*rsvp")).click())


@pytest.mark.browser
def test_ui_rsvp_through_api(ui, api):
    event = create(api, unique("Picnic"), 5)
    page, name = ui.page, unique("Guest")
    home(page)
    response = rsvp(page, event["title"], name)
    assert response.status == 201 and response.url.endswith(f"/api/events/{event['id']}/rsvps")
    page.get_by_text(text("you(’|')re registered")).first.wait_for()
    page.get_by_text(text("\\b4\\b")).first.wait_for()
    assert name in find(api.get("/api/events").json(), id=event["id"])[0]["attendees"]
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_full_event_message(ui, api):
    event = create(api, unique("Tiny"), 1)
    expect_status(api.post(f"/api/events/{event['id']}/rsvps", json={"name": "First"}), 201)
    page = ui.page
    home(page)
    response = rsvp(page, event["title"], unique("Late"))
    assert response.status == 409
    page.get_by_text(text("full")).first.wait_for()


@pytest.mark.browser
def test_ui_fits_narrow_viewport(narrow_ui, api):
    create(api, unique("Concert"), 50)
    page = narrow_ui.page
    home(page)
    assert_fits_viewport(
        page, page.get_by_label(text("^\\s*event")), page.get_by_label(text("your name")),
        page.get_by_role("button", name=text("^\\s*rsvp")),
    )
