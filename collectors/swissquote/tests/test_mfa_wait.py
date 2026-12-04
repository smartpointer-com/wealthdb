"""
The wait for the Mobile Level 3 push's approval (login._await_approval).

The wait watches the page's URL: the post-auth landing URL ends it, and
the trigger URL is opened again every MFA_APPROVAL_PROBE_SECONDS while
the MFA page shows, which makes Swissquote issue the push again. The
operation code is printed whenever a push is on the phone: once for the
first push, whether the MFA page showed at the first look or later, and
once for each push the backstop issues. It is printed once the page
shows its code or its text landmark, not as soon as the URL is the MFA
page's: the URL can change before the page renders.

A sign-in form F5 serves again, in a new document whose password input
shows, empty, stops the wait at once, with the page's error text when an
error container shows one. The document the credentials were submitted
from never does, whether it still holds the password or its own script
emptied it.

A fake page plays the URLs a run passes through, and the moment the MFA
page renders, on a fake clock, so a test of ninety seconds of waiting
takes none. Nothing here opens a browser or reaches Swissquote.

Run from the repo root inside the container:
    python3 -m unittest discover tests
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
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
USERNAME = "example-user"
PASSWORD = "example-password"
REFUSED = "The username or password is not valid. Please try again."
ALERT, ERROR_CLASS = sq.LOGIN_ERROR_SELECTORS


class Clock:
    """time.monotonic and time.sleep on a clock only sleep moves."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Page:
    """A page whose URL follows `script`, a list of (from_second, url).
    On the MFA URL the page shows, its operation code `code` and its text
    landmark in the DOM, from second `shown_from` on; a `code` of None
    is a page that shows no code. A re-opened trigger URL follows
    `after_goto`, a script in seconds after the goto, when given, and
    raises when `goto_fails`.

    Each entry of the script, and each goto, loads a new document, whose
    time origin is the second it loaded at. On the sign-in form's URL the
    page shows the form when `form` is given: a list of (from_second,
    value) the password input holds from that second on, hidden when
    `hidden`. `errors` maps a selector to the elements it matches on the
    form, each a (visible, text) pair. Without `form` the URL is one of
    F5's passing redirects."""

    def __init__(self, clock, script, *, after_goto=None, shown_from=0,
                 code="4711", goto_fails=False, form=None, errors=None,
                 hidden=False):
        self.clock, self.script, self.after_goto = clock, script, after_goto
        self.shown_from, self.code, self.goto_fails = shown_from, code, goto_fails
        self.form, self.errors, self.hidden = form, errors or {}, hidden
        self.gotos = []

    @property
    def url(self):
        current = None
        for start, url in self.script:
            if self.clock.now >= start:
                current = url
        return current

    def goto(self, url, wait_until=None):
        self.gotos.append(int(self.clock.now))
        if self.goto_fails:
            raise RuntimeError("net::ERR_CONNECTION_RESET")
        if self.after_goto:
            self.script = [(self.clock.now + s, u) for s, u in self.after_goto]

    def time_origin(self):
        current = None
        for start, _ in self.script:
            if self.clock.now >= start:
                current = start
        return current

    def shows(self):
        return self.url == MFA and self.clock.now >= self.shown_from

    def password(self):
        """What the form's password input holds; None with no form."""
        value = None
        for start, typed in self.form or ():
            if self.url == FORM and self.clock.now >= start:
                value = typed
        return value

    def locator(self, selector):
        if selector == sq.LOGIN_PASSWORD_INPUT:
            def present():
                return int(self.password() is not None)
            return SimpleNamespace(
                count=present,
                is_visible=lambda: bool(present()) and not self.hidden,
                input_value=lambda timeout: self.password())
        if selector in sq.LOGIN_ERROR_SELECTORS:
            shown = self.errors.get(selector, []) \
                if self.password() is not None else []
            return SimpleNamespace(
                count=lambda: len(shown),
                nth=lambda i: SimpleNamespace(
                    is_visible=lambda: shown[i][0],
                    inner_text=lambda timeout: shown[i][1]))
        assert selector in (sq.MFA_OPERATION_CODE_SELECTOR,
                            sq.MFA_PAGE_TEXT_SELECTOR), selector
        code = selector == sq.MFA_OPERATION_CODE_SELECTOR

        def count():
            return int(self.shows() and (self.code is not None or not code))
        return SimpleNamespace(count=count, inner_text=self.inner_text)

    def inner_text(self, timeout):
        # Playwright waits up to `timeout` ms for the code to render.
        ready = self.shown_from if self.code is not None else float("inf")
        self.clock.now = min(max(self.clock.now, ready),
                             self.clock.now + timeout / 1000)
        if self.code is None or not self.shows():
            raise TimeoutError(f"Timeout {timeout}ms exceeded")
        return self.code

    def evaluate(self, script, *args):
        if script == "performance.timeOrigin":
            return self.time_origin()
        return []

    def screenshot(self, path, full_page):
        Path(path).write_bytes(b"PNG")

    def content(self):
        return (f'<input id="usernameText" value="{USERNAME}">'
                '<input id="passwordText" type="password" value="">'
                f'<div role="alert">{REFUSED}</div>')


