"""Unit tests for login.py's browserless surface: argument parsing, the
bearer harvest, the signed-in probe and which answers refuse a bearer, the
terminal sign-in driven against a stub page that steps through the form,
the push wait screen and the redirect (one submit gesture, a wait screen
never filled, a stored session the API refuses, a form that never shows
or a fill that does not stick), the vnc-login wait, the reload of a George
page without a bearer, the data API's 401 and 403, the verbs and their
exit codes, and what reaches a log line or a capture. Synthetic values
only."""
from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

import george_client as george
import login

TOKEN = "synthetic-bearer"
USER = "example-user"
REDIRECT = (f"https://george.sparkasse.at/index.html#access_token={TOKEN}"
            "&token_type=bearer&expires_in=3599")
STALE = "https://george.sparkasse.at/index.html#access_token=STALE"
LOGIN_URL = "https://login.sparkasse.at/sts/oauth/authorize?x=1"


# --- stubs ----------------------------------------------------------------

class Resp:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body

    def body(self):
        return b""


class Request:
    """The context's `request` API: the roster answers 200 to TOKEN only."""

    def __init__(self, page=None):
        self.page = page
        self.gets = []
        self.bearers = []
        self.posts = []

    def post(self, url, headers=None, form=None):
        self.posts.append((url, dict(form or {})))
        return Resp(200, None)

    def get(self, url, headers=None):
        self.gets.append((url, self.page.ticks if self.page else None))
        bearer = headers.get("Authorization", "")
        self.bearers.append(bearer.removeprefix("Bearer "))
        if bearer == f"Bearer {TOKEN}":
            return Resp(200, {"accounts": []})
        return Resp(401, None)


class Context:
    def __init__(self, page=None):
        self.request = Request(page)
        self.handlers = {}

    def on(self, event, handler):
        self.handlers[event] = handler


class Locator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    def _el(self):
        return self.page.elements().get(self.selector)

    def count(self):
        return 1 if self._el() is not None else 0

    def is_visible(self):
        return self._el() is not None

    def is_enabled(self, timeout=None):
        return self._el() is not None

    def is_editable(self, timeout=None):
        if self._el() is None:
            raise TimeoutError("no such element")
        return self.page.state == "form"

    def inner_text(self):
        return self._el() or ""

    def click(self, timeout=None):
        self.page.clicked.append(self.selector)
        if self.selector == george.SEL_CANCEL:
            if self.page.cancel_raises:
                raise TimeoutError("the cancel click timed out")
            self.page.state = "canceled"
            return
        if self.selector == george.SEL_SUBMIT:
            self.page.submit()
            if self.page.click_raises:
                raise TimeoutError("the click timed out after submitting")

    def fill(self, value, timeout=None):
        self.page.typed = value
        if value and self.page.vanish_after_fill:
            self.page.state = "blank"

    def input_value(self, timeout=None):
        return self.page.typed

    def press(self, key, timeout=None):
        self.page.pressed.append(key)
        if (key == "Enter" and self.selector == george.SEL_USER
                and self.page.state == "form"):
            self.page.submit()


class SignInPage:
    """Steps through the sign-in as the event loop is pumped: the form, a
    push wait screen (the user field read-only, and the comparison code
    from `code_after` ticks on), then (after `approve_after` ticks) the
    redirect. With `error` the wait screen shows that text at once; with
    `error_later` too, it shows the code first and the text in place of
    the redirect. The wait screen's cancel link ends the push; with
    `cancel_raises` its click raises."""

    def __init__(self, *, approve_after=3, code_after=0, error=None,
                 error_later=False, silent=False, click_raises=False,
                 submit_button=True, vanish_after_fill=False,
                 cancel_raises=False):
        self.silent = silent
        self.click_raises = click_raises
        self.cancel_raises = cancel_raises
        self.submit_button = submit_button
        self.vanish_after_fill = vanish_after_fill
        self.pressed = []
        self.state = "blank"
        self.url = "about:blank"
        self.ticks = 0
        self.push_at = None
        self.approve_after = approve_after
        self.code_after = code_after
        self.error = error
        self.error_later = error_later
        self.typed = ""
        self.clicked = []

    def goto(self, url, **kw):
        self.state = "form"
        self.url = LOGIN_URL

    def submit(self):
        self.state = "silent" if self.silent else "push"
        self.push_at = self.ticks

    def reload(self, **kw):
        pass

    def wait_for_timeout(self, ms):
        self.ticks += 1
        if (self.state == "push"
                and self.ticks - self.push_at >= self.approve_after):
            if self.error is None:
                self.state = "done"
                self.url = REDIRECT
            elif self.error_later:
                self.state = "ended"

    def locator(self, selector):
        return Locator(self, selector)

    def elements(self):
        if self.state == "form":
            form = {george.SEL_USER: "", george.SEL_COOKIE_CLOSE: "Close"}
            if self.submit_button:
                form[george.SEL_SUBMIT] = ""
            return form
        if self.state == "push":
            if self.error and not self.error_later:
                return {"#error": self.error}
            screen = {george.SEL_USER: "", george.SEL_CANCEL: "Abbrechen"}
            if self.ticks - self.push_at >= self.code_after:
                screen[george.SEL_VERIFICATION_CODE] = "Q7X2"
            return screen
        if self.state == "ended":
            return {"#error": self.error}
        return {}


