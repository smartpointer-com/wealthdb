"""
The wait for the Mobile Level 3 push's approval (login._await_approval).

The wait watches the page's URL: the post-auth landing URL ends it, and
the trigger URL is opened again every MFA_APPROVAL_PROBE_SECONDS while
the MFA page shows, which makes Swissquote issue the push again. The
operation code is printed whenever a push is on the phone: once for the
first push, whether the MFA page showed at the first look or later, and
once for each push the backstop issues.

A fake page plays the URLs a run passes through on a fake clock, so a
test of ninety seconds of waiting takes none. Nothing here opens a
browser or reaches Swissquote.

Run from the repo root inside the container:
    python3 -m unittest discover tests
"""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import landmarks as sq  # noqa: E402
import login  # noqa: E402

FORM = f"https://{sq.HOST}{sq.F5_AUTH_PATH}"
MFA = f"https://{sq.HOST}/sq-thirdlevel-plugin/challenge"
LANDED = sq.LOGIN_TRIGGER_URL


class Clock:
    """time.monotonic and time.sleep on a clock only sleep moves."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Page:
    """A page whose URL follows `script`, a list of (from_second, url),
    and whose re-opened trigger URL lands on `after_goto` when given."""

    def __init__(self, clock, script, *, after_goto=None, code="4711"):
        self.clock, self.script, self.after_goto, self.code = clock, script, after_goto, code
        self.gotos = []
        self.landed = None

    @property
    def url(self):
        if self.landed:
            return self.landed
        current = None
        for start, url in self.script:
            if self.clock.now >= start:
                current = url
        return current

    def goto(self, url, wait_until=None):
        self.gotos.append(int(self.clock.now))
        if self.after_goto:
            self.landed = self.after_goto

    def locator(self, selector):
        assert selector == sq.MFA_OPERATION_CODE_SELECTOR
        return SimpleNamespace(inner_text=lambda timeout: self.code)

    def evaluate(self, *args):
        return []


def wait(page, clock, *, announced, timeout=120):
    """Run the wait; return what it printed."""
    out = io.StringIO()
    args = SimpleNamespace(mfa_timeout=timeout, screenshot_dir=None)
    with mock.patch.object(login, "time", clock), contextlib.redirect_stdout(out):
        login._await_approval(page, args, "ts", announced=announced)
    return out.getvalue()


class AwaitApprovalTests(unittest.TestCase):
    def test_a_late_mfa_page_prints_its_code_once(self):
        # The first look gave up after five seconds; the page came at
        # ten, and the code must show before the backstop's push at 60.
        clock = Clock()
        page = Page(clock, [(0, FORM), (10, MFA), (40, LANDED)])
        out = wait(page, clock, announced=False)
        self.assertEqual(out.count("Operation No. on screen: 4711"), 1, out)
        self.assertIn("Waiting up to 110s", out)
        self.assertEqual(page.gotos, [])

    def test_a_code_printed_at_the_first_look_is_not_printed_again(self):
        clock = Clock()
        page = Page(clock, [(0, MFA), (40, LANDED)])
        self.assertEqual(wait(page, clock, announced=True), "")

    def test_each_push_the_backstop_issues_prints_its_code(self):
        clock = Clock()
        page = Page(clock, [(0, MFA), (130, LANDED)])
        out = wait(page, clock, announced=True, timeout=180)
        self.assertEqual(page.gotos, [60, 120])
        self.assertEqual(out.count("Operation No. on screen: 4711"), 2, out)

    def test_a_push_never_approved_stops_the_run(self):
        clock = Clock()
        page = Page(clock, [(0, MFA)])
        with self.assertRaises(SystemExit) as stop:
            wait(page, clock, announced=True, timeout=90)
        self.assertIn("did not complete within 90s", str(stop.exception))
        self.assertEqual(page.gotos, [60])

    def test_the_backstop_lands_an_approval_the_page_did_not_report(self):
        clock = Clock()
        page = Page(clock, [(0, MFA)], after_goto=LANDED)
        self.assertEqual(wait(page, clock, announced=True), "")
        self.assertEqual(page.gotos, [60])


if __name__ == "__main__":
    unittest.main()
