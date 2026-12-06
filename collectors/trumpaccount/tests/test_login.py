"""Unit tests for login.py: the flags, the event watch (the bearer from the
API hosts only, the token answer from a POST only, a refusal without a
JSON body, the workflow screen, the challenge answer), the in-page reads and the document link and their
host gates, the probe, and the sign-in against a stub of the app: a
stored session reused, one the probe could not check probed again before
the form, a stale one refused, no read while the challenge is open, no
terminal, dry runs, the SMS code with a refusal, a retry and a dropped
answer, a token the probe never confirms, a check not driven here, the
page's refusal, and a form that never shows. And the verbs' exit codes:
`login --check`, where the sign-in form decides, and the fetch, whole,
short, ended mid-run or failed. Synthetic values only."""
from __future__ import annotations

import contextlib
import json
import logging
import os
from types import SimpleNamespace
from unittest import mock

import pytest

import login
import robinhood as rh
from synth import PASSWORD, USERNAME
GOOD = "good-token"
STALE = "stale-token"
CODE = "123456"


# --- the event watch ------------------------------------------------------

class Req:
    def __init__(self, url, headers=None, method="GET"):
        self.url = url
        self.headers = headers or {}
        self.method = method


class Resp:
    def __init__(self, url, status, body, method="POST"):
        self.url = url
        self.status = status
        self._body = body
        self.request = Req(url, method=method)

    def json(self):
        if self._body is None:
            raise ValueError("empty body")
        return self._body


TOKEN_URL = "https://api.robinhood.com/oauth2/token/"


def test_watch_harvests_the_bearer_and_headers_of_the_api_hosts_only():
    watch = login.Watch()
    watch._on_request(Req("https://cdn.example/x",
                          {"authorization": "Bearer elsewhere"}))
    assert watch.token is None
    watch._on_request(Req("https://api.robinhood.com/orders/",
                          {"authorization": "Bearer t1",
                           "x-robinhood-api-version": "9.9.9",
                           "x-hyper-ex": "enabled", "cookie": "c=1"}))
    assert watch.token == "t1"
    assert watch.headers == {"x-robinhood-api-version": "9.9.9",
                             "x-hyper-ex": "enabled"}


def test_watch_takes_the_token_answer_from_a_post_only():
    watch = login.Watch()
    # A CORS preflight answers the same URL first, with an empty body.
    watch._on_response(Resp(TOKEN_URL, 200, None, method="OPTIONS"))
    assert watch.token is None and watch.error is None
    watch._on_response(Resp(TOKEN_URL, 200, {"access_token": "t2"}))
    assert watch.token == "t2"


def test_the_challenge_403_is_not_a_refusal_but_a_400_is():
    watch = login.Watch()
    watch._on_response(Resp(TOKEN_URL, 403,
                            {"verification_workflow": {"id": "w"}}))
    assert watch.error is None
    watch._on_response(Resp(TOKEN_URL, 400, {"detail": "Bad credentials."}))
    assert watch.error == "Bad credentials."


@pytest.mark.parametrize("status, error", [
    (429, "HTTP 429"), (502, "HTTP 502"),
    # The challenge's own status: the challenge screen tells.
    (403, None),
])
def test_a_token_answer_without_json_is_a_refusal_by_its_status(status, error):
    watch = login.Watch()
    watch._on_response(Resp(TOKEN_URL, status, None))
    assert watch.error == error and watch.token is None


def test_watch_records_the_workflow_screen_and_the_challenge_answer():
    watch = login.Watch()
    url = "https://identi.robinhood.com/idl/v1/workflow/w/"
    watch._on_response(Resp(url, 200, {"route": {"replace": {"screen": {
        "name": "SMS_CHALLENGE", "smsChallengeScreenParams": {
            "sheriffChallenge": {"remainingAttempts": 3}}}}}}, method="PATCH"))
    assert watch.screen == "SMS_CHALLENGE"
    assert watch.challenge == {"remainingAttempts": 3}
    watch._on_response(Resp("https://api.robinhood.com/challenge/c/respond/",
                            200, {"status": "validated",
                                  "remaining_attempts": 2}))
    assert (watch.outcome, watch.attempts_left) == ("validated", 2)


