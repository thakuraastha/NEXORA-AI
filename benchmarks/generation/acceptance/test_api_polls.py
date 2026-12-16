"""Acceptance tests for spec api-polls (hand-written from the spec, before any generation)."""

import pytest

from support import expect_status, json_of, unique

SPEC_ID = "api-polls"


def create(api, options=("tea", "coffee", "water")):
    body = {"question": unique("Favourite drink?"), "options": list(options)}
    return json_of(expect_status(api.post("/polls", json=body), 201), dict)


def vote(api, poll_id, option_id, status=200):
    return expect_status(api.post(f"/polls/{poll_id}/votes", json={"option_id": option_id}), status)


def test_create_numbers_options_in_order(api):
    poll = create(api)
    assert isinstance(poll["id"], int)
    assert poll["options"] == [{"id": 1, "text": "tea", "votes": 0}, {"id": 2, "text": "coffee", "votes": 0},
                               {"id": 3, "text": "water", "votes": 0}]


def test_votes_and_results(api):
    poll = create(api)
    assert json_of(vote(api, poll["id"], 2), dict) == {"option_id": 2, "votes": 1}
    assert json_of(vote(api, poll["id"], 2), dict) == {"option_id": 2, "votes": 2}
    vote(api, poll["id"], 3)
    results = json_of(expect_status(api.get(f"/polls/{poll['id']}/results"), 200), dict)
    assert results["poll_id"] == poll["id"] and results["total_votes"] == 3
    assert [(o["id"], o["text"], o["votes"]) for o in results["options"]] == [(1, "tea", 0), (2, "coffee", 2), (3, "water", 1)]


def test_polls_are_independent(api):
    first, second = create(api, ["a", "b"]), create(api, ["c", "d"])
    vote(api, first["id"], 1)
    assert json_of(api.get(f"/polls/{second['id']}/results"), dict)["total_votes"] == 0


@pytest.mark.parametrize(
    "options", [["only"], [], ["a", "a"], ["a", "b", "c", "d", "e", "f", "g"], ["a", ""]],
)
def test_rejects_invalid_options(api, options):
    expect_status(api.post("/polls", json={"question": "Q?", "options": options}), 422)


def test_rejects_invalid_question(api):
    expect_status(api.post("/polls", json={"question": "", "options": ["a", "b"]}), 422)
    expect_status(api.post("/polls", json={"question": "q" * 201, "options": ["a", "b"]}), 422)


def test_accepts_six_options(api):
    assert len(create(api, ["a", "b", "c", "d", "e", "f"])["options"]) == 6


def test_unknown_option_is_422_and_unknown_poll_404(api):
    poll = create(api, ["x", "y"])
    vote(api, poll["id"], 3, 422)
    vote(api, poll["id"], 0, 422)
    assert json_of(api.get(f"/polls/{poll['id']}/results"), dict)["total_votes"] == 0
    vote(api, 616161, 1, 404)
    expect_status(api.get("/polls/616161/results"), 404)