def _opens_on_the_wait_screen(page):
    """George opens on the wait screen of a push still pending."""
    def goto(url, **kw):
        page.url = LOGIN_URL
        page.submit()

    page.goto = goto


def _args(tmp_path, **kw):
    env = tmp_path / "erstebank_at.env"
    env.write_text(f"ERSTEBANK_AT_USERNAME='{USER}'\n")
    return SimpleNamespace(env_file=env, debug=False,
                           screenshot_dir=tmp_path, **kw)


@pytest.fixture(autouse=True)
def _no_user_env(monkeypatch):
    monkeypatch.delenv(login.USER_ENV, raising=False)


# --- argument parsing -----------------------------------------------------

def test_parse_args_defaults():
    args = login.parse_args([])
    assert args.profile_dir == Path("/secrets/erstebank_at-profile")
    assert args.env_file == Path("/secrets/erstebank_at.env")
    assert args.bronze_dir is None
    assert args.cli_mfa is True and args.check is False
    assert args.mfa_timeout == login.MFA_TIMEOUT_S == 300
    assert args.lookback is None and args.verbose is False


def test_parse_args_download_flags():
    args = login.parse_args(["--bronze-dir", "/data", "--lookback", "1y",
                             "--dry-run", "--no-documents", "--no-cli-mfa",
                             "--fresh", "-v"])
    assert args.bronze_dir == Path("/data") and args.lookback == "1y"
    assert args.dry_run and args.no_documents and args.fresh
    assert args.cli_mfa is False


def test_no_password_flag_exists():
    with pytest.raises(SystemExit):
        login.parse_args(["--password", "x"])


def _no_browser(*a, **kw):
    raise AssertionError("a browser was started")


def test_a_sign_in_without_a_bronze_dir_is_refused(monkeypatch):
    # The sign-in serves the fetch, and one without a fetch could cost a
    # push for nothing: refused before any browser starts.
    monkeypatch.setattr(login, "camoufox", _no_browser)
    assert login.main([]) == 2


def test_check_with_fresh_is_refused(monkeypatch):
    monkeypatch.setattr(login, "camoufox", _no_browser)
    assert login.main(["--check", "--fresh"]) == 2


# --- the bearer harvest and the probe -------------------------------------

def test_watch_harvests_the_api_authorization_header_only():
    watch = login.Watch()
    other = SimpleNamespace(url="https://tools.sparkasse.at/x",
                            headers={"authorization": "Bearer OTHER"})
    watch._on_request(other)
    assert watch.token is None
    api = SimpleNamespace(url="https://api.sparkasse.at/rest/x",
                          headers={"authorization": f"Bearer {TOKEN}"})
    watch._on_request(api)
    assert watch.token == TOKEN


def test_watch_reads_the_redirect_and_the_frame_url():
    watch = login.Watch()
    resp = SimpleNamespace(url="https://login.sparkasse.at/sts/oauth/authorize",
                           status=302, headers={"location": REDIRECT},
                           request=SimpleNamespace(method="GET"))
    watch._on_response(resp)
    assert watch.token == TOKEN

    watch = login.Watch()
    watch._on_frame(SimpleNamespace(url=REDIRECT))
    assert watch.token == TOKEN


def test_watch_records_the_push_status_from_post_only():
    watch = login.Watch()
    preflight = SimpleNamespace(
        url="https://login.sparkasse.at/sts/secapp/secondfactor?client_id=x",
        status=200, headers={}, request=SimpleNamespace(method="OPTIONS"),
        json=lambda: {"secondFactorStatus": "DONE"})
    watch._on_response(preflight)
    assert watch.push_status is None
    poll = SimpleNamespace(
        url=preflight.url, status=200, headers={},
        request=SimpleNamespace(method="POST"),
        json=lambda: {"secondFactorStatus": "PENDING"})
    watch._on_response(poll)
    assert watch.push_status == "PENDING"


def test_probe_needs_a_token_that_reads_the_roster():
    ctx = Context()
    assert login.probe(ctx, None) is False
    assert ctx.request.gets == []
    assert login.probe(ctx, "WRONG") is False
    assert login.probe(ctx, TOKEN) is True


def _times_out(url, headers=None):
    raise TimeoutError("read timed out")