def test_a_dropped_token_is_never_offered_again():
    watch = login.Watch()
    watch.offer("t")
    watch.drop("t")
    watch.offer("t")
    assert watch.token is None and watch.seen == {"t"}


# --- the stub app ---------------------------------------------------------

class Locator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    def count(self):
        return 1 if self.selector in self.page.present else 0

    def is_visible(self, timeout=None):
        return self.selector in self.page.present

    def is_enabled(self, timeout=None):
        return True

    def click(self, timeout=None):
        # A click on a field only focuses it; a submit button submits.
        if self.selector in (rh.SEL_SUBMIT, rh.SEL_CODE_SUBMIT):
            self.page.submit(self.selector)

    def press(self, key, timeout=None):
        if key == "Enter":
            self.page.submit(self.selector)

    def fill(self, value, timeout=None):
        if self.page.unfillable == self.selector:
            return
        self.page.values[self.selector] = value

    def input_value(self, timeout=None):
        return self.page.values.get(self.selector, "")

    def inner_text(self, timeout=None):
        return self.page.texts.get(self.selector, "")


class App:
    """A stub page acting as the app: the sign-in form, the SMS dialog
    and the data API, driven through the run's own Watch.

    * `signs_out` — the form shows although the token still reads the API
      (DESIGN.md §G).
    * `unsure` — per token, how many probes answer HTTP 500 before its own
      answer.
    * `early` — bearers the app's own calls carry as it opens, sent again
      once the form is submitted.
    * `drop_answers` — the code submits (counted from 1) whose challenge
      answer never reaches the watch.
    """

    def __init__(self, watch, *, stored=None, signed_in=False, form=True,
                 signs_out=False, screen="SMS_CHALLENGE",
                 refuse_password=False, wrong_codes=0, unsure=None,
                 early=(), drop_answers=()):
        self.watch = watch
        self.stored = stored
        self.good = {GOOD} if signed_in else set()
        self.form = form
        self.signs_out = signs_out
        self.screen = screen
        self.refuse_password = refuse_password
        self.wrong_codes = wrong_codes
        self.unsure = dict(unsure or {})
        self.early = early
        self.drop_answers = set(drop_answers)
        self.attempts = 3
        self.code_submits = 0
        self.present: set[str] = set()
        self.values: dict[str, str] = {}
        self.texts: dict[str, str] = {}
        self.submits: list[str] = []
        self.fetches: list[tuple[str, str]] = []
        self.events: list[tuple[str, str]] = []
        self.unfillable = None

    def goto(self, url, **kw):
        self._calls_with(self.early)
        if self.form and (self.signs_out or not self.good):
            self.present |= {rh.SEL_EMAIL, rh.SEL_PASSWORD, rh.SEL_SUBMIT}

    def _calls_with(self, tokens):
        for token in tokens:
            self.watch._on_request(Req("https://api.robinhood.com/accounts/",
                                       {"authorization": f"Bearer {token}"}))

    def locator(self, selector):
        return Locator(self, selector)

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, script, arg=None):
        if "localStorage" in script:
            return self.stored
        url, headers = arg
        token = rh.bearer_from_header(headers["authorization"])
        self.fetches.append((url, token))
        self.events.append(("fetch", token))
        if self.unsure.get(token, 0) > 0:
            self.unsure[token] -= 1
            return {"status": 500, "text": ""}
        if token in self.good:
            return {"status": 200, "text": json.dumps({"results": []})}
        return {"status": 401, "text": "{}"}

    def submit(self, selector):
        self.submits.append(selector)
        self.events.append(("submit", selector))
        if selector in (rh.SEL_SUBMIT, rh.SEL_PASSWORD):
            self._calls_with(self.early)
            if self.refuse_password:
                self.watch.error = "Unable to log in with provided credentials."
                return
            self.watch.screen = self.screen
            if self.screen == "SMS_CHALLENGE":
                self.watch.challenge = {"remainingAttempts": self.attempts}
                self.present |= {rh.SEL_CODE, rh.SEL_CODE_SUBMIT}
            else:
                self.watch.challenge = None
        elif selector in (rh.SEL_CODE_SUBMIT, rh.SEL_CODE):
            self.code_submits += 1
            answered = self.code_submits not in self.drop_answers
            if self.wrong_codes:
                self.wrong_codes -= 1
                self.attempts -= 1
                if answered:
                    self.watch.outcome = "issued"
                    self.watch.attempts_left = self.attempts
                return
            if answered:
                self.watch.outcome = login.VALIDATED
            self.good.add(GOOD)
            self.stored = json.dumps({"access_token": GOOD})


