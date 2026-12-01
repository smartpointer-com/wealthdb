"""Tests for carta's `login --check` exit statuses.

The check loads app.carta.com on the stored profile: 0 when the app shows,
1 when Carta shows its sign-in, and 3 when the probe cannot tell (the
browser does not start, the page does not load, or it settles on neither).
The browser is a stand-in; no request leaves the test. Synthetic URLs only.
"""
from __future__ import annotations

import contextlib

import pytest

import login
from collectorkit import cli

APP_URL = "https://app.carta.com/investors/individual/1/portfolio/"
SIGNIN_URL = "https://login.app.carta.com/credentials/login/"


class _Locator:
    def __init__(self, n: int):
        self.n = n

    def count(self) -> int:
        return self.n


class _Page:
    """A page that lands on `url` after a goto, showing a login form when
    `form` is set, or whose goto raises `error`."""

    def __init__(self, url: str, *, form: bool = False,
                 error: Exception | None = None):
        self.url = "about:blank"
        self.landing = url
        self.form = form
        self.error = error
        self.visits = []

    def goto(self, url, **kw):
        self.visits.append(url)
        if self.error is not None:
            raise self.error
        self.url = self.landing

    def wait_for_timeout(self, ms) -> None:
        pass

    def locator(self, selector):
        return _Locator(1 if self.form else 0)


def _browser(page: _Page | None = None, error: Exception | None = None):
    """A stand-in for launch.headed_camoufox: a context that opens `page`,
    or a launch that raises `error`."""
    class _Context:
        def new_page(self):
            return page

    @contextlib.contextmanager
    def launch_it(profile_dir, **kw):
        if error is not None:
            raise error
        yield _Context()
    return launch_it


@pytest.fixture()
def check(monkeypatch, tmp_path):
    """Run `login --check` against a stand-in browser."""
    monkeypatch.setattr(login.envfile, "load", lambda *a, **kw: None)
    monkeypatch.setattr(login.launch, "prepare_profile_dir", lambda d: None)

    def run(launch_it) -> int:
        monkeypatch.setattr(login.launch, "headed_camoufox", launch_it)
        return login.main(["--check", "--profile-dir", str(tmp_path)])
    return run


def test_the_app_checks_alive(check):
    page = _Page(APP_URL)
    assert check(_browser(page)) == cli.EXIT_OK
    assert page.visits == [login.BASE]


@pytest.mark.parametrize("page", [
    _Page(SIGNIN_URL),
    _Page("https://app.carta.com/accounts/login/"),
    _Page("https://app.carta.com/", form=True),
])
def test_the_sign_in_checks_dead(check, page):
    assert check(_browser(page)) == cli.EXIT_FAILED


@pytest.mark.parametrize("page", [
    _Page("about:blank"),
    _Page("https://status.example.com/"),
])
def test_a_page_that_is_neither_gives_no_verdict(check, page):
    assert check(_browser(page)) == cli.EXIT_NO_VERDICT


def test_a_page_that_does_not_load_gives_no_verdict(check):
    page = _Page(APP_URL, error=TimeoutError("Timeout 45000ms exceeded"))
    assert check(_browser(page)) == cli.EXIT_NO_VERDICT


def test_a_browser_that_does_not_start_gives_no_verdict(check):
    assert check(_browser(error=RuntimeError("browser closed"))) == \
        cli.EXIT_NO_VERDICT