@pytest.mark.parametrize("answer", [
    lambda url, headers=None: Resp(503, None),
    lambda url, headers=None: Resp(200, {"errors": []}),
    _times_out,
], ids=["5xx", "no-roster", "timeout"])
def test_probe_cannot_tell_from_anything_but_a_401_or_403(answer):
    ctx = Context()
    ctx.request.get = answer
    assert login.probe(ctx, TOKEN) is None


@pytest.mark.parametrize("status", [401, 403])
def test_probe_refuses_on_a_401_or_403(status):
    ctx = Context()
    ctx.request.get = lambda url, headers=None: Resp(status, None)
    assert login.probe(ctx, TOKEN) is False


# --- the terminal sign-in -------------------------------------------------

def test_terminal_sign_in_announces_the_code_and_returns_the_bearer(
        tmp_path, caplog):
    page = SignInPage(approve_after=3)
    ctx = Context(page)
    caplog.set_level(logging.INFO, logger="erstebank_at.login")
    token = login.authenticate(ctx, page, login.Watch(), args=_args(tmp_path),
                               cli_mfa=True, mfa_timeout=30)
    assert token == TOKEN
    assert page.typed == USER
    assert george.SEL_SUBMIT in page.clicked
    assert "Comparison code: Q7X2" in caplog.text
    # No data-API call before the approval put a bearer in the URL.
    approved_at = page.push_at + page.approve_after
    assert ctx.request.gets
    assert all(tick >= approved_at for _, tick in ctx.request.gets)


def test_a_refused_stored_session_goes_on_with_the_form(tmp_path, caplog):
    # George opens with an old bearer the API refuses, then bounces to the
    # sign-in form: the run submits it as usual and never probes the old
    # bearer again.
    page = SignInPage()

    def opens_with_a_stale_bearer(url, **kw):
        page.url = STALE

    def tick(ms):
        SignInPage.wait_for_timeout(page, ms)
        if page.state == "blank" and page.ticks >= 2:
            page.state, page.url = "form", LOGIN_URL

    page.goto = opens_with_a_stale_bearer
    page.wait_for_timeout = tick
    ctx = Context(page)
    caplog.set_level(logging.INFO, logger="erstebank_at.login")
    token = login.authenticate(ctx, page, login.Watch(), args=_args(tmp_path),
                               cli_mfa=True, mfa_timeout=30)
    assert token == TOKEN
    assert page.typed == USER and george.SEL_SUBMIT in page.clicked
    assert "Comparison code: Q7X2" in caplog.text
    assert ctx.request.bearers == ["STALE", TOKEN]


def test_a_live_session_is_reused_without_a_push(tmp_path, caplog):
    # Within the sign-in's lifetime George opens signed in (§F): no form is
    # submitted and no code is announced.
    page = SignInPage()

    def opens_signed_in(url, **kw):
        page.state = "done"
        page.url = REDIRECT

    page.goto = opens_signed_in
    caplog.set_level(logging.INFO, logger="erstebank_at.login")
    token = login.authenticate(Context(page), page, login.Watch(),
                               args=_args(tmp_path), cli_mfa=True,
                               mfa_timeout=30)
    assert token == TOKEN
    assert page.clicked == [] and page.typed == ""
    assert "Push sent" not in caplog.text


def test_the_pages_error_text_ends_the_sign_in_verbatim(tmp_path, caplog):
    page = SignInPage(error="Synthetic error text from the sign-in page.")
    ctx = Context(page)
    token = login.authenticate(ctx, page, login.Watch(), args=_args(tmp_path),
                               cli_mfa=True, mfa_timeout=30)
    assert token is None
    assert "Synthetic error text from the sign-in page." in caplog.text
    assert ctx.request.gets == []


def test_a_missing_user_name_stops_before_the_page_opens(tmp_path):
    page = SignInPage()
    args = _args(tmp_path)
    args.env_file.write_text("")
    assert login.authenticate(Context(page), page, login.Watch(), args=args,
                              cli_mfa=True, mfa_timeout=30) is None
    assert page.state == "blank"


def test_a_sign_in_form_that_never_shows_stops_the_run(tmp_path, caplog,
                                                      monkeypatch):
    monkeypatch.setattr(login, "FORM_TIMEOUT_S", 1)
    page = SignInPage()
    page.goto = lambda url, **kw: None
    ctx = Context(page)
    assert login.authenticate(ctx, page, login.Watch(), args=_args(tmp_path),
                              cli_mfa=True, mfa_timeout=30) is None
    assert "the sign-in form did not appear" in caplog.text
    assert page.typed == "" and page.clicked == [] and page.push_at is None
    assert ctx.request.gets == []