def wait(page, clock, *, announced, timeout=120, screenshot_dir=None):
    """Run the wait; return what it printed. The credentials went out from
    the document loaded at second 0."""
    out = io.StringIO()
    args = SimpleNamespace(mfa_timeout=timeout, screenshot_dir=screenshot_dir)
    with mock.patch.object(login, "time", clock), contextlib.redirect_stdout(out):
        login._await_approval(page, args, "ts", announced=announced,
                              secrets=(USERNAME, PASSWORD), form_origin=0)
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
        page = Page(clock, [(0, MFA)], after_goto=[(0, LANDED)])
        self.assertEqual(wait(page, clock, announced=True), "")
        self.assertEqual(page.gotos, [60])

    def test_a_page_that_renders_after_its_url_changed_prints_its_code_once(self):
        # The URL is the MFA page's at five seconds, as the first look
        # gives up; the page renders at twelve. Nothing prints before it
        # shows, so the code is not lost to the generic line.
        clock = Clock()
        page = Page(clock, [(0, FORM), (5, MFA), (40, LANDED)], shown_from=12)
        out = wait(page, clock, announced=False)
        self.assertEqual(out.count("Operation No. on screen: 4711"), 1, out)
        self.assertNotIn("Approve the Mobile Level 3 push", out)
        self.assertIn("Waiting up to 108s", out)

    def test_a_page_that_shows_no_code_prints_the_generic_line_once(self):
        # The text landmark alone shows the page.
        clock = Clock()
        page = Page(clock, [(0, FORM), (5, MFA), (40, LANDED)], code=None)
        with self.assertLogs("swissquote.login", "WARNING"):
            out = wait(page, clock, announced=False)
        self.assertEqual(out.count("Approve the Mobile Level 3 push"), 1, out)
        self.assertNotIn("Operation No.", out)

    def test_a_backstop_push_that_passes_a_transient_url_prints_its_code(self):
        # The goto returns on an F5 redirect; the MFA page of the new
        # push comes a second later.
        clock = Clock()
        page = Page(clock, [(0, MFA)],
                    after_goto=[(0, FORM), (1, MFA), (30, LANDED)])
        out = wait(page, clock, announced=True)
        self.assertEqual(page.gotos, [60])
        self.assertEqual(out.count("Operation No. on screen: 4711"), 1, out)

    def test_profile_validation_stops_the_run(self):
        clock = Clock()
        page = Page(clock, [(0, MFA), (10, f"https://{sq.HOST}/sq-profile-validation-plugin/x")])
        with self.assertRaises(SystemExit) as stop:
            wait(page, clock, announced=True)
        self.assertIn("profile-validation", str(stop.exception))

    def test_a_failed_backstop_navigation_keeps_waiting(self):
        clock = Clock()
        page = Page(clock, [(0, MFA), (70, LANDED)], goto_fails=True)
        with self.assertLogs("swissquote.login", "WARNING") as logs:
            out = wait(page, clock, announced=True)
        self.assertEqual(page.gotos, [60])
        self.assertIn("re-poke navigation failed", "\n".join(logs.output))
        self.assertEqual(out, "")

    def test_a_trusted_device_prints_nothing(self):
        clock = Clock()
        page = Page(clock, [(0, FORM), (3, LANDED)])
        self.assertEqual(wait(page, clock, announced=False), "")
        self.assertEqual(page.gotos, [])

    def test_a_page_that_is_navigating_does_not_show(self):
        def count():
            raise RuntimeError("Execution context was destroyed")
        page = SimpleNamespace(locator=lambda selector: SimpleNamespace(count=count))
        self.assertFalse(login._mfa_page_shows(page))


