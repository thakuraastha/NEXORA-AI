"""Acceptance tests for spec web-contact-form (hand-written from the spec, before any generation)."""

import pytest

from support import assert_fits_viewport, expect_call, expect_status, find, home, json_of, text, unique

SPEC_ID = "web-contact-form"
VALID = {"name": "Ada Lovelace", "email": "ada@example.com", "message": "Hello there"}


def send(api, **fields):
    return api.post("/api/messages", json={**VALID, **fields})


def test_api_send_read_and_list(api):
    body = unique("Question")
    message = json_of(expect_status(send(api, message=body), 201), dict)
    assert isinstance(message["id"], int)
    assert {key: message[key] for key in VALID} == {**VALID, "message": body}
    assert json_of(expect_status(api.get(f"/api/messages/{message['id']}"), 200), dict) == message
    assert find(json_of(expect_status(api.get("/api/messages"), 200), list), id=message["id"], message=body)


@pytest.mark.parametrize("email", ["not-an-email", "a@b", "@example.com", "ada@", "a da@example.com", "ada@@example.com", ""])
def test_api_rejects_invalid_email(api, email):
    expect_status(send(api, email=email), 422)


@pytest.mark.parametrize(
    "change", [{"name": ""}, {"name": "n" * 81}, {"message": ""}, {"message": "m" * 1001}],
)
def test_api_rejects_invalid_name_or_message(api, change):
    expect_status(send(api, **change), 422)


@pytest.mark.parametrize("missing", ["name", "email", "message"])
def test_api_requires_every_field(api, missing):
    body = dict(VALID)
    body.pop(missing)
    expect_status(api.post("/api/messages", json=body), 422)


def test_api_invalid_input_is_not_stored(api):
    before = len(json_of(api.get("/api/messages"), list))
    expect_status(send(api, email="broken"), 422)
    assert len(json_of(api.get("/api/messages"), list)) == before


def test_api_accepts_limits(api):
    assert json_of(expect_status(send(api, name="n" * 80, message="m" * 1000), 201), dict)["name"] == "n" * 80


def test_api_unknown_id_returns_404(api):
    expect_status(api.get("/api/messages/777777"), 404)


def fill(page, name, email, message):
    page.get_by_label(text("^\\s*name")).fill(name)
    page.get_by_label(text("^\\s*email")).fill(email)
    page.get_by_label(text("^\\s*message")).fill(message)


@pytest.mark.browser
def test_ui_sends_through_api(ui, api):
    page, body = ui.page, unique("Sent from the page")
    home(page)
    fill(page, "Grace Hopper", "grace@example.com", body)
    response = expect_call(page, "POST", "/api/messages", lambda: page.get_by_role("button", name=text("send message")).click())
    assert response.status == 201
    assert response.request.post_data_json == {"name": "Grace Hopper", "email": "grace@example.com", "message": body}
    page.get_by_text(text("message sent")).first.wait_for()
    assert find(api.get("/api/messages").json(), message=body), "The message sent from the page is not stored"
    assert not ui.page_errors and not ui.external_requests


@pytest.mark.browser
def test_ui_invalid_email_shows_error_and_stores_nothing(ui, api):
    page, body = ui.page, unique("Should not be stored")
    home(page)
    fill(page, "Grace Hopper", "not-an-email", body)
    page.get_by_role("button", name=text("send message")).click()
    page.get_by_text(text("invalid|error")).first.wait_for()
    assert not page.get_by_text(text("message sent")).is_visible()
    assert not find(api.get("/api/messages").json(), message=body)


@pytest.mark.browser
def test_ui_fits_narrow_viewport(narrow_ui):
    page = narrow_ui.page
    home(page)
    assert_fits_viewport(
        page, page.get_by_label(text("^\\s*name")), page.get_by_label(text("^\\s*email")),
        page.get_by_label(text("^\\s*message")), page.get_by_role("button", name=text("send message")),
    )