def test_a_refused_stored_session_without_a_form_stops_the_run(
        tmp_path, caplog, monkeypatch):
    # George opens with an old bearer the API refuses, and the form never
    # follows: the run stops there and sends nothing.
    monkeypatch.setattr(login, "FORM_TIMEOUT_S", 1)
    page = SignInPage()
    page.goto = lambda url, **kw: setattr(page, "url", STALE)
    ctx = Context(page)
    caplog.set_level(logging.INFO, logger="erstebank_at.login")
    assert login.authenticate(ctx, page, login.Watch(), args=_args(tmp_path),
                              cli_mfa=True, mfa_timeout=30) is None
    assert "the stored session was refused" in caplog.text
    assert "the sign-in form did not appear" in caplog.text
    assert ctx.request.bearers == ["STALE"]
    assert page.typed == "" and page.push_at is None


def test_a_user_name_that_does_not_stick_is_never_submitted(tmp_path,
                                                            caplog):
    # The field reads back other than what was filled: nothing is
    # submitted, so no push fires.
    class Garbled(Locator):
        def input_value(self, timeout=None):
            return self.page.typed[:-1]

    page = SignInPage()
    page.locator = lambda selector: Garbled(page, selector)
    assert login.authenticate(Context(page), page, login.Watch(),
                              args=_args(tmp_path), cli_mfa=True,
                              mfa_timeout=30) is None
    assert "could not fill the user-name field" in caplog.text
    assert george.SEL_SUBMIT not in page.clicked and page.pressed == []
    assert page.push_at is None


def test_a_candidate_that_fails_the_probe_is_dropped(tmp_path):
    page = SignInPage()
    page.url = STALE
    watch = login.Watch()

    def tick(ms):
        page.ticks += 1
        if page.ticks == 3:
            page.url = REDIRECT

    page.wait_for_timeout = tick
    assert login._wait_for_token(Context(page), page, watch, 30,
                                 watch_errors=True) == TOKEN


def test_no_approval_times_out(tmp_path, caplog):
    page = SignInPage(approve_after=10 ** 9)
    token = login.authenticate(Context(page), page, login.Watch(),
                               args=_args(tmp_path), cli_mfa=True,
                               mfa_timeout=1)
    assert token is None
    assert "no working session within 1s" in caplog.text
    # The push it sent is withdrawn, not left pending.
    assert page.clicked.count(george.SEL_CANCEL) == 1
    assert "the run withdrew its push" in caplog.text


# --- a push no one approved is withdrawn ----------------------------------

