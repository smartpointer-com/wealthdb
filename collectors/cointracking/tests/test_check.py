"""`login --check`: the probe of the stored profile exits 0 when
/dashboard shows the signed-in dashboard, 1 when it shows the signed-out
state or the server answers 401/403, and 3 when it cannot tell: a
browser that does not start, a navigation that fails, an error status or
another page. A fake browser and synthetic pages only.
"""
from __future__ import annotations

import contextlib
import sys
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import login  # noqa: E402
from collectorkit import cli  # noqa: E402


class _Locator:
    def __init__(self, n):
        self._n = n

    def count(self):
        return self._n


class _Page:
    """Lands on `url` with HTTP `status`, showing the selectors in
    `shown`. `error` is the navigation's error."""

    def __init__(self, url, status, shown, error):
        self.url = "about:blank"
        self._land, self._status = url, status
        self._shown, self._error = shown, error

    def goto(self, url, **kw):
        if self._error is not None:
            raise self._error
        self.url = self._land
        return types.SimpleNamespace(status=self._status)

    def locator(self, sel):
        return _Locator(1 if sel in self._shown else 0)


def _wire(monkeypatch, url=login.DASHBOARD_URL, status=200, shown=(),
          *, error=None, launch=None):
    """Install a fake Playwright whose browser opens one page."""
    page = _Page(url, status, set(shown), error)

    class _Context:
        def new_page(self):
            return page

        def close(self):
            pass

    def launch_persistent_context(**kw):
        if launch is not None:
            raise launch
        return _Context()

    @contextlib.contextmanager
    def sync_playwright():
        yield types.SimpleNamespace(firefox=types.SimpleNamespace(
            launch_persistent_context=launch_persistent_context))

    stub = types.ModuleType("playwright.sync_api")
    stub.sync_playwright = sync_playwright
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", stub)
    monkeypatch.setattr(login.launch, "prepare_profile_dir", lambda p: p)


@pytest.fixture
def check(tmp_path):
    return lambda: login.main([
        "--check", "--profile-dir", str(tmp_path / "profile"),
        "--env-file", str(tmp_path / "absent.env")])


SIGNED_OUT_FORM = (login.USER_SELECTOR, login.PWD_SELECTOR)


def test_the_dashboard_is_alive(monkeypatch, check):
    _wire(monkeypatch)
    assert check() == cli.EXIT_OK


def test_the_unauthenticated_marker_is_refused(monkeypatch, check):
    _wire(monkeypatch, shown=(login.UNAUTH_MARKER,))
    assert check() == cli.EXIT_FAILED


def test_a_redirect_to_the_login_form_is_refused(monkeypatch, check):
    _wire(monkeypatch, url=login.LOGIN_URL, shown=SIGNED_OUT_FORM)
    assert check() == cli.EXIT_FAILED


@pytest.mark.parametrize("status", [401, 403])
def test_a_refusing_status_is_refused(monkeypatch, check, status):
    _wire(monkeypatch, status=status)
    assert check() == cli.EXIT_FAILED


@pytest.mark.parametrize("status", [500, 502, 503])
def test_a_server_error_gives_no_verdict(monkeypatch, check, status):
    _wire(monkeypatch, status=status)
    assert check() == cli.EXIT_NO_VERDICT


def test_a_page_that_is_neither_gives_no_verdict(monkeypatch, check):
    _wire(monkeypatch, url=f"{login.BASE}/maintenance.php")
    assert check() == cli.EXIT_NO_VERDICT


def test_a_failed_navigation_gives_no_verdict(monkeypatch, check):
    _wire(monkeypatch, error=RuntimeError("NS_ERROR_UNKNOWN_HOST"))
    assert check() == cli.EXIT_NO_VERDICT


def test_a_browser_that_does_not_start_gives_no_verdict(monkeypatch, check):
    _wire(monkeypatch, launch=RuntimeError("Browser closed"))
    assert check() == cli.EXIT_NO_VERDICT
