"""Helpers shared by the hand-written acceptance tests.

The tests only know the contract in each spec: HTTP methods, paths, JSON fields and status codes, and for web specs the
visible labels, button names and texts the spec requires. They never use ids, classes or file names of an implementation.
"""

import os
import re
import uuid
from urllib.parse import parse_qs, urlsplit

BASE_URL = os.environ.get("NEXORA_BASE_URL", "http://127.0.0.1:8080").rstrip("/")
UI_TIMEOUT_MS = 5000


def unique(prefix):
    """A value no other test (or a seeded example) uses, so tests can share one running app."""
    return f"{prefix} {uuid.uuid4().hex[:8]}"


def expect_status(response, *codes):
    assert response.status_code in codes, (
        f"{response.request.method} {response.request.url.path} returned {response.status_code}, "
        f"expected {' or '.join(map(str, codes))}: {response.text[:300]}"
    )
    return response


def json_of(response, kind):
    body = response.json()
    assert isinstance(body, kind), f"{response.request.url.path} returned {type(body).__name__}, expected {kind.__name__}"
    return body


def find(items, **fields):
    """The items of a JSON list that carry every given field value."""
    return [item for item in items if isinstance(item, dict) and all(item.get(k) == v for k, v in fields.items())]


def text(pattern):
    """Case-insensitive regex for a label, button name or message the spec requires."""
    return re.compile(pattern, re.I)


def home(page):
    page.goto(BASE_URL + "/")
    page.wait_for_load_state("networkidle")


def query_of(response):
    return {key: values[-1] for key, values in parse_qs(urlsplit(response.url).query).items()}


def expect_call(page, method, path, action, timeout=UI_TIMEOUT_MS):
    """Run a UI action and return the backend response it caused.

    Fails when the action does not send METHOD to a URL whose path fully matches the regex `path`: a frontend that only
    changes local state, or calls another endpoint, fails here even if the page looks right.
    """
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    pattern = re.compile(path)

    def matches(response):
        return response.request.method == method and bool(pattern.fullmatch(urlsplit(response.url).path))

    try:
        with page.expect_response(matches, timeout=timeout) as info:
            action()
    except PlaywrightTimeout:
        raise AssertionError(f"The UI action did not call {method} {path}: the page is not wired to the API") from None
    return info.value


def set_field(locator, value):
    """Fill a text input, number input, textarea or select identified by its label."""
    tag = locator.evaluate("element => element.tagName.toLowerCase()")
    if tag != "select":
        locator.fill(str(value))
        return
    labels = locator.evaluate("element => Array.from(element.options).map(option => option.label.trim())")
    if str(value) in labels:
        locator.select_option(label=str(value))
    else:
        locator.select_option(value=str(value))


def assert_fits_viewport(page, *locators):
    """Narrow-viewport check: no horizontal scrolling and each required control fully inside the viewport width."""
    width = page.viewport_size["width"]
    overflow = page.evaluate("() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth)")
    assert overflow <= width + 1, f"Page is {overflow}px wide at a {width}px viewport (horizontal scrolling)"
    for locator in locators:
        locator.scroll_into_view_if_needed()
        assert locator.is_visible(), f"{locator} is not visible at a {width}px viewport"
        box = locator.bounding_box()
        assert box and box["x"] >= -1 and box["x"] + box["width"] <= width + 1, (
            f"{locator} lies outside the {width}px viewport: {box}"
        )