def test_a_wait_screen_without_its_code_withdraws_the_push(
        tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(login, "CHALLENGE_SCREEN_TIMEOUT_S", 1)
    page = SignInPage(code_after=10 ** 9, approve_after=10 ** 9)
    assert _sign_in(tmp_path, page) is None
    assert page.clicked.count(george.SEL_CANCEL) == 1
    assert "Push sent" not in caplog.text
    assert "the run withdrew its push with the wait screen's cancel link" in caplog.text
    assert "Do not approve a push for this sign-in" in caplog.text


def test_an_interrupted_wait_withdraws_the_push(tmp_path):
    class Interrupted(SignInPage):
        def wait_for_timeout(self, ms):
            super().wait_for_timeout(ms)
            if self.state == "push" and self.ticks - self.push_at >= 2:
                raise KeyboardInterrupt

    page = Interrupted(approve_after=10 ** 9)
    with pytest.raises(KeyboardInterrupt):
        _sign_in(tmp_path, page)
    assert page.clicked.count(george.SEL_CANCEL) == 1


def test_an_interrupt_before_the_code_shows_withdraws_the_push(tmp_path):
    # The submit went out, and the run is still waiting for the wait
    # screen's code: the push is pending all the same.
    class Interrupted(SignInPage):
        def wait_for_timeout(self, ms):
            super().wait_for_timeout(ms)
            if self.state == "push":
                raise KeyboardInterrupt

    page = Interrupted(code_after=10 ** 9, approve_after=10 ** 9)
    with pytest.raises(KeyboardInterrupt):
        _sign_in(tmp_path, page)
    assert page.clicked.count(george.SEL_SUBMIT) == 1
    assert page.clicked.count(george.SEL_CANCEL) == 1


def test_an_interrupt_before_the_submit_clicks_nothing(tmp_path):
    class Interrupted(SignInPage):
        def goto(self, url, **kw):
            super().goto(url, **kw)
            raise KeyboardInterrupt

    page = Interrupted()
    with pytest.raises(KeyboardInterrupt):
        _sign_in(tmp_path, page)
    assert page.clicked == []


def test_a_withdrawal_that_fails_ends_the_run_as_before(
        tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(login, "CHALLENGE_SCREEN_TIMEOUT_S", 1)
    page = SignInPage(code_after=10 ** 9, approve_after=10 ** 9,
                      cancel_raises=True)
    assert _sign_in(tmp_path, page) is None
    assert "A push may have been sent. Do not approve it" in caplog.text


def test_a_push_is_never_withdrawn_once_approved_or_ended(tmp_path):
    for page in (SignInPage(), SignInPage(error="Synthetic refusal.")):
        _sign_in(tmp_path, page)
        assert george.SEL_CANCEL not in page.clicked


# --- one push per sign-in -------------------------------------------------

def test_a_click_that_raised_goes_on_to_the_wait_screen(tmp_path, caplog):
    # The click went out, then raised: the run reads the wait screen and
    # its code, and never makes a second gesture.
    page = SignInPage(click_raises=True)
    caplog.set_level(logging.INFO, logger="erstebank_at.login")
    token = login.authenticate(Context(page), page, login.Watch(),
                               args=_args(tmp_path), cli_mfa=True,
                               mfa_timeout=30)
    assert token == TOKEN
    assert page.clicked.count(george.SEL_SUBMIT) == 1
    assert page.pressed == []
    assert "Comparison code: Q7X2" in caplog.text


def test_a_form_without_its_button_is_submitted_with_one_enter(
        tmp_path, caplog):
    page = SignInPage(submit_button=False)
    caplog.set_level(logging.INFO, logger="erstebank_at.login")
    token = login.authenticate(Context(page), page, login.Watch(),
                               args=_args(tmp_path), cli_mfa=True,
                               mfa_timeout=30)
    assert token == TOKEN
    assert page.pressed == ["Enter"]
    assert george.SEL_SUBMIT not in page.clicked
    assert "Comparison code: Q7X2" in caplog.text


def test_a_form_with_nothing_to_submit_it_sends_nothing(tmp_path, caplog):
    # The form is gone after the fill: no gesture is made, so no push was
    # sent, and the run says so.
    page = SignInPage(vanish_after_fill=True)
    token = login.authenticate(Context(page), page, login.Watch(),
                               args=_args(tmp_path), cli_mfa=True,
                               mfa_timeout=30)
    assert token is None
    assert page.pressed == [] and george.SEL_SUBMIT not in page.clicked
    assert "Nothing was sent" in caplog.text
    assert "push may have been sent" not in caplog.text
    assert "Push sent" not in caplog.text


def test_a_wait_screen_at_the_start_is_neither_filled_nor_submitted(
        tmp_path, caplog):
    # A push still pending when the run starts: George opens on its wait
    # screen, whose user field is read-only. Nothing is filled or
    # submitted, and the code on the screen is announced.
    page = SignInPage()
    _opens_on_the_wait_screen(page)
    caplog.set_level(logging.INFO, logger="erstebank_at.login")
    token = login.authenticate(Context(page), page, login.Watch(),
                               args=_args(tmp_path), cli_mfa=True,
                               mfa_timeout=30)
    assert token == TOKEN
    assert page.typed == "" and page.clicked == [] and page.pressed == []
    assert "Comparison code: Q7X2" in caplog.text


def test_a_read_only_user_field_is_never_filled(tmp_path, caplog):
    # The wait screen's user field shows before its code. Read-only, it is
    # never taken for the form.
    page = SignInPage(code_after=2)
    _opens_on_the_wait_screen(page)
    caplog.set_level(logging.INFO, logger="erstebank_at.login")
    token = login.authenticate(Context(page), page, login.Watch(),
                               args=_args(tmp_path), cli_mfa=True,
                               mfa_timeout=30)
    assert token == TOKEN
    assert page.typed == "" and page.clicked == [] and page.pressed == []
    assert "Comparison code: Q7X2" in caplog.text


def test_a_missing_wait_screen_stops_without_asking_for_approval(
        tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(login, "CHALLENGE_SCREEN_TIMEOUT_S", 1)
    page = SignInPage(silent=True)
    token = login.authenticate(Context(page), page, login.Watch(),
                               args=_args(tmp_path), cli_mfa=True,
                               mfa_timeout=30)
    assert token is None
    assert "Push sent" not in caplog.text
    assert "Do not approve it: this run shows no code" in caplog.text
    assert "Re-run once it has lapsed (DESIGN §B)" in caplog.text
    assert "vnc-login" in caplog.text
    # No wait screen, so no cancel link to withdraw a push with.
    assert george.SEL_CANCEL not in page.clicked


def test_a_refused_candidate_is_probed_once(tmp_path):
    page = SignInPage()
    page.url = STALE

    def tick(ms):
        page.ticks += 1
        if page.ticks == 6:
            page.url = REDIRECT

    page.wait_for_timeout = tick
    ctx = Context(page)
    assert login._wait_for_token(ctx, page, login.Watch(), 30,
                                 watch_errors=True) == TOKEN
    assert ctx.request.bearers == ["STALE", TOKEN]


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_bearer_is_never_probed_again(status):
    page = SignInPage()
    page.url = REDIRECT
    ctx = Context(page)
    calls = []

    def refuses(url, headers=None):
        calls.append(url)
        return Resp(status, None)

    ctx.request.get = refuses
    assert login._wait_for_token(ctx, page, login.Watch(), 1,
                                 watch_errors=True) is None
    assert len(calls) == 1


@pytest.mark.parametrize("hiccup", ["5xx", "timeout"])
def test_a_probe_that_could_not_tell_is_asked_again(monkeypatch, hiccup):
    # The first probe right after the approval meets a server hiccup: the
    # approved bearer is probed again and the push is not wasted.
    monkeypatch.setattr(login, "PROBE_RETRY_S", 0)
    page = SignInPage()
    page.url = REDIRECT
    ctx = Context(page)
    answer = ctx.request.get
    calls = []

    def flaky(url, headers=None):
        calls.append(url)
        if len(calls) > 1:
            return answer(url, headers)
        if hiccup == "timeout":
            raise TimeoutError("read timed out")
        return Resp(503, None)

    ctx.request.get = flaky
    assert login._wait_for_token(ctx, page, login.Watch(), 30,
                                 watch_errors=True) == TOKEN
    assert len(calls) == 2


def test_a_probe_that_could_not_tell_waits_before_asking_again():
    page = SignInPage()
    page.url = REDIRECT
    ctx = Context(page)
    calls = []

    def down(url, headers=None):
        calls.append(url)
        return Resp(503, None)

    ctx.request.get = down
    assert login.PROBE_RETRY_S > 1
    assert login._wait_for_token(ctx, page, login.Watch(), 1,
                                 watch_errors=True) is None
    assert len(calls) == 1


# --- the vnc-login wait and the reload ------------------------------------

def _vnc_sign_in(tmp_path, page, *, args=None, mfa_timeout=30):
    return login.authenticate(Context(page), page, login.Watch(),
                              args=args or _args(tmp_path), cli_mfa=False,
                              mfa_timeout=mfa_timeout)


def test_vnc_login_fills_nothing_and_returns_the_bearer(tmp_path, caplog):
    # The sign-in is typed over VNC; the run opens George and waits.
    page = SignInPage()
    _opens_on_the_wait_screen(page)
    caplog.set_level(logging.INFO, logger="erstebank_at.login")
    assert _vnc_sign_in(tmp_path, page) == TOKEN
    assert page.typed == "" and page.clicked == [] and page.pressed == []
    assert "Sign in over VNC" in caplog.text
    assert "Push sent" not in caplog.text


def test_a_page_error_does_not_end_a_vnc_login_wait(tmp_path):
    # By hand, the sign-in can go on past the page's error text: only a
    # working bearer or the timeout ends the wait.
    page = SignInPage(error="Synthetic error text.", approve_after=5)
    _opens_on_the_wait_screen(page)

    def tick(ms):
        if page.ticks == 2:
            page.error = None
        SignInPage.wait_for_timeout(page, ms)

    page.wait_for_timeout = tick
    assert _vnc_sign_in(tmp_path, page) == TOKEN


def test_a_vnc_login_capture_masks_the_user_name(tmp_path, monkeypatch):
    # Nothing is filled from the env file, and its user name is still
    # masked out of a --debug capture.
    captured = []
    monkeypatch.setattr(
        login.debugcap, "capture_page",
        lambda page, out, name, *, log, redact: captured.append(
            (name, redact)))
    args = _args(tmp_path)
    args.debug = True
    assert _vnc_sign_in(tmp_path, SignInPage(), args=args,
                        mfa_timeout=1) is None
    ((name, redact),) = captured
    assert name == "not-signed-in"
    assert USER not in redact(f'<input id="user" value="{USER}">')


def _on_george_without_a_bearer(monkeypatch):
    monkeypatch.setattr(login, "NO_TOKEN_RELOAD_S", 0)
    page = SignInPage()
    page.url = "https://george.sparkasse.at/index.html#/overview"
    page.reloads = 0
    return page


def test_george_without_a_bearer_is_reloaded_once(monkeypatch, caplog):
    page = _on_george_without_a_bearer(monkeypatch)

    def reload(**kw):
        page.reloads += 1

    page.reload = reload
    caplog.set_level(logging.INFO, logger="erstebank_at.login")
    assert login._wait_for_token(Context(page), page, login.Watch(), 1,
                                 watch_errors=True) is None
    assert page.reloads == 1
    assert "reloading once" in caplog.text


def test_the_reload_lets_the_bearer_be_read(monkeypatch):
    # The SPA's data calls run again on the reload, and the bearer with
    # them.
    page = _on_george_without_a_bearer(monkeypatch)

    def reload(**kw):
        page.reloads += 1
        page.url = REDIRECT

    page.reload = reload
    assert login._wait_for_token(Context(page), page, login.Watch(), 30,
                                 watch_errors=True) == TOKEN
    assert page.reloads == 1


# --- the data API ---------------------------------------------------------

def test_the_document_form_carries_only_the_bearer():
    ctx = Context()
    login.Api(ctx, TOKEN).post_token_form("https://api.sparkasse.at/x/pdf")
    assert ctx.request.posts == [("https://api.sparkasse.at/x/pdf",
                                  {"access_token": TOKEN})]


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_bearer_raises_on_a_read(status):
    ctx = Context()
    ctx.request.get = lambda url, headers=None: Resp(status, None)
    with pytest.raises(george.BearerEnded):
        login.Api(ctx, TOKEN).get_json("https://api.sparkasse.at/x")


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_bearer_raises_on_a_document(status):
    ctx = Context()
    ctx.request.post = lambda url, headers=None, form=None: Resp(status, None)
    with pytest.raises(george.BearerEnded):
        login.Api(ctx, TOKEN).post_token_form("https://api.sparkasse.at/x")


def test_a_server_error_is_a_status_not_a_stop():
    ctx = Context()
    ctx.request.get = lambda url, headers=None: Resp(500, None)
    assert login.Api(ctx, TOKEN).get_json("https://api.sparkasse.at/x") == (
        500, None)


# --- the verbs ------------------------------------------------------------

def _browser(monkeypatch, page, ctx=None):
    import contextlib

    @contextlib.contextmanager
    def fake(profile_dir, fresh=False):
        yield (ctx or Context(page)), page

    monkeypatch.setattr(login, "camoufox", fake)


def _check_args(tmp_path):
    return SimpleNamespace(profile_dir=tmp_path)


def test_check_reports_alive_without_touching_the_form(tmp_path, monkeypatch):
    page = SignInPage()
    page.goto = lambda url, **kw: setattr(page, "url", REDIRECT)
    _browser(monkeypatch, page)
    assert login.run_check(_check_args(tmp_path)) == 0
    assert page.typed == "" and page.clicked == [] and page.pressed == []


def test_check_reads_the_roster_once_for_a_live_session(tmp_path, monkeypatch):
    page = SignInPage()
    page.goto = lambda url, **kw: setattr(page, "url", REDIRECT)
    ctx = Context(page)
    _browser(monkeypatch, page, ctx)
    assert login.run_check(_check_args(tmp_path)) == 0
    assert len(ctx.request.gets) == 1


def test_check_reads_a_refused_bearer_once_not_on_every_tick(tmp_path,
                                                             monkeypatch):
    # A stale bearer in the page URL, no sign-in form: the API refuses it
    # once, and the wait runs out with no further read and no verdict.
    page = SignInPage()
    page.goto = lambda url, **kw: setattr(
        page, "url", REDIRECT.replace(TOKEN, "stale-synthetic-bearer"))
    ctx = Context(page)
    _browser(monkeypatch, page, ctx)
    monkeypatch.setattr(login, "CHECK_TIMEOUT_S", 0.2)
    assert login.run_check(_check_args(tmp_path)) == 3
    assert len(ctx.request.gets) == 1
    assert page.ticks > 1


def test_check_reports_a_shown_form_as_no_session(tmp_path, monkeypatch):
    page = SignInPage()
    _browser(monkeypatch, page)
    assert login.run_check(_check_args(tmp_path)) == 1
    assert page.typed == "" and page.clicked == [] and page.pressed == []


def test_check_without_a_verdict_exits_three(tmp_path, monkeypatch):
    page = SignInPage()
    page.goto = lambda url, **kw: None
    _browser(monkeypatch, page)
    monkeypatch.setattr(login, "wait_for", lambda *a, **kw: False)
    assert login.run_check(_check_args(tmp_path)) == 3


def test_check_with_a_browser_that_will_not_start_exits_three(
        tmp_path, monkeypatch, caplog):
    def broken(profile_dir, fresh=False):
        raise RuntimeError("no browser")

    monkeypatch.setattr(login, "camoufox", broken)
    assert login.run_check(_check_args(tmp_path)) == 3
    assert "no verdict" in caplog.text


def _fetch_args(tmp_path):
    args = login.parse_args(["--bronze-dir", str(tmp_path)])
    args.profile_dir = tmp_path
    return args


def _fetch(monkeypatch, tmp_path, walk):
    import download

    _browser(monkeypatch, SignInPage())
    monkeypatch.setattr(login, "authenticate", lambda *a, **kw: TOKEN)
    monkeypatch.setattr(download, "walk", walk)
    return login.run_login_and_fetch(_fetch_args(tmp_path))


def test_a_whole_run_exits_zero(tmp_path, monkeypatch):
    assert _fetch(monkeypatch, tmp_path,
                  lambda *a, **kw: {"short": False}) == 0


def test_a_short_run_exits_four(tmp_path, monkeypatch):
    assert _fetch(monkeypatch, tmp_path,
                  lambda *a, **kw: {"short": True}) == 4


def test_a_bearer_ended_mid_run_exits_one(tmp_path, monkeypatch, caplog):
    def walk(*a, **kw):
        raise george.BearerEnded("HTTP 401")

    assert _fetch(monkeypatch, tmp_path, walk) == 1
    assert "ended the bearer" in caplog.text


def test_a_failed_sign_in_exits_one(tmp_path, monkeypatch):
    import download

    _browser(monkeypatch, SignInPage())
    monkeypatch.setattr(login, "authenticate", lambda *a, **kw: None)
    monkeypatch.setattr(download, "walk", _no_browser)
    assert login.run_login_and_fetch(_fetch_args(tmp_path)) == 1


def test_a_playwright_error_never_puts_the_bearer_in_the_log(
        tmp_path, monkeypatch, caplog):
    def walk(*a, **kw):
        raise RuntimeError(
            "request failed\nCall log:\n  - authorization: Bearer "
            f"{TOKEN}\n  - cookie: session={TOKEN}")

    assert _fetch(monkeypatch, tmp_path, walk) == 1
    assert TOKEN not in caplog.text


def test_an_unwritable_bronze_dir_stops_before_the_sign_in(
        tmp_path, monkeypatch):
    monkeypatch.setattr(login, "camoufox", _no_browser)
    args = _fetch_args(tmp_path / "absent")
    with pytest.raises(SystemExit):
        login.run_login_and_fetch(args)


# --- what reaches a log line ----------------------------------------------

# George's error texts here echo the user name, so the test also pins that
# a page text is logged with the user name masked.

def _sign_in(tmp_path, page, mfa_timeout=30):
    return login.authenticate(Context(page), page, login.Watch(),
                              args=_args(tmp_path), cli_mfa=True,
                              mfa_timeout=mfa_timeout)


def _approved(tmp_path, monkeypatch):
    assert _sign_in(tmp_path, SignInPage()) == TOKEN


def _refused(tmp_path, monkeypatch):
    page = SignInPage(error=f"Synthetic refusal for {USER}.")
    assert _sign_in(tmp_path, page) is None


def _ended(tmp_path, monkeypatch):
    page = SignInPage(error=f"Synthetic end for {USER}.", error_later=True)
    assert _sign_in(tmp_path, page) is None


def _vnc_ended(tmp_path, monkeypatch):
    # vnc-login fills nothing from the env file, and still masks its user
    # name in the page text it logs.
    page = SignInPage(error=f"Synthetic end for {USER}.", error_later=True)
    _opens_on_the_wait_screen(page)
    assert _vnc_sign_in(tmp_path, page, mfa_timeout=1) is None
    assert page.typed == ""


def _no_wait_screen(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "CHALLENGE_SCREEN_TIMEOUT_S", 1)
    assert _sign_in(tmp_path, SignInPage(silent=True)) is None


def _timed_out(tmp_path, monkeypatch):
    page = SignInPage(approve_after=10 ** 9)
    assert _sign_in(tmp_path, page, mfa_timeout=1) is None


def _check_alive(tmp_path, monkeypatch):
    page = SignInPage()
    page.goto = lambda url, **kw: setattr(page, "url", REDIRECT)
    _browser(monkeypatch, page)
    assert login.run_check(_check_args(tmp_path)) == 0


def _check_broken(tmp_path, monkeypatch):
    def broken(profile_dir, fresh=False):
        raise RuntimeError(f"browser failed\nCall log:\n  - authorization: "
                           f"Bearer {TOKEN}\n  - j_username={USER}")

    monkeypatch.setattr(login, "camoufox", broken)
    assert login.run_check(_check_args(tmp_path)) == 3


@pytest.mark.parametrize("scenario, shown", [
    (_approved, "signed in"),
    (_refused, "George refused the sign-in: Synthetic refusal for"),
    (_ended, "George ended the sign-in: Synthetic end for"),
    (_vnc_ended, "George ended the sign-in: Synthetic end for"),
    (_no_wait_screen, "Do not approve it"),
    (_timed_out, "no working session"),
    (_check_alive, "session ALIVE"),
    (_check_broken, "no verdict"),
], ids=["approved", "refused", "ended", "vnc-ended", "no-wait-screen",
        "timed-out", "check-alive", "check-broken"])
def test_neither_the_bearer_nor_the_user_name_reaches_a_log_line(
        tmp_path, monkeypatch, caplog, scenario, shown):
    caplog.set_level(logging.DEBUG)
    scenario(tmp_path, monkeypatch)
    assert shown in caplog.text
    assert TOKEN not in caplog.text
    assert USER not in caplog.text
