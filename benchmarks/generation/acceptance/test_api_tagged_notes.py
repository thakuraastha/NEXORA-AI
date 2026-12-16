"""Acceptance tests for spec api-tagged-notes (hand-written from the spec, before any generation)."""

import uuid

import pytest

from support import expect_status, find, json_of, unique

SPEC_ID = "api-tagged-notes"


def word():
    return "".join(chr(97 + int(c, 16) % 26) for c in uuid.uuid4().hex[:10])


def create(api, **fields):
    body = {"title": unique("Note"), **fields}
    return json_of(expect_status(api.post("/notes", json=body), 201), dict)


def test_create_defaults_and_read(api):
    note = create(api)
    assert isinstance(note["id"], int) and note["body"] == "" and note["tags"] == []
    assert json_of(expect_status(api.get(f"/notes/{note['id']}"), 200), dict) == note


def test_filter_by_tag(api):
    mine = word()
    tagged = create(api, body="x", tags=[mine, "work"])
    untagged = create(api, tags=["work"])
    only = json_of(expect_status(api.get("/notes", params={"tag": mine}), 200), list)
    assert [n["id"] for n in only] == [tagged["id"]]
    everything = json_of(expect_status(api.get("/notes"), 200), list)
    assert find(everything, id=untagged["id"]) and find(everything, id=tagged["id"])


def test_put_replaces_note(api):
    note = create(api, body="draft", tags=["one", "two"])
    replaced = json_of(expect_status(api.put(f"/notes/{note['id']}", json={"title": "Final", "body": "done", "tags": ["three"]}), 200), dict)
    assert replaced == {"id": note["id"], "title": "Final", "body": "done", "tags": ["three"]}
    assert json_of(api.get(f"/notes/{note['id']}"), dict) == replaced


def test_put_defaults_like_create(api):
    note = create(api, body="text", tags=["one"])
    replaced = json_of(expect_status(api.put(f"/notes/{note['id']}", json={"title": "Bare"}), 200), dict)
    assert replaced == {"id": note["id"], "title": "Bare", "body": "", "tags": []}


@pytest.mark.parametrize(
    "change",
    [{"title": ""}, {"title": "t" * 201}, {"body": "b" * 5001}, {"tags": ["WORK"]}, {"tags": ["two words"]},
     {"tags": ["a", "a"]}, {"tags": ["a", "b", "c", "d", "e", "f"]}, {"tags": ["x" * 21]}, {"tags": [""]}, {"tags": ["v2"]}],
)
def test_rejects_invalid_notes(api, change):
    expect_status(api.post("/notes", json={"title": "Valid", **change}), 422)


def test_put_validates_and_keeps_note(api):
    note = create(api, tags=["keep"])
    expect_status(api.put(f"/notes/{note['id']}", json={"title": "", "tags": []}), 422)
    assert json_of(api.get(f"/notes/{note['id']}"), dict) == note


def test_unknown_ids_return_404(api):
    expect_status(api.get("/notes/181818"), 404)
    expect_status(api.put("/notes/181818", json={"title": "X"}), 404)
    expect_status(api.delete("/notes/181818"), 404)


def test_delete(api):
    note = create(api)
    expect_status(api.delete(f"/notes/{note['id']}"), 204)
    expect_status(api.get(f"/notes/{note['id']}"), 404)
