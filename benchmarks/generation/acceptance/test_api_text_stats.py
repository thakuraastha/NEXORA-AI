"""Acceptance tests for spec api-text-stats (hand-written from the spec, before any generation)."""

import pytest

from support import expect_status, json_of

SPEC_ID = "api-text-stats"


def stats(api, text):
    return json_of(expect_status(api.post("/text/stats", json={"text": text}), 200), dict)


def test_counts_example(api):
    assert stats(api, "The cat. The dog!\nthe end") == {"characters": 25, "words": 6, "lines": 2, "top_word": "the"}


def test_single_word(api):
    assert stats(api, "Hello") == {"characters": 5, "words": 1, "lines": 1, "top_word": "hello"}


def test_punctuation_is_stripped_and_case_ignored(api):
    body = stats(api, "Yes! yes? YES; no: no.")
    assert body["top_word"] == "yes" and body["words"] == 5


def test_ties_go_to_alphabetically_first(api):
    assert stats(api, "pear apple pear apple")["top_word"] == "apple"


def test_lines_count_newlines_plus_one(api):
    body = stats(api, "a\nb\n\nc")
    assert body["lines"] == 4 and body["words"] == 3 and body["characters"] == 6


def test_maximum_length_is_accepted(api):
    text = ("word " * 2000)[:10000]
    body = stats(api, text)
    assert body["characters"] == 10000 and body["top_word"] == "word"


@pytest.mark.parametrize("body", [{}, {"text": ""}, {"text": "   \n  "}, {"text": "x" * 10001}, {"text": "?! ..."}])
def test_rejects_invalid_text(api, body):
    expect_status(api.post("/text/stats", json=body), 422)
