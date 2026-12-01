"""
The exit status of `login --check`.

`wealthdb refresh` reads it: 0 downloads, 1 asks a person to sign in
(with a Mobile Level 3 push), 3 is no verdict. So a probe that could not
run, or a page that is neither the signed-in app nor F5's sign-in form,
must say 3, never 1. The browser here is a stub: `new_context` hands back
a page that settles on a given URL, or raises. Nothing is launched and
nothing reaches the network.

Run from the repo root inside the container:
    python3 -m unittest discover tests
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import landmarks as sq  # noqa: E402
import login  # noqa: E402
from collectorkit import cli  # noqa: E402

SIGNED_IN = sq.LOGIN_TRIGGER_URL + "#accountOverview/main"
SIGN_IN_FORM = f"https://{sq.HOST}{sq.F5_AUTH_PATH}"
NEITHER = f"https://{sq.HOST}/synthetic-maintenance"


class _Page:
    def __init__(self, url, goto_error=None):
        self.url = "about:blank"
        self._settles_on = url
        self._goto_error = goto_error

    def goto(self, _url, **_kwargs):
        if self._goto_error is not None:
            raise self._goto_error
        self.url = self._settles_on

    def wait_for_load_state(self, *_args, **_kwargs):
        pass


class _Context:
    def __init__(self, page):
        self._page = page

    def new_page(self):
        return self._page

    def close(self):
        pass


class _Browser:
    def close(self):
        pass


def _fake_playwright():
    """A `playwright.sync_api` whose sync_playwright starts nothing."""
    fake = types.ModuleType("playwright.sync_api")
    fake.sync_playwright = lambda: contextlib.nullcontext(object())
    fake.TimeoutError = type("TimeoutError", (Exception,), {})
    return {"playwright": types.ModuleType("playwright"),
            "playwright.sync_api": fake}


class CheckSessionExitStatusTests(unittest.TestCase):
    def _check(self, *, url=NEITHER, goto_error=None, launch_error=None):
        def new_context(_p, *, storage_state, accept_downloads=False):
            if launch_error is not None:
                raise launch_error
            return _Browser(), _Context(_Page(url, goto_error))

        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "state.json"
            state.write_text("{}")
            args = login.parse_args(["--check", "--state-path", str(state)])
            with mock.patch.dict(sys.modules, _fake_playwright()), \
                    mock.patch.object(login, "new_context", new_context), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                return login.check_session(args)

    def test_the_signed_in_app_is_alive(self):
        self.assertEqual(self._check(url=SIGNED_IN), cli.EXIT_OK)

    def test_the_sign_in_form_is_dead(self):
        self.assertEqual(self._check(url=SIGN_IN_FORM), cli.EXIT_FAILED)

    def test_a_page_that_is_neither_is_no_verdict(self):
        self.assertEqual(self._check(url=NEITHER), cli.EXIT_NO_VERDICT)

    def test_a_page_that_did_not_load_is_no_verdict(self):
        self.assertEqual(
            self._check(goto_error=RuntimeError("synthetic: net error")),
            cli.EXIT_NO_VERDICT)

    def test_a_browser_that_did_not_start_is_no_verdict(self):
        self.assertEqual(
            self._check(launch_error=RuntimeError("synthetic: no browser")),
            cli.EXIT_NO_VERDICT)


if __name__ == "__main__":
    unittest.main()