def _args(tmp_path, *, with_credentials=True, debug=False):
    env = tmp_path / "trumpaccount.env"
    if with_credentials:
        env.write_text(f"TRUMPACCOUNT_USERNAME='{USERNAME}'\n"
                       f"TRUMPACCOUNT_PASSWORD='{PASSWORD}'\n",
                       encoding="utf-8")
    return SimpleNamespace(env_file=env, debug=debug,
                           screenshot_dir=tmp_path / "debug")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    with mock.patch.dict("os.environ"):
        for name in (*login.USER_ENVS, login.PASS_ENV):
            monkeypatch.delenv(name, raising=False)
        yield


@pytest.fixture
def fast(monkeypatch):
    for name in ("FORM_TIMEOUT_S", "CHALLENGE_SCREEN_TIMEOUT_S",
                 "CODE_RESULT_TIMEOUT_S", "TOKEN_GRACE_S"):
        monkeypatch.setattr(login, name, 0.2)
    monkeypatch.setattr(login, "PROBE_RETRY_S", 0.01)


def _auth(tmp_path, app, *, interactive=True, codes=(CODE,), cli_mfa=True,
          dry_run=False, mfa_timeout=1, args=None):
    answers = iter(codes)
    return login.authenticate(
        SimpleNamespace(), app, app.watch, args=args or _args(tmp_path),
        cli_mfa=cli_mfa, interactive=interactive, dry_run=dry_run,
        mfa_timeout=mfa_timeout, read_code=lambda: next(answers))


def _probes_of(app, token):
    return sum(1 for _, t in app.fetches if t == token)


# --- reads in the page ----------------------------------------------------

def test_api_refuses_to_send_the_bearer_off_the_api_hosts():
    app = App(login.Watch(), signed_in=True)
    api = login.Api(None, app, GOOD)
    with pytest.raises(ValueError):
        api.get_json("https://bucket.s3.amazonaws.com/doc.pdf")
    assert app.fetches == []


def test_api_raises_on_a_refused_bearer():
    app = App(login.Watch())
    with pytest.raises(rh.BearerEnded):
        login.Api(None, app, STALE).get_json(rh.accounts_url())


def test_a_document_link_off_s3_is_never_fetched():
    gets = []
    context = SimpleNamespace(request=SimpleNamespace(
        get=lambda url, **kw: gets.append(url)))
    with pytest.raises(ValueError):
        login.Api(context, None, GOOD).fetch_document(
            "https://elsewhere.example/doc.pdf")
    assert gets == []


def test_api_sends_the_api_version_to_api_only():
    api = login.Api(None, None, GOOD, {"x-robinhood-api-version": "9.9.9",
                                       "x-hyper-ex": "enabled"})
    on_api = api._headers("https://api.robinhood.com/orders/")
    on_bonfire = api._headers("https://bonfire.robinhood.com/rad/statements")
    assert on_api["x-robinhood-api-version"] == "9.9.9"
    assert "x-robinhood-api-version" not in on_bonfire
    assert on_bonfire["authorization"] == f"Bearer {GOOD}"


@pytest.mark.parametrize("answer, verdict", [
    ((200, {"results": []}), True),
    ((200, {"detail": "x"}), None),
    ((500, None), None),
])
def test_probe_verdicts(answer, verdict):
    api = SimpleNamespace(get_json=lambda url: answer)
    assert login.probe(lambda token: api, "t") is verdict


def test_probe_without_a_token_or_on_a_refusal_is_false():
    def refused(url):
        raise rh.BearerEnded("HTTP 401")
    assert login.probe(lambda token: None, None) is False
    assert login.probe(lambda token: SimpleNamespace(get_json=refused),
                       "t") is False


