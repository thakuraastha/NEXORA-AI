"""CI smoke checks must reject semantics that mere container readiness misses."""

import json
import pytest
from scripts import container_smoke as smoke


def test_ci_smoke_rejects_wrong_approved_response(monkeypatch):
    monkeypatch.setenv(
        "NEXORA_APPROVED_CHECKS",
        json.dumps(
            [
                {
                    "method": "POST",
                    "path": "/api/add",
                    "status": 200,
                    "request_json": {"a": 2, "b": 3},
                    "expected_json": {"result": 5},
                }
            ]
        ),
    )

    def response(method, path, body=None):
        value = {"/health": {"status": "ok"}, "/openapi.json": {"paths": {}}, "/": {}, "/api/add": {"result": 6}}[path]
        return 200, {"content-type": "application/json"}, json.dumps(value).encode()

    monkeypatch.setattr(smoke, "request", response)
    with pytest.raises(AssertionError, match="body mismatch"):
        smoke.main()


def test_ci_smoke_rejects_missing_browser_asset(monkeypatch):
    monkeypatch.setenv("NEXORA_APPROVED_CHECKS", "[]")

    def response(method, path, body=None):
        if path == "/":
            return 200, {"content-type": "text/html"}, b'<script src="/assets/app.js"></script>'
        if path.startswith("/assets/"):
            return 404, {}, b"Not found"
        value = {"status": "ok"} if path == "/health" else {"paths": {}}
        return 200, {}, json.dumps(value).encode()

    monkeypatch.setattr(smoke, "request", response)
    with pytest.raises(AssertionError, match="asset unavailable"):
        smoke.main()
