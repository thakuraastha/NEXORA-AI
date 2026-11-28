"""Trusted CI HTTP checks inside an already isolated candidate container.

Reads approved examples as JSON data; never imports generated tests or executes
model-provided commands. All requests remain on the fixed loopback origin.
"""

import json
import os
import re
import urllib.error
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urlsplit

ORIGIN = "http://127.0.0.1:8000"


def request(method, path, body=None):
    if (
        method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}
        or not re.fullmatch(r"/[^\s?#]*", path)
        or path.startswith("//")
    ):
        raise ValueError("Invalid approved HTTP example")
    req = urllib.request.Request(
        ORIGIN + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )

    # Do not follow redirects to any destination outside the fixed origin.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    try:
        response = urllib.request.build_opener(NoRedirect()).open(req, timeout=10)
    except urllib.error.HTTPError as exc:
        response = exc
    return response.status, response.headers, response.read(2_000_001)


class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        value = attrs.get("src") if tag == "script" else attrs.get("href") if tag == "link" else None
        if value:
            parsed = urlsplit(value)
            if (
                parsed.scheme
                or parsed.netloc
                or parsed.query
                or parsed.fragment
                or not value.startswith("/assets/")
                or ".." in value.split("/")
            ):
                raise ValueError("Unapproved browser asset reference")
            self.paths.append(value)


def main():
    status, _, body = request("GET", "/health")
    assert status == 200 and json.loads(body) == {"status": "ok"}, "Health failed"
    status, _, body = request("GET", "/openapi.json")
    assert status == 200 and isinstance(json.loads(body).get("paths"), dict), "OpenAPI failed"
    status, headers, body = request("GET", "/")
    assert status == 200, "Root failed"
    if "text/html" in headers.get("content-type", ""):
        assets = Assets()
        assets.feed(body.decode())
        assert any(p.endswith(".js") for p in assets.paths), "Browser UI lacks connected JavaScript"
        for path in assets.paths:
            status, _, data = request("GET", path)
            assert status == 200 and data, "Browser asset unavailable: " + path
    checks = json.loads(os.getenv("NEXORA_APPROVED_CHECKS", "[]"))
    assert isinstance(checks, list) and len(checks) <= 20, "Invalid example count"
    for check in checks:
        status, _, body = request(check["method"], check["path"], check.get("request_json"))
        assert status == check["status"], "Approved response status mismatch"
        if check.get("expected_json") is not None:
            assert json.loads(body) == check["expected_json"], "Approved response body mismatch"
    print(
        json.dumps({"health": "passed", "openapi": "passed", "root_assets": "passed", "approved_examples": len(checks)})
    )


if __name__ == "__main__":
    main()
