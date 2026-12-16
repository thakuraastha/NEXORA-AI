"""Acceptance tests for spec api-temperature (hand-written from the spec, before any generation)."""

import pytest

from support import expect_status, json_of

SPEC_ID = "api-temperature"


def convert(api, value, from_unit, to_unit):
    return api.post("/convert/temperature", json={"value": value, "from_unit": from_unit, "to_unit": to_unit})


@pytest.mark.parametrize(
    "value, from_unit, to_unit, result",
    [(100, "C", "F", 212.0), (32, "F", "C", 0.0), (0, "K", "C", -273.15), (0, "C", "K", 273.15), (98.6, "F", "K", 310.15),
     (-40, "C", "F", -40.0), (300, "K", "F", 80.33), (21.5, "C", "C", 21.5)],
)
def test_converts_and_rounds_to_two_decimals(api, value, from_unit, to_unit, result):
    body = json_of(expect_status(convert(api, value, from_unit, to_unit), 200), dict)
    assert body["result"] == pytest.approx(result, abs=1e-9), body
    assert body["value"] == pytest.approx(value) and body["from_unit"] == from_unit and body["to_unit"] == to_unit


@pytest.mark.parametrize(
    "value, from_unit, to_unit",
    [(-1, "K", "C"), (-273.16, "C", "F"), (-460, "F", "C"), (1, "X", "C"), (1, "C", "R"), (1, "c", "F"), ("hot", "C", "F")],
)
def test_rejects_invalid_input(api, value, from_unit, to_unit):
    expect_status(convert(api, value, from_unit, to_unit), 422)


@pytest.mark.parametrize("missing", ["value", "from_unit", "to_unit"])
def test_requires_every_field(api, missing):
    body = {"value": 1, "from_unit": "C", "to_unit": "F"}
    body.pop(missing)
    expect_status(api.post("/convert/temperature", json=body), 422)