# --- the sign-in ----------------------------------------------------------

def test_a_stored_session_is_reused_without_the_form(tmp_path, caplog):
    watch = login.Watch()
    app = App(watch, stored=json.dumps({"access_token": GOOD}), signed_in=True)
    caplog.set_level(logging.INFO)
    assert _auth(tmp_path, app) == GOOD
    assert app.submits == [] and app.values == {}
    assert "opened signed in" in caplog.text
    # The credentials are read only where the form is filled.
    assert "pre-fill" not in caplog.text and login.PASS_ENV not in os.environ


def test_a_stored_token_the_probe_could_not_check_is_probed_again_first(
        tmp_path, fast):
    # The form shows, but no SMS is spent while the stored token may live.
    app = App(login.Watch(), stored=json.dumps({"access_token": GOOD}),
              signed_in=True, signs_out=True, unsure={GOOD: 1})
    assert _auth(tmp_path, app) == GOOD
    assert app.submits == [] and _probes_of(app, GOOD) == 2


def test_a_stored_token_the_probe_never_checks_is_no_verdict(tmp_path, fast):
    app = App(login.Watch(), stored=json.dumps({"access_token": STALE}),
              unsure={STALE: 10**6})
    with pytest.raises(TimeoutError, match="no verdict"):
        _auth(tmp_path, app)
    assert app.submits == [] and app.values == {}


def test_a_stale_stored_token_goes_on_with_the_form_and_the_code(tmp_path):
    watch = login.Watch()
    app = App(watch, stored=json.dumps({"access_token": STALE}))
    assert _auth(tmp_path, app) == GOOD
    assert app.values[rh.SEL_EMAIL] == USERNAME
    assert app.values[rh.SEL_PASSWORD] == PASSWORD
    assert app.values[rh.SEL_CODE] == CODE
    assert app.submits == [rh.SEL_SUBMIT, rh.SEL_CODE_SUBMIT]
    # The stale token was probed once, before the form, and never again.
    assert _probes_of(app, STALE) == 1


def test_no_token_seen_before_the_submit_is_probed_while_the_challenge_is_open(
        tmp_path):
    # Two bearers ride the app's calls as it opens; the second replaces the
    # first before any probe, is refused, and the form shows. The app sends
    # the first again after the submit.
    app = App(login.Watch(), early=("old-token", STALE))
    assert _auth(tmp_path, app) == GOOD
    assert _probes_of(app, "old-token") == 0
    start = app.events.index(("submit", rh.SEL_SUBMIT))
    end = app.events.index(("submit", rh.SEL_CODE_SUBMIT))
    assert [e for e in app.events[start:end] if e[0] == "fetch"] == []


def test_without_a_terminal_nothing_is_submitted(tmp_path):
    app = App(login.Watch())
    with pytest.raises(login.NeedsPerson, match="no terminal"):
        _auth(tmp_path, app, interactive=False)
    assert app.submits == [] and app.values == {}


@pytest.mark.parametrize("cli_mfa", [True, False], ids=["download",
                                                         "vnc-login"])
def test_a_dry_run_never_signs_in(tmp_path, cli_mfa):
    app = App(login.Watch())
    with pytest.raises(login.NeedsPerson, match="dry run") as raised:
        _auth(tmp_path, app, cli_mfa=cli_mfa, dry_run=True)
    assert "terminal" not in str(raised.value)
    assert app.submits == [] and app.values == {}


def test_a_dry_run_walks_a_live_session(tmp_path):
    app = App(login.Watch(), stored=json.dumps({"access_token": GOOD}),
              signed_in=True)
    assert _auth(tmp_path, app, dry_run=True) == GOOD


def test_a_refused_code_is_asked_for_again(tmp_path, caplog):
    app = App(login.Watch(), wrong_codes=1)
    caplog.set_level(logging.INFO)
    assert _auth(tmp_path, app, codes=("000000", CODE)) == GOOD
    assert app.submits == [rh.SEL_SUBMIT, rh.SEL_CODE_SUBMIT, rh.SEL_CODE_SUBMIT]
    assert "not accepted" in caplog.text and "attempt(s) left" in caplog.text


