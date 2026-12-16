"""Fixtures for the generation-benchmark acceptance tests.

`api` is an httpx client for NEXORA_BASE_URL. `ui` and `narrow_ui` open the app in headless Chromium (Playwright,
imported only by browser tests): the desktop size, and the spec's narrow viewport. Every request to another origin is
aborted and recorded, so a page that needs the internet fails instead of passing by accident, and uncaught page errors
are recorded too.
"""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from support import BASE_URL, UI_TIMEOUT_MS

HERE = Path(__file__).resolve().parent


def spec_of(module):
    """The spec a test module was written for (repository layout or the validation image's)."""
    for root in [HERE / "specs", HERE.parent / "specs"]:
        path = root / f"{module.SPEC_ID}.json"
        if path.is_file():
            return json.loads(path.read_text())
    raise FileNotFoundError(f"No spec file for {module.SPEC_ID}")


@pytest.fixture
def api():
    with httpx.Client(base_url=BASE_URL, timeout=5) as client:
        yield client


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        # The validation image provides Debian's chromium-headless-shell (NEXORA_CHROMIUM); a developer machine may
        # use Playwright's own download instead. The Job's pod has no network either way.
        chromium = playwright.chromium.launch(
            executable_path=os.environ.get("NEXORA_CHROMIUM") or None,
            args=["--disable-dev-shm-usage", "--disable-gpu"],
        )
        yield chromium
        chromium.close()


@dataclass
class Browsing:
    page: object
    external_requests: list = field(default_factory=list)
    page_errors: list = field(default_factory=list)


def browsing(browser, viewport):
    context = browser.new_context(viewport=viewport, service_workers="block")
    context.set_default_timeout(UI_TIMEOUT_MS)
    origin = urlsplit(BASE_URL).netloc
    session = Browsing(page=None)

    def only_the_app(route):
        target = urlsplit(route.request.url)
        if target.scheme in {"http", "https", "ws", "wss"} and target.netloc != origin:
            session.external_requests.append(route.request.url)
            route.abort()
        else:
            route.continue_()

    context.route("**/*", only_the_app)
    session.page = context.new_page()
    session.page.on("pageerror", lambda error: session.page_errors.append(str(error)))
    return context, session


@pytest.fixture
def ui(browser):
    context, session = browsing(browser, {"width": 1280, "height": 800})
    yield session
    context.close()


@pytest.fixture
def narrow_ui(browser, request):
    context, session = browsing(browser, spec_of(request.module)["viewport"])
    yield session
    context.close()
