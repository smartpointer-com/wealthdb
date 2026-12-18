"""
Login-flow guards (see DESIGN.md §3.1, "Failure discipline"): page
classification gates every advance click, clicks are budgeted and
progress-verified, the 2FA challenge is a hard barrier with at most one
code submission per run, and the gateway's terminal notice route stops
every wait loop immediately. Synthetic URLs and DOM only.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import login  # noqa: E402
import oauth_landmarks as lm  # noqa: E402


CALLBACK = "https://127.0.0.1:8182"
NOTICE = "https://sws-gateway.schwab.com/ui/host/#/information/12345"
PLACEHOLDER = "https://sws-gateway.schwab.com/ui/host/#/placeholder"


# ============================================================
# Fakes: just enough Playwright surface for the classifier
# ============================================================

class FakeLocator:
    def __init__(self, page, present, visible=True):
        self._page = page
        self._present = present
        self._visible = visible
        self.sel = None

    @property
    def first(self):
        return self

    def count(self):
        return 1 if self._present else 0

    def is_visible(self, timeout=None):
        return self._present and self._visible

    def click(self, timeout=None):
        self._page.clicked.append(self.sel)

    def fill(self, value):
        self._page.filled.append(value)

    def press(self, key):
        self._page.pressed.append(key)

    def inner_text(self, timeout=None):
        return self._page.body_text


class FakePage:
    """A page with a URL, visible selectors, visible text snippets, and
    a structural signature that tests mutate to simulate page changes."""

    def __init__(self, url, selectors=(), texts=(), body_text="",
                 alerts=()):
        self.url = url
        self.selectors = set(selectors)
        self.texts = tuple(texts)
        self.body_text = body_text
        self.alerts = list(alerts)
        self.struct = "struct-0"
        self.frames = []
        self.clicked = []
        self.filled = []
        self.pressed = []

    def evaluate(self, js):
        if "location.href" in js:
            return self.url
        if "innerText" in js:
            return self.body_text
        if "role=\"alert\"" in js or "role=\\\"alert\\\"" in js \
                or "alerts" in js:
            return {"alerts": list(self.alerts), "other": []}
        return self.struct

    def locator(self, sel):
        loc = FakeLocator(self, sel in self.selectors)
        loc.sel = sel
        return loc

    def get_by_text(self, text, exact=False):
        return FakeLocator(self, any(text in t for t in self.texts))


# ============================================================
# oauth_landmarks URL shapes
# ============================================================

@pytest.mark.parametrize("url", [
    NOTICE,
    "https://sws-gateway-nr.schwab.com/ui/host/#/information/999",
    "https://sws-gateway.schwab.com/ui/host/#/information",
])
def test_notice_route_family_matches(url):
    assert lm.is_gateway_notice_url(url)


@pytest.mark.parametrize("url", [
    PLACEHOLDER,
    CALLBACK + "/?code=synthetic",
    "https://api.schwabapi.com/v1/oauth/authorize?x=1",
    "https://evil.example/#/information/1",
    "",
])
def test_non_notice_urls_do_not_match(url):
    assert not lm.is_gateway_notice_url(url)


def test_looks_locked():
    assert lm.looks_locked("Your account is locked. Please contact us.")
    # The live lockout wording (identity-verification lock).
    assert lm.looks_locked(
        "For your protection, we need to verify your identity before "
        "proceeding. Please call for assistance.")
    # The generic problem-logging-in wording is NOT a lockout marker.
    assert not lm.looks_locked("There's a problem logging you in.")
    assert not lm.looks_locked("Select your Schwab accounts to link")


# ============================================================
# classify_page
# ============================================================

def test_classify_callback():
    page = FakePage(CALLBACK + "/?code=synthetic")
    assert login.classify_page(page, CALLBACK) == "callback"


def test_classify_notice():
    page = FakePage(NOTICE)
    assert login.classify_page(page, CALLBACK) == "notice"


def test_classify_mfa():
    page = FakePage(PLACEHOLDER, selectors={"#placeholderCode"})
    assert login.classify_page(page, CALLBACK) == "mfa"


def test_classify_consent_pages():
    for heading, expected in ((lm.TERMS_HEADING, "terms"),
                              (lm.ACCOUNT_LINK_HEADING, "account-link"),
                              (lm.REVIEW_HEADING, "review")):
        page = FakePage("https://example.schwab.com/consent",
                        texts=[heading])
        assert login.classify_page(page, CALLBACK) == expected


def test_classify_login_form():
    page = FakePage("https://api.schwabapi.com/v1/oauth/authorize",
                    selectors={"#passwordInput"})
    assert login.classify_page(page, CALLBACK) == "login"


def test_classify_unknown():
    page = FakePage("https://sws-gateway.schwab.com/ui/host/#/other")
    assert login.classify_page(page, CALLBACK) == "unknown"


def test_notice_beats_a_lingering_mfa_input():
    page = FakePage(NOTICE, selectors={"#placeholderCode"})
    assert login.classify_page(page, CALLBACK) == "notice"


def test_challenge_beats_a_consent_heading():
    page = FakePage(PLACEHOLDER, selectors={"#placeholderCode"},
                    texts=[lm.TERMS_HEADING])
    assert login.classify_page(page, CALLBACK) == "mfa"


# ============================================================
# AdvanceGuard
# ============================================================

@pytest.fixture()
def clock(monkeypatch):
    t = [0.0]
    monkeypatch.setattr(login.time, "monotonic", lambda: t[0])
    monkeypatch.setattr(login.time, "sleep", lambda s: None)
    return t


def test_guard_allows_click_only_after_page_change(clock):
    guard = login.AdvanceGuard()
    guard.observe("terms", "sig-a")
    assert guard.may_click()
    guard.record_click()
    guard.observe("terms", "sig-a")
    assert not guard.may_click()          # unchanged page: never re-click
    guard.observe("account-link", "sig-b")
    assert guard.may_click()              # page moved: next click allowed


def test_guard_click_budget_is_hard(clock):
    guard = login.AdvanceGuard()
    for n in range(login.AdvanceGuard.CLICK_BUDGET):
        guard.observe("terms", f"sig-{n}")
        assert guard.may_click()
        guard.record_click()
    guard.observe("terms", "sig-final")
    with pytest.raises(login.LoginFlowError, match="budget"):
        guard.may_click()


def test_guard_raises_on_a_stalled_page(clock):
    guard = login.AdvanceGuard()
    guard.observe("unknown", "sig-a")
    clock[0] = login.AdvanceGuard.STALL_LIMIT_S + 1
    with pytest.raises(login.LoginFlowError, match="stopped changing"):
        guard.observe("unknown", "sig-a")


# ============================================================
# _drive_consent: classification-gated clicking
# ============================================================

ADVANCE = "button:has-text('Continue')"


def test_no_click_on_a_challenge_page(clock):
    # The forbidden shape: 2FA challenge showing, its own Continue button
    # visible and matching the advance candidates. Must never be clicked.
    page = FakePage(PLACEHOLDER, selectors={"#placeholderCode", ADVANCE})
    guard = login.AdvanceGuard()
    for _ in range(5):
        login._drive_consent(page, guard, CALLBACK)
    assert page.clicked == []


def test_no_click_on_login_or_unknown_pages(clock):
    for page in (
        FakePage("https://api.schwabapi.com/v1/oauth/authorize",
                 selectors={"#passwordInput", ADVANCE}),
        FakePage("https://sws-gateway.schwab.com/ui/host/#/other",
                 selectors={ADVANCE}),
    ):
        login._drive_consent(page, login.AdvanceGuard(), CALLBACK)
        assert page.clicked == []


def test_consent_page_clicked_once_until_it_changes(clock):
    page = FakePage("https://example.schwab.com/consent",
                    texts=[lm.TERMS_HEADING], selectors={ADVANCE})
    guard = login.AdvanceGuard()
    for _ in range(4):
        login._drive_consent(page, guard, CALLBACK)
    assert page.clicked == [ADVANCE]      # one click, not one per poll
    page.struct = "struct-1"              # the click finally took effect
    page.texts = (lm.ACCOUNT_LINK_HEADING,)
    login._drive_consent(page, guard, CALLBACK)
    assert page.clicked == [ADVANCE, ADVANCE]


# ============================================================
# _wait_for_mfa_input / _wait_for_callback terminal states
# ============================================================

def test_wait_for_mfa_input_raises_on_notice(clock):
    page = FakePage(NOTICE, selectors={"#msgLabel"},
                    body_text="Account locked. Please call.")
    with pytest.raises(login.TerminalPageError) as ei:
        login._wait_for_mfa_input(page, 5, CALLBACK)
    assert ei.value.locked
    assert "Account locked. Please call." in ei.value.page_text


def test_notice_message_falls_back_to_body_text(clock, monkeypatch):
    # No message container ever renders: after the settle window the
    # whole-body text is still reported verbatim.
    page = FakePage(NOTICE, body_text="Some notice text.")

    def tick():
        clock[0] += 1.0
        return clock[0]
    monkeypatch.setattr(login.time, "monotonic", tick)
    assert login._notice_message(page) == "Some notice text."


def test_wait_for_mfa_input_returns_mfa_locator(clock):
    page = FakePage(PLACEHOLDER, selectors={"#placeholderCode"})
    state, loc = login._wait_for_mfa_input(page, 5, CALLBACK)
    assert state == "mfa" and loc is not None


def test_wait_for_mfa_input_reports_a_skipped_challenge(clock):
    page = FakePage("https://example.schwab.com/consent",
                    texts=[lm.TERMS_HEADING])
    assert login._wait_for_mfa_input(page, 5, CALLBACK) == ("consent", None)


def test_wait_for_mfa_input_timeout_is_terminal(clock, monkeypatch):
    # A timeout must never be read as "no 2FA needed".
    page = FakePage("https://sws-gateway.schwab.com/ui/host/#/other")

    def tick():
        clock[0] += 1.0
        return clock[0]
    monkeypatch.setattr(login.time, "monotonic", tick)
    with pytest.raises(login.LoginFlowError, match="unrecognized"):
        login._wait_for_mfa_input(page, 3, CALLBACK)


LOGIN_FORM = "https://api.schwabapi.com/v1/oauth/authorize"


def _ticking(clock, monkeypatch, step=1.0):
    """Each look at the clock moves it on by `step` seconds."""
    def tick():
        clock[0] += step
        return clock[0]
    monkeypatch.setattr(login.time, "monotonic", tick)


def test_a_refused_sign_in_ends_the_wait_with_schwabs_words(clock,
                                                            monkeypatch):
    # The form is still up after the grace time and shows an error that
    # was not there before the submit: Schwab's answer, not a timeout.
    page = FakePage(LOGIN_FORM, selectors={"#passwordInput"},
                    alerts=["The login ID or password is not valid."])
    _ticking(clock, monkeypatch)
    with pytest.raises(login.LoginFlowError, match="refused the sign-in") as ei:
        login._wait_for_mfa_input(page, 300, CALLBACK, errors_before="")
    assert ei.value.page_text == "The login ID or password is not valid."
    assert clock[0] < 60


def test_an_error_text_inside_the_grace_time_is_not_a_refusal(clock,
                                                              monkeypatch):
    # The clock stands still, so the grace time never passes: the form
    # with an error text is not read as an answer yet.
    page = FakePage(LOGIN_FORM, selectors={"#passwordInput"},
                    alerts=["The login ID or password is not valid."])
    calls = []

    def stop_after_three(_s):
        calls.append(1)
        if len(calls) >= 3:
            clock[0] = 10_000
    monkeypatch.setattr(login.time, "sleep", stop_after_three)
    with pytest.raises(login.LoginFlowError, match="unrecognized"):
        login._wait_for_mfa_input(page, 300, CALLBACK, errors_before="",
                                  grace_s=20_000)
    assert len(calls) == 3


def test_a_text_the_form_showed_before_the_submit_is_no_refusal(
        clock, monkeypatch):
    # A notice that stood on the form before the submit says nothing
    # about it: the wait runs to its timeout, as for a form with no text.
    notice = "Never share your password."
    page = FakePage(LOGIN_FORM, selectors={"#passwordInput"},
                    alerts=[notice])
    _ticking(clock, monkeypatch)
    with pytest.raises(login.LoginFlowError, match="unrecognized"):
        login._wait_for_mfa_input(page, 30, CALLBACK, errors_before=notice)
    assert clock[0] >= 30


def test_a_sign_in_form_without_an_error_waits_to_the_timeout(clock,
                                                              monkeypatch):
    page = FakePage(LOGIN_FORM, selectors={"#passwordInput"})
    _ticking(clock, monkeypatch)
    with pytest.raises(login.LoginFlowError, match="unrecognized"):
        login._wait_for_mfa_input(page, 30, CALLBACK)
    assert clock[0] >= 30


def test_an_unknown_page_with_an_error_text_waits_to_the_timeout(
        clock, monkeypatch):
    # Only the sign-in form's own error ends the wait early.
    page = FakePage("https://sws-gateway.schwab.com/ui/host/#/other",
                    alerts=["Something went wrong."])
    _ticking(clock, monkeypatch)
    with pytest.raises(login.LoginFlowError, match="unrecognized"):
        login._wait_for_mfa_input(page, 30, CALLBACK)
    assert clock[0] >= 30


def test_the_2fa_page_after_a_slow_sign_in_is_still_found(clock,
                                                          monkeypatch):
    # The form stays up past the grace time with no new text, then the
    # challenge comes: the code input is returned as ever.
    page = FakePage(LOGIN_FORM, selectors={"#passwordInput"})
    looks = []

    def tick():
        clock[0] += 1.0
        looks.append(1)
        if clock[0] > 20:
            page.url = PLACEHOLDER
            page.selectors = {"#placeholderCode"}
        return clock[0]
    monkeypatch.setattr(login.time, "monotonic", tick)
    state, loc = login._wait_for_mfa_input(page, 300, CALLBACK)
    assert state == "mfa" and loc is not None


def test_wait_for_callback_raises_on_notice(clock):
    page = FakePage(NOTICE, selectors={"#msgLabel"},
                    body_text="Account locked.")
    with pytest.raises(login.TerminalPageError):
        login._wait_for_callback(page, [], CALLBACK, timeout_s=5,
                                 drive=True)


# ============================================================
# _attempt_cli_mfa: one credential submit, at most one 2FA submit
# ============================================================

def _args(**over):
    ns = types.SimpleNamespace(mfa_page_timeout=5.0, callback_url=CALLBACK)
    for k, v in over.items():
        setattr(ns, k, v)
    return ns


def _wire(monkeypatch, *, state=("mfa", "LOC"), code="123456",
          outcome="advanced", error_text="", submits=("click", "click")):
    """_attempt_cli_mfa over stubs. `submits` are what the login submit
    and the 2FA submit return, in turn."""
    calls = {"clicked": [], "fields": [], "prompts": 0}
    results = iter(submits)

    def submit_once(page, candidates, *, field=None, what):
        calls["clicked"].append(tuple(candidates))
        calls["fields"].append(field)
        return next(results)

    monkeypatch.setattr(login, "_submit_once", submit_once)
    loc = FakeLocator(FakePage("x"), True)
    resolved = (state[0], loc if state[1] == "LOC" else None)
    monkeypatch.setattr(login, "_wait_for_mfa_input",
                        lambda p, t, cb, **_kw: resolved)

    def prompt():
        calls["prompts"] += 1
        return code

    monkeypatch.setattr(login, "_prompt_for_mfa_code", prompt)
    monkeypatch.setattr(login, "_verify_mfa_outcome",
                        lambda p, cb: outcome)
    monkeypatch.setattr(login, "_visible_error_text", lambda p: error_text)
    monkeypatch.setattr(login, "_visible_page_text",
                        lambda p, limit=600: "")
    return calls, loc


def test_happy_path_submits_the_code_once(monkeypatch):
    calls, loc = _wire(monkeypatch)
    login._attempt_cli_mfa(FakePage(PLACEHOLDER), _args(),
                           form_filled=True)
    # Two clicks total: login submit + MFA continue. Nothing else.
    assert [c[0] for c in calls["clicked"]] == [
        lm.LOGIN_SUBMIT_CANDIDATES[0], lm.MFA_CONTINUE_BUTTON_CANDIDATES[0]]
    # Enter in the code input stands in for a missing Continue button.
    assert calls["fields"] == [None, loc]
    assert calls["prompts"] == 1


def test_an_unsubmittable_code_is_terminal(monkeypatch):
    calls, _ = _wire(monkeypatch, submits=("click", None))
    with pytest.raises(login.LoginFlowError,
                       match="could not submit the 2FA code"):
        login._attempt_cli_mfa(FakePage(PLACEHOLDER), _args(),
                               form_filled=True)
    assert calls["prompts"] == 1
    assert len(calls["clicked"]) == 2


def test_submit_once_clicks_a_candidate_else_presses_enter(monkeypatch):
    seen = {}

    def submit_once(choices, *, what, timeout_ms):
        seen.update(choices=choices, what=what, timeout_ms=timeout_ms)
        return "enter"

    monkeypatch.setattr(login.loginform, "submit_once", submit_once)
    page, field = FakePage("x"), object()
    got = login._submit_once(page, ("#a", "#b"), field=field,
                             what="the 2FA code")
    assert got == "enter"
    assert [(c.sel, g) for c, g in seen["choices"][:2]] == [
        ("#a", "click"), ("#b", "click")]
    assert seen["choices"][2] == (field, "enter")
    assert (seen["what"], seen["timeout_ms"]) == ("the 2FA code", 10_000)
    login._submit_once(page, ("#a",), what="the sign-in form")
    assert [g for _, g in seen["choices"]] == ["click"]


def test_empty_code_is_terminal_before_any_submission(monkeypatch):
    calls, loc = _wire(monkeypatch, code="")
    with pytest.raises(login.LoginFlowError, match="no 2FA code"):
        login._attempt_cli_mfa(FakePage(PLACEHOLDER), _args(),
                               form_filled=True)
    assert len(calls["clicked"]) == 1     # only the login submit


def test_rejected_code_is_terminal_with_schwabs_words(monkeypatch):
    calls, loc = _wire(monkeypatch, outcome="rejected",
                       error_text="The code entered is not valid.")
    with pytest.raises(login.LoginFlowError, match="one submission") as ei:
        login._attempt_cli_mfa(FakePage(PLACEHOLDER), _args(),
                               form_filled=True)
    assert "The code entered is not valid." in ei.value.page_text
    assert calls["prompts"] == 1          # never re-prompted


def test_stuck_challenge_is_terminal(monkeypatch):
    _wire(monkeypatch, outcome="stuck")
    with pytest.raises(login.LoginFlowError, match="did not move"):
        login._attempt_cli_mfa(FakePage(PLACEHOLDER), _args(),
                               form_filled=True)


def test_trusted_device_skips_the_prompt(monkeypatch):
    calls, _ = _wire(monkeypatch, state=("consent", None))
    login._attempt_cli_mfa(FakePage(PLACEHOLDER), _args(),
                           form_filled=True)
    assert calls["prompts"] == 0
    assert len(calls["clicked"]) == 1     # only the login submit


def test_a_missing_submit_button_is_terminal_and_submits_nothing(
        monkeypatch):
    calls, _ = _wire(monkeypatch, submits=(None,))
    with pytest.raises(login.LoginFlowError, match="no submit button"):
        login._attempt_cli_mfa(FakePage(LOGIN_FORM), _args(),
                               form_filled=True)
    assert calls["prompts"] == 0
    assert len(calls["clicked"]) == 1     # the one try, which found none


@pytest.mark.parametrize("page", [
    FakePage(LOGIN_FORM, selectors={"#passwordInput"}),
    FakePage(PLACEHOLDER),
    FakePage(PLACEHOLDER, selectors={"#placeholderCode"}),
], ids=["sign-in form", "unknown page", "2FA challenge"])
def test_a_form_that_was_not_filled_is_never_submitted(monkeypatch, page):
    calls, _ = _wire(monkeypatch)
    with pytest.raises(login.LoginFlowError, match="could not be filled"):
        login._attempt_cli_mfa(page, _args(), form_filled=False)
    assert calls["clicked"] == []
    assert calls["prompts"] == 0


def test_a_consent_page_without_a_sign_in_goes_on_to_the_wait(monkeypatch):
    # A remembered sign-in can land on the consent flow at once: nothing
    # is submitted, and the consent wait takes over.
    calls, _ = _wire(monkeypatch)
    page = FakePage(PLACEHOLDER, texts=(lm.TERMS_HEADING,))
    login._attempt_cli_mfa(page, _args(), form_filled=False)
    assert calls["clicked"] == []
    assert calls["prompts"] == 0


class _FormScope:
    """A page whose login-id and password inputs are present or not."""

    def __init__(self, *, login_id=True, password=True):
        self.frames = []
        self.filled = []
        self._have = {"id": login_id, "pw": password}

    def locator(self, sel):
        kind = ("id" if sel in lm.LOGIN_ID_INPUT_CANDIDATES else
                "pw" if sel in lm.PASSWORD_INPUT_CANDIDATES else None)
        page = self

        class _Loc:
            first = None

            def count(self):
                return 1 if kind and page._have[kind] else 0

            def is_visible(self, timeout=None):
                return self.count() == 1

            def fill(self, value):
                page.filled.append(kind)
        loc = _Loc()
        loc.first = loc
        return loc


def test_prefill_reports_a_form_filled_in_full(clock):
    page = _FormScope()
    assert login.prefill_login(page, "example-id", "example-pw") is True
    assert page.filled == ["id", "pw"]


def test_prefill_without_a_password_field_reports_a_miss(clock):
    page = _FormScope(password=False)
    assert login.prefill_login(page, "example-id", "example-pw") is False
    assert page.filled == ["id"]


def test_prefill_without_a_form_reports_a_miss(clock, monkeypatch):
    page = _FormScope(login_id=False, password=False)

    def tick(_s):
        clock[0] += 1
    monkeypatch.setattr(login.time, "sleep", tick)
    assert login.prefill_login(page, "example-id", "example-pw",
                               timeout_s=3) is False
    assert page.filled == []


@pytest.mark.parametrize("login_id,password", [
    (None, "example-pw"), ("example-id", None), ("", "")])
def test_prefill_without_credentials_reports_a_miss(login_id, password):
    page = _FormScope()
    assert login.prefill_login(page, login_id, password) is False
    assert page.filled == []


# ============================================================
# main(): --cli-mfa refuses a non-TTY stdin before any browser
# ============================================================

class _NoTty:
    def isatty(self):
        return False

    def readline(self):
        return ""


def test_cli_mfa_requires_a_tty(monkeypatch):
    monkeypatch.setattr(login, "source_env_files", lambda e: None)
    monkeypatch.setattr(login, "cmd_login_browser",
                        lambda a: pytest.fail("browser must not open"))
    monkeypatch.setattr(login.sys, "stdin", _NoTty())
    with pytest.raises(SystemExit, match="TTY"):
        login.main([])


@pytest.mark.parametrize("unset", ["SCHWAB_LOGIN_ID", "SCHWAB_PASSWORD"])
def test_cli_mfa_without_a_credential_stops_before_the_browser(
        monkeypatch, tmp_path, unset):
    # login fills in the form from the env; with a credential missing
    # there is nothing to submit and no VNC to type it into.
    monkeypatch.setenv("SCHWAB_CLIENT_ID", "synthetic-client-id")
    monkeypatch.setenv("SCHWAB_CLIENT_SECRET", "synthetic-secret")
    monkeypatch.setenv("SCHWAB_LOGIN_ID", "example-id")
    monkeypatch.setenv("SCHWAB_PASSWORD", "example-pw")
    monkeypatch.delenv(unset)
    monkeypatch.setitem(sys.modules, "schwab", types.SimpleNamespace(
        auth=types.SimpleNamespace()))
    monkeypatch.setattr(login, "open_camoufox_context",
                        lambda *a, **k: pytest.fail("browser must not open"))
    args = login.parse_args(["--token-path", str(tmp_path / "token.json")])
    with pytest.raises(SystemExit, match="vnc-login"):
        login.cmd_login_browser(args)
    assert not (tmp_path / "token.json").exists()


def test_explore_requires_a_screenshot_dir(monkeypatch):
    monkeypatch.setattr(login, "source_env_files",
                        lambda e: pytest.fail("nothing runs"))
    with pytest.raises(SystemExit, match="--explore requires"):
        login.main(["--explore"])


class _CapturePage:
    """The slice of a page a landmark capture touches."""

    def __init__(self, html="<html></html>", *, shot_raises=False):
        self._html, self._shot_raises = html, shot_raises
        self.context = types.SimpleNamespace(cookies=lambda: [])

    def content(self):
        return self._html

    def evaluate(self, script):
        return self._html

    def screenshot(self, **kwargs):
        if self._shot_raises:
            raise RuntimeError("synthetic screenshot failure")
        Path(kwargs["path"]).write_bytes(b"png")


def test_a_sign_in_landmark_masks_the_login_credentials(tmp_path,
                                                        monkeypatch):
    # A sign-in capture masks the credentials by value, not only the
    # password inputs.
    monkeypatch.setenv("SCHWAB_LOGIN_ID", "example-login")
    monkeypatch.setenv("SCHWAB_PASSWORD", "example-password")
    login._capture(_CapturePage("<div>example-login example-password</div>"),
                   tmp_path, "01-authorize")
    (html,) = tmp_path.glob("*-01-authorize.html")
    text = html.read_text()
    assert "example-login" not in text and "example-password" not in text