def test_codes_run_out_with_the_attempts(tmp_path, fast):
    app = App(login.Watch(), wrong_codes=5)
    assert _auth(tmp_path, app, codes=["000000"] * 5) is None
    # The challenge allows three attempts, and its own count ends them.
    assert app.submits.count(rh.SEL_CODE_SUBMIT) == 3


def test_a_dropped_challenge_answer_never_reads_an_earlier_count(
        tmp_path, fast):
    # The answer to the last allowed code never reaches the watch: the
    # count the code before it left is not taken for this one's.
    app = App(login.Watch(), wrong_codes=5, drop_answers={3})
    assert _auth(tmp_path, app, codes=["000000"] * 5) is None
    assert app.submits.count(rh.SEL_CODE_SUBMIT) == 3


def test_an_accepted_code_returns_only_a_token_the_probe_confirms(
        tmp_path, fast, caplog):
    app = App(login.Watch(), unsure={GOOD: 10**6})
    assert _auth(tmp_path, app, mfa_timeout=0) is None
    assert _probes_of(app, GOOD) >= 1
    # The challenge was answered: no second code is asked for.
    assert app.submits.count(rh.SEL_CODE_SUBMIT) == 1
    assert "accepted the code" in caplog.text


def test_a_check_not_driven_here_stops_the_run(tmp_path, caplog):
    app = App(login.Watch(), screen="SELFIE")
    assert _auth(tmp_path, app) is None
    assert "vnc-login" in caplog.text and "SELFIE" in caplog.text
    assert rh.SEL_CODE not in app.values


def test_the_apps_refusal_ends_the_sign_in_verbatim(tmp_path, caplog):
    app = App(login.Watch(), refuse_password=True)
    assert _auth(tmp_path, app) is None
    assert "Unable to log in with provided credentials." in caplog.text
    assert PASSWORD not in caplog.text


def test_missing_credentials_stop_before_the_form(tmp_path, caplog):
    app = App(login.Watch())
    assert _auth(tmp_path, app,
                 args=_args(tmp_path, with_credentials=False)) is None
    assert app.submits == []


def test_a_fill_that_does_not_stick_is_never_submitted(tmp_path):
    app = App(login.Watch())
    app.unfillable = rh.SEL_PASSWORD
    assert _auth(tmp_path, app) is None
    assert app.submits == []


def test_a_form_that_never_shows_raises(tmp_path, fast):
    app = App(login.Watch(), form=False)
    with pytest.raises(TimeoutError):
        _auth(tmp_path, app)


@pytest.mark.parametrize("debug", [False, True])
def test_vnc_login_waits_for_a_hand_signed_session(tmp_path, debug):
    app = App(login.Watch())
    app.stored = None

    ticks = iter(range(1000))

    def wait(ms):
        if next(ticks) == 3:
            app.good.add(GOOD)
            app.stored = json.dumps({"access_token": GOOD})
    app.wait_for_timeout = wait
    assert _auth(tmp_path, app, cli_mfa=False,
                 args=_args(tmp_path, debug=debug)) == GOOD
    assert app.submits == [] and app.values == {}
    # The env file is read only for the captures' mask.
    assert (login.PASS_ENV in os.environ) is debug


# --- the verbs, on a stub browser ----------------------------------------

@pytest.fixture
def browser(monkeypatch):
    """Points the verbs' browser at a stub app, returned for setup."""
    app = App(login.Watch())

    @contextlib.contextmanager
    def camoufox(profile_dir, fresh=False):
        yield SimpleNamespace(on=lambda *a: None), app

    monkeypatch.setattr(login, "camoufox", camoufox)
    return app


@pytest.mark.parametrize("signed_in, signs_out, verdict", [
    (True, False, 0),
    (False, False, 1),
    # The token still reads, but the app shows the form: it signed out.
    (True, True, 1),
], ids=["alive", "form", "signed-out"])
def test_check_reports_the_form_over_the_probe(tmp_path, browser, signed_in,
                                               signs_out, verdict):
    if signed_in:
        browser.stored = json.dumps({"access_token": GOOD})
        browser.good = {GOOD}
    browser.signs_out = signs_out
    assert login.run_check(SimpleNamespace(profile_dir=tmp_path)) == verdict
    assert browser.submits == []