def refused(clock, **kw):
    """The submitted form until the submit navigates at one second, then
    the form again in a new document, empty."""
    return Page(clock, [(0, FORM), (1, FORM)], form=[(0, PASSWORD), (1, "")],
                **kw)


class SignInFormAgainTests(unittest.TestCase):
    def test_a_refused_sign_in_stops_at_once_with_f5_s_text(self):
        clock = Clock()
        page = refused(clock, errors={ALERT: [(True, REFUSED)]})
        with self.assertRaises(SystemExit) as stop:
            wait(page, clock, announced=False, timeout=300)
        self.assertEqual(str(stop.exception),
                         f"Swissquote showed its sign-in form again: {REFUSED}")
        self.assertLess(clock.now, 2)
        self.assertEqual(page.gotos, [])

    def test_the_first_visible_error_with_text_is_read(self):
        clock = Clock()
        page = refused(clock, errors={ALERT: [(False, "hidden"), (True, "")],
                                      ERROR_CLASS: [(True, REFUSED)]})
        with self.assertRaises(SystemExit) as stop:
            wait(page, clock, announced=False)
        self.assertTrue(str(stop.exception).endswith(f": {REFUSED}"),
                        stop.exception)

    def test_the_error_text_is_masked(self):
        clock = Clock()
        page = refused(clock, errors={ALERT: [(True, f"No access: {USERNAME}")]})
        with self.assertRaises(SystemExit) as stop:
            wait(page, clock, announced=False)
        self.assertTrue(str(stop.exception).startswith(
            "Swissquote showed its sign-in form again: No access: "),
            stop.exception)
        self.assertNotIn(USERNAME, str(stop.exception))

    def test_a_form_without_an_error_stops_with_the_plain_line(self):
        clock = Clock()
        page = refused(clock)
        with self.assertRaises(SystemExit) as stop:
            wait(page, clock, announced=False)
        self.assertEqual(str(stop.exception),
                         "Swissquote showed its sign-in form again "
                         "(credentials refused, or the sign-in expired).")
        self.assertLess(clock.now, 2)

    def test_the_form_still_holding_the_typed_password_does_not_stop(self):
        # Before the submit's navigation the old form shows, filled.
        clock = Clock()
        page = Page(clock, [(0, FORM), (3, MFA), (40, LANDED)],
                    form=[(0, PASSWORD)], errors={ALERT: [(True, REFUSED)]})
        out = wait(page, clock, announced=False)
        self.assertEqual(out.count("Operation No. on screen: 4711"), 1, out)
        self.assertGreaterEqual(clock.now, 40)

    def test_the_submitted_form_emptied_by_its_own_script_does_not_stop(self):
        # The old document empties its password at once and only navigates
        # at three seconds, to an MFA page that renders late.
        clock = Clock()
        page = Page(clock, [(0, FORM), (3, MFA), (40, LANDED)],
                    form=[(0, PASSWORD), (0.5, "")],
                    errors={ALERT: [(True, REFUSED)]})
        out = wait(page, clock, announced=False)
        self.assertEqual(out.count("Operation No. on screen: 4711"), 1, out)
        self.assertGreaterEqual(clock.now, 40)

    def test_a_new_form_still_holding_a_password_does_not_stop(self):
        clock = Clock()
        page = Page(clock, [(0, FORM), (1, FORM), (3, MFA), (40, LANDED)],
                    form=[(0, PASSWORD)], errors={ALERT: [(True, REFUSED)]})
        out = wait(page, clock, announced=False)
        self.assertEqual(out.count("Operation No. on screen: 4711"), 1, out)
        self.assertGreaterEqual(clock.now, 40)

    def test_a_hidden_password_input_is_not_the_form(self):
        clock = Clock()
        page = refused(clock, hidden=True, errors={ALERT: [(True, REFUSED)]})
        with self.assertRaises(SystemExit) as stop:
            wait(page, clock, announced=False, timeout=30)
        self.assertIn("did not complete within 30s", str(stop.exception))
        self.assertGreaterEqual(clock.now, 30)

    def test_a_backstop_goto_that_lands_on_the_form_stops(self):
        clock = Clock()
        page = Page(clock, [(0, MFA)], after_goto=[(0, FORM)], form=[(0, "")])
        with self.assertRaises(SystemExit) as stop:
            wait(page, clock, announced=True)
        self.assertIn("sign-in expired", str(stop.exception))
        self.assertEqual(page.gotos, [60])
        self.assertLess(clock.now, 61)

    def test_a_refusal_names_the_folder_of_its_scrubbed_dump(self):
        clock = Clock()
        page = refused(clock, errors={ALERT: [(True, REFUSED)]})
        with tempfile.TemporaryDirectory() as d:
            shots = Path(d) / "shots"
            with self.assertRaises(SystemExit) as stop:
                wait(page, clock, announced=False, screenshot_dir=shots)
            self.assertIn(f"Screenshot and page HTML: {shots}",
                          str(stop.exception))
            self.assertTrue((shots / "login_ts_04_signin_again.png").is_file())
            dumped = (shots / "login_ts_04_signin_again.html").read_text(
                encoding="utf-8")
        self.assertNotIn(USERNAME, dumped)
        self.assertIn(REFUSED, dumped)

    def test_a_page_that_is_navigating_is_not_the_form(self):
        def count():
            raise RuntimeError("Execution context was destroyed")
        page = SimpleNamespace(
            evaluate=lambda script: 1.0,
            locator=lambda selector: SimpleNamespace(count=count))
        self.assertFalse(login._sign_in_form_again(page, FORM, 0.0))

    def test_a_document_without_a_time_origin_is_not_the_form(self):
        def navigating(script):
            raise RuntimeError("Execution context was destroyed")
        empty_field = SimpleNamespace(count=lambda: 1, is_visible=lambda: True,
                                      input_value=lambda timeout: "")
        for evaluate in (navigating, lambda script: None):
            page = SimpleNamespace(evaluate=evaluate,
                                   locator=lambda selector: empty_field)
            with self.subTest(evaluate=evaluate):
                self.assertFalse(login._sign_in_form_again(page, FORM, 0.0))

    def test_an_empty_password_off_f5_s_path_is_not_the_form(self):
        empty_field = SimpleNamespace(count=lambda: 1, is_visible=lambda: True,
                                      input_value=lambda timeout: "")
        page = SimpleNamespace(evaluate=lambda script: 1.0,
                               locator=lambda selector: empty_field)
        self.assertFalse(login._sign_in_form_again(page, MFA, 0.0))
        self.assertTrue(login._sign_in_form_again(page, FORM, 0.0))

    def test_without_the_submitted_document_s_origin_nothing_is_the_form(self):
        # The read before the click failed: no document can be told from
        # the submitted one, so the wait runs its course as before.
        empty_field = SimpleNamespace(count=lambda: 1, is_visible=lambda: True,
                                      input_value=lambda timeout: "")
        page = SimpleNamespace(evaluate=lambda script: 7.0,
                               locator=lambda selector: empty_field)
        self.assertFalse(login._sign_in_form_again(page, FORM, None))


if __name__ == "__main__":
    unittest.main()
