"""
The exit status of a download that finds no session.

`wealthdb refresh` reads a download's 6 as "a person has to sign in
first", and names the collector with the command to run. So a download
with no state file, or one whose session F5 turns away, must exit 6. The
browser here is a stub: `new_context` hands back a page that settles on
a given URL. Nothing is launched and nothing reaches the network.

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

import download  # noqa: E402
import landmarks as sq  # noqa: E402
from collectorkit import cli  # noqa: E402

SIGN_IN_FORM = f"https://{sq.HOST}{sq.F5_AUTH_PATH}"


class _Page:
    def __init__(self, url):
        self.url = "about:blank"
        self._settles_on = url
        self.visited = []

    def goto(self, url, **_kwargs):
        self.visited.append(url)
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


class DownloadWithoutSessionTests(unittest.TestCase):
    def _download(self, *, state_file: bool, page: _Page) -> int:
        """Run main() and return the status it exits with."""
        def new_context(_p, *, storage_state, accept_downloads=False):
            return _Browser(), _Context(page)

        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "state.json"
            if state_file:
                state.write_text("{}")
            bronze = Path(d) / "bronze"
            bronze.mkdir()
            argv = ["--bronze-dir", str(bronze), "--state-path", str(state)]
            with mock.patch.dict(sys.modules, _fake_playwright()), \
                    mock.patch.object(download.login, "new_context",
                                      new_context), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as stop:
                download.main(argv)
            self.assertEqual(list(bronze.iterdir()), [])
        return stop.exception.code

    def test_no_state_file_needs_a_person(self):
        page = _Page(SIGN_IN_FORM)
        self.assertEqual(self._download(state_file=False, page=page),
                         cli.EXIT_NEEDS_PERSON)
        self.assertEqual(page.visited, [])

    def test_a_session_f5_turns_away_needs_a_person(self):
        page = _Page(SIGN_IN_FORM)
        self.assertEqual(self._download(state_file=True, page=page),
                         cli.EXIT_NEEDS_PERSON)
        self.assertEqual(page.visited, [sq.LOGIN_TRIGGER_URL])


if __name__ == "__main__":
    unittest.main()