def test_check_without_a_form_or_a_session_is_no_verdict(tmp_path, browser,
                                                        fast, caplog):
    browser.form = False
    assert login.run_check(SimpleNamespace(profile_dir=tmp_path)) == 3
    assert "neither a session nor the sign-in form" in caplog.text


def test_check_whose_browser_fails_is_no_verdict(tmp_path, monkeypatch,
                                                 caplog):
    @contextlib.contextmanager
    def camoufox(profile_dir, fresh=False):
        raise RuntimeError("no display")
        yield

    monkeypatch.setattr(login, "camoufox", camoufox)
    assert login.run_check(SimpleNamespace(profile_dir=tmp_path)) == 3
    assert "could not run (RuntimeError: no display)" in caplog.text


def _fetch(tmp_path, browser, monkeypatch, walk) -> int:
    """A download on a live session, with `walk` in place of the fetch."""
    browser.stored = json.dumps({"access_token": GOOD})
    browser.good = {GOOD}
    monkeypatch.setattr(login.sys, "stdin",
                        SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(login.download, "walk", walk)
    return login.main(["--bronze-dir", str(tmp_path),
                       "--env-file", str(tmp_path / "none.env"),
                       "--profile-dir", str(tmp_path / "profile")])


@pytest.mark.parametrize("short, code", [(False, 0), (True, 4)],
                         ids=["whole", "short"])
def test_a_fetch_exits_by_whether_it_came_back_short(
        tmp_path, browser, monkeypatch, caplog, short, code):
    def walk(api, bronze_dir, **kw):
        assert api.token == GOOD
        return {"run_dir": str(bronze_dir / "run"), "short": short}

    caplog.set_level(logging.INFO)
    assert _fetch(tmp_path, browser, monkeypatch, walk) == code
    assert "fetch done" in caplog.text
    assert ("came back short" in caplog.text) is short
    assert browser.submits == []


@pytest.mark.parametrize("raised, text", [
    (rh.BearerEnded("HTTP 401"), "ended the session mid-run"),
    (RuntimeError("could not read the account list (HTTP 500)"),
     "the run failed: RuntimeError: could not read the account list"),
], ids=["bearer-ended", "error"])
def test_a_fetch_that_cannot_finish_exits_1(tmp_path, browser, monkeypatch,
                                            caplog, raised, text):
    def walk(api, bronze_dir, **kw):
        raise raised

    assert _fetch(tmp_path, browser, monkeypatch, walk) == 1
    assert text in caplog.text and "fetch done" not in caplog.text


def test_a_dry_run_at_a_terminal_exits_6_and_says_why(tmp_path, browser,
                                                      monkeypatch, caplog):
    monkeypatch.setattr(login.sys, "stdin",
                        SimpleNamespace(isatty=lambda: True))
    assert login.main(["--dry-run", "--bronze-dir", str(tmp_path),
                       "--env-file", str(tmp_path / "none.env"),
                       "--profile-dir", str(tmp_path / "profile")]) == 6
    assert "dry run never signs in" in caplog.text
    assert "no terminal" not in caplog.text
    assert browser.submits == []


# --- flags ----------------------------------------------------------------

def test_parse_args_defaults():
    args = login.parse_args([])
    assert args.cli_mfa and not args.check and not args.dry_run
    assert args.mfa_timeout == 300 and args.bronze_dir is None


def test_no_password_flag_exists():
    with pytest.raises(SystemExit):
        login.parse_args(["--password", "x"])


def test_a_sign_in_without_a_bronze_dir_is_refused():
    assert login.main([]) == 2


@pytest.mark.parametrize("flag", ["--check", "--dry-run"])
def test_fresh_is_refused_with_a_walk_of_the_stored_session(tmp_path, flag):
    assert login.main([flag, "--fresh", "--bronze-dir", str(tmp_path)]) == 2
