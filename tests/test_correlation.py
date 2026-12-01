"""Correlation IDs across HTTP, background work and structured JSON logs."""

import io
import json
import logging
import re
import sys
from datetime import datetime

import httpx
import pytest

from backend.core import telemetry
from backend.core.telemetry import JsonFormatter, request_id

HEX32 = re.compile(r"[0-9a-f]{32}")


@pytest.fixture
def json_lines():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("nexora")
    logger.addHandler(handler)
    try:
        yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    finally:
        logger.removeHandler(handler)


def test_valid_incoming_request_id_is_echoed(client):
    response = client.get("/health", headers={"X-Request-ID": "ui-action.0001_abc"})
    assert response.headers["X-Request-ID"] == "ui-action.0001_abc"
    # A non-hex correlation ID still yields a well-formed W3C traceparent.
    assert re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-01", response.headers["traceparent"])


@pytest.mark.parametrize("supplied", ["x" * 129, "short", "has space inside", "<script>alert(1)</script>", "id;rm -rf /", ""])
def test_unsafe_or_oversized_request_id_is_replaced(client, supplied):
    response = client.get("/health", headers={"X-Request-ID": supplied})
    assert response.headers["X-Request-ID"] != supplied
    assert HEX32.fullmatch(response.headers["X-Request-ID"])


def test_missing_request_id_is_generated_and_unique(client):
    before = request_id.get()
    first = client.get("/health").headers["X-Request-ID"]
    second = client.get("/health").headers["X-Request-ID"]
    assert HEX32.fullmatch(first) and HEX32.fullmatch(second) and first != second
    assert request_id.get() == before


def test_request_id_appears_in_json_log_line(client, json_lines):
    client.get("/health", headers={"X-Request-ID": "trace-me-12345678"})
    entries = [entry for entry in json_lines() if entry["request_id"] == "trace-me-12345678"]
    assert entries, json_lines()
    entry = next(e for e in entries if "route=/health" in e["message"])
    assert entry["level"] == "INFO" and entry["logger"] == "nexora.operations"
    assert entry["timestamp"].endswith("Z")
    assert datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).utcoffset().total_seconds() == 0


def test_json_log_redacts_secrets_in_message_and_exception(json_lines):
    log = logging.getLogger("nexora.test")
    token = request_id.set("redaction-check-1")
    try:
        log.warning("Calling API with token=supersecretvalue123 and key ghp_abcdefghijklmnop1234")
        try:
            raise RuntimeError("password=hunter2hunter2")
        except RuntimeError:
            log.exception("Upstream failed")
    finally:
        request_id.reset(token)
    first, second = json_lines()
    assert first["request_id"] == "redaction-check-1"
    assert "supersecretvalue123" not in first["message"] and "ghp_" not in first["message"]
    assert "[REDACTED]" in first["message"]
    assert second["level"] == "ERROR" and "RuntimeError" in second["exception"]
    assert "hunter2hunter2" not in second["exception"]


def test_healing_run_logs_under_its_own_correlation_id(monkeypatch):
    from backend.services import healing_service

    seen, before = [], request_id.get()
    monkeypatch.setattr(healing_service, "_process", lambda run_id, *a: seen.append(request_id.get()))
    healing_service.process(7)
    assert seen == ["healing-7"]
    assert request_id.get() == before


def test_trace_lookup_accepts_propagated_ids(client):
    assert client.get("/api/traces/healing-7").status_code == 200
    assert client.get("/api/traces/bad").status_code == 422


def test_frontend_api_helper_sends_request_id(monkeypatch):
    monkeypatch.syspath_prepend(str(telemetry.__file__).rsplit("/backend/", 1)[0] + "/frontend")
    sys.modules.pop("client", None)
    import client as frontend_client

    sent = []

    def fake(method, url, headers=None, **kwargs):
        sent.append(headers)
        return httpx.Response(200, json={"ok": True}, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, "request", fake)
    assert frontend_client.api("GET", "/api/projects") == {"ok": True}
    assert frontend_client.api("GET", "/api/projects") == {"ok": True}
    ids = [h["X-Request-ID"] for h in sent]
    assert all(telemetry.valid_request_id(i) for i in ids)
    # Outside a Streamlit run there is no shared action, so each call gets its own ID.
    assert ids[0] != ids[1]


def test_uvicorn_request_logs_become_json_lines():
    import io
    import json
    import logging

    from backend.core.telemetry import JsonFormatter, json_server_logs

    access = logging.getLogger("uvicorn.access")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    access.addHandler(handler)
    try:
        json_server_logs()
        assert isinstance(handler.formatter, JsonFormatter)
        access.warning('%s - "%s %s HTTP/%s" %d', "10.42.0.1:5000", "GET", "/health", "1.1", 200)
        line = json.loads(stream.getvalue().strip())
        assert line["logger"] == "uvicorn.access" and '"GET /health HTTP/1.1" 200' in line["message"]
    finally:
        access.removeHandler(handler)
