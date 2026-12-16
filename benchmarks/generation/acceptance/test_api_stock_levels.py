"""Acceptance tests for spec api-stock-levels (hand-written from the spec, before any generation)."""

import random
import string

import pytest

from support import expect_status, json_of

SPEC_ID = "api-stock-levels"


def sku():
    letters = "".join(random.choices(string.ascii_uppercase, k=3))  # nosec B311
    return f"{letters}-{random.randint(100, 999)}"  # nosec B311


def register(api, code, quantity):
    return json_of(expect_status(api.post("/items", json={"sku": code, "quantity": quantity}), 201), dict)


def adjust(api, code, delta, status=200):
    return expect_status(api.post(f"/items/{code}/adjust", json={"delta": delta}), status)


def test_register_read_adjust(api):
    code = sku()
    assert register(api, code, 5) == {"sku": code, "quantity": 5}
    assert json_of(expect_status(api.get(f"/items/{code}"), 200), dict) == {"sku": code, "quantity": 5}
    assert json_of(adjust(api, code, -2), dict) == {"sku": code, "quantity": 3}
    assert json_of(adjust(api, code, 10), dict) == {"sku": code, "quantity": 13}


def test_stock_can_reach_zero_but_not_below(api):
    code = sku()
    register(api, code, 2)
    assert json_of(adjust(api, code, -2), dict)["quantity"] == 0
    adjust(api, code, -1, 422)
    assert json_of(api.get(f"/items/{code}"), dict)["quantity"] == 0


def test_zero_quantity_registration(api):
    assert register(api, sku(), 0)["quantity"] == 0


def test_duplicate_sku_conflicts(api):
    code = sku()
    register(api, code, 1)
    expect_status(api.post("/items", json={"sku": code, "quantity": 9}), 409)
    assert json_of(api.get(f"/items/{code}"), dict)["quantity"] == 1


@pytest.mark.parametrize(
    "body", [{"sku": "abc-123", "quantity": 1}, {"sku": "AB-123", "quantity": 1}, {"sku": "ABC-12", "quantity": 1},
             {"sku": "ABC123", "quantity": 1}, {"sku": "ABCD-123", "quantity": 1}, {"sku": "ABC-123", "quantity": -1},
             {"sku": "ABC-123"}, {"quantity": 1}],
)
def test_rejects_invalid_items(api, body):
    expect_status(api.post("/items", json=body), 422)


@pytest.mark.parametrize("delta", [0, 1.5, "two"])
def test_rejects_invalid_delta(api, delta):
    code = sku()
    register(api, code, 4)
    adjust(api, code, delta, 422)
    assert json_of(api.get(f"/items/{code}"), dict)["quantity"] == 4


def test_unknown_sku_returns_404(api):
    expect_status(api.get("/items/ZZZ-000"), 404)
    adjust(api, "ZZZ-000", 1, 404)
