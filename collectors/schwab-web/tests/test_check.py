"""
`download --check`: the probe of the stored profile exits 0 when the
signed-in site loads, 1 when Schwab shows a sign-in, and 3 when it
cannot tell: a browser that does not start, a navigation that fails or
times out, or a page that is neither. Synthetic URLs and a fake browser
only.
"""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import landmarks as schwab  # noqa: E402
import login  # noqa: E402
from collectorkit import cli  # noqa: E402


POST_AUTH = "https://client.schwab.com/app/accounts/summary/"
SIGNIN = "https://client.schwab.com/Areas/Access/Login?SessionTimeOut=y"
HOMEPAGE = "https://www.schwab.com/"
ERROR_PAGE = "https://www.schwab.com/unavailable"


@pytest.mark.parametrize("url", [
    SIGNIN,
    "https://client.schwab.com/Login/SignOn/CustomerCenterLogin.aspx",
    "https://www.schwab.com/client-home?SessionTimeOut=y",
])
def test_signin_urls_match(url):
    assert schwab.is_signin_url(url)


@pytest.mark.parametrize("url", [
    POST_AUTH,
    HOMEPAGE,
    ERROR_PAGE,
    "https://login.example/Login",
    "about:blank",
    "",
])
def test_other_urls_are_no_signin(url):
    assert not schwab.is_signin_url(url)


def _wire(monkeypatch, url, *, iframe=False, goto=None, launch=None):
    """Run --check against a fake browser whose page lands on `url`.
    `goto` is the navigation's error, `launch` the browser's."""
    monkeypatch.setattr(login, "CHECK_SETTLE_S", 0)
    monkeypatch.setattr(login, "_live_url", lambda p: url)
    page = MagicMock()
    page.locator.return_value.count.return_value = 1 if iframe else 0
    if goto is not None:
        page.goto.side_effect = goto

    @contextlib.contextmanager
    def fake_context(profile_dir, trace):
        if launch is not None:
            raise launch
        yield MagicMock()

    monkeypatch.setattr(login, "open_camoufox_context", fake_context)
    monkeypatch.setattr(login, "open_page", lambda context: page)
    return page


def _check(tmp_path):
    return login.run_check(tmp_path, None, False)


def test_signed_in_site_is_alive(monkeypatch, tmp_path):
    _wire(monkeypatch, POST_AUTH)
    assert _check(tmp_path) == cli.EXIT_OK


def test_signin_redirect_is_refused(monkeypatch, tmp_path):
    _wire(monkeypatch, SIGNIN)
    assert _check(tmp_path) == cli.EXIT_FAILED


def test_homepage_login_form_is_refused(monkeypatch, tmp_path):
    _wire(monkeypatch, HOMEPAGE, iframe=True)
    assert _check(tmp_path) == cli.EXIT_FAILED


def test_a_page_that_is_neither_gives_no_verdict(monkeypatch, tmp_path):
    _wire(monkeypatch, ERROR_PAGE)
    assert _check(tmp_path) == cli.EXIT_NO_VERDICT


def test_a_failed_navigation_gives_no_verdict(monkeypatch, tmp_path):
    _wire(monkeypatch, "about:blank",
          goto=PWError("NS_ERROR_UNKNOWN_HOST"))
    assert _check(tmp_path) == cli.EXIT_NO_VERDICT


def test_a_navigation_timeout_gives_no_verdict(monkeypatch, tmp_path):
    _wire(monkeypatch, "about:blank", goto=PWTimeout("Timeout 60000ms"))
    assert _check(tmp_path) == cli.EXIT_NO_VERDICT


def test_a_browser_that_does_not_start_gives_no_verdict(monkeypatch,
                                                        tmp_path):
    _wire(monkeypatch, "about:blank",
          launch=RuntimeError("browser has disconnected"))
    assert _check(tmp_path) == cli.EXIT_NO_VERDICT


def test_no_profile_dir_is_refused(tmp_path):
    assert _check(tmp_path / "missing") == cli.EXIT_FAILED
