"""
`download --check`: the probe of the stored profile exits 0 when the
portfolio loads, 1 when Fidelity shows its sign-in or there is no
profile, and 3 when it cannot tell: a browser that does not start, a
navigation that fails, or a page that is neither. Synthetic URLs and a
fake browser only.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402
from collectorkit import cli  # noqa: E402

PORTFOLIO = download.POST_AUTH_PREFIX + "summary"
SIGNIN = download.SIGNIN_URL + "retail?AuthRedUrl=%2Fportfolio%2Fsummary"
ERROR_PAGE = "https://www.fidelity.com/unavailable"


def _wire(monkeypatch, url, *, form=None, goto=None, launch=None):
    """Point --check at a fake browser whose page lands on `url` and
    shows the element `form` names. `goto` is the navigation's error,
    `launch` the browser's."""
    monkeypatch.setattr(download, "CHECK_SETTLE_S", 0)
    monkeypatch.setattr(download.time, "sleep", lambda s: None)
    monkeypatch.setattr(download, "live_url", lambda p: url)
    page = MagicMock()

    def locator(sel):
        loc = MagicMock()
        loc.count.return_value = 1 if sel == form else 0
        return loc

    page.locator.side_effect = locator
    if goto is not None:
        page.goto.side_effect = goto

    @contextlib.contextmanager
    def fake_context(profile_dir, trace, snapshots=False):
        if launch is not None:
            raise launch
        yield MagicMock()

    monkeypatch.setattr(download, "open_camoufox_context", fake_context)
    monkeypatch.setattr(download, "open_page", lambda context: page)
    return page


def _check(profile_dir):
    return download.run_check(argparse.Namespace(
        profile_dir=profile_dir, trace=False, screenshot_dir=None))


def test_portfolio_is_alive(monkeypatch, tmp_path):
    _wire(monkeypatch, PORTFOLIO)
    assert _check(tmp_path) == cli.EXIT_OK


def test_signin_redirect_is_refused(monkeypatch, tmp_path):
    _wire(monkeypatch, SIGNIN)
    assert _check(tmp_path) == cli.EXIT_FAILED


def test_usage_agreement_in_front_of_the_signin_is_refused(monkeypatch,
                                                            tmp_path):
    _wire(monkeypatch, ERROR_PAGE,
          form=download.SEL_IUA_ACCEPT_CANDIDATES[0])
    assert _check(tmp_path) == cli.EXIT_FAILED


def test_a_page_that_is_neither_gives_no_verdict(monkeypatch, tmp_path):
    _wire(monkeypatch, ERROR_PAGE)
    assert _check(tmp_path) == cli.EXIT_NO_VERDICT


def test_a_failed_navigation_gives_no_verdict(monkeypatch, tmp_path):
    _wire(monkeypatch, "about:blank",
          goto=RuntimeError("NS_ERROR_UNKNOWN_HOST"))
    assert _check(tmp_path) == cli.EXIT_NO_VERDICT


def test_a_browser_that_does_not_start_gives_no_verdict(monkeypatch,
                                                        tmp_path):
    _wire(monkeypatch, "about:blank",
          launch=RuntimeError("browser has disconnected"))
    assert _check(tmp_path) == cli.EXIT_NO_VERDICT


def test_no_profile_dir_is_refused(tmp_path):
    assert _check(tmp_path / "missing") == cli.EXIT_FAILED
