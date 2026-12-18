"""Unit tests for login.py's browserless parts — the authenticated-response
predicate, the response watcher (preflight guard included), the frame-aware
element lookup, the factor-control map and argument parsing — plus the steps
it drives on a stub page: the pick of a method and of a phone, the Next that
sends the challenge, and `--check`. The download around them runs on a stub
browser: what the pre-fill waits for, when the form is not submitted, and
the exit status. The browser flow itself needs a live session and is
validated on a real run. No credentials or live navigation.
"""
from __future__ import annotations

import contextlib
import sys
from pathlib import Path

import pytest
from collectorkit import cli

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import auth_dialog  # noqa: E402
import explore  # noqa: E402
import login  # noqa: E402


def test_is_authenticated_response():
    B = "https://secure.chase.com"
    # Authenticated: the post-auth router + the account API (2xx).
    assert login.is_authenticated_response(
        B + "/svc/wl/auth/l4/v1/user/router/list", 200)
    assert login.is_authenticated_response(
        B + "/svc/rr/accounts/secure/v2/account/detail/dda/list", 200)
    assert login.is_authenticated_response(
        B + "/svc/rl/accounts/secure/v1/dashboard/module/list", 200)
    # Pre-auth /svc/ calls (site availability, the 2FA challenge) are NOT auth.
    assert not login.is_authenticated_response(
        B + "/svc/wl/auth/public/v1/site/availability/list", 200)
    assert not login.is_authenticated_response(
        B + "/svc/wl/auth/public/gateway/ccb/fraud/authentication/"
            "challenge-options/v8/options", 200)
    # A marker path with a non-2xx/3xx status is not a completed sign-in.
    assert not login.is_authenticated_response(
        B + "/svc/rr/accounts/secure/v2/account/detail/dda/list", 401)
    # Non-/svc/ URLs never count.
    assert not login.is_authenticated_response(
        B + "/web/auth/dashboard#/dashboard/overview", 200)


AUTHED_URL = ("https://secure.chase.com/svc/rr/accounts/secure/v2/"
              "account/detail/dda/list")


class _StubRequest:
    def __init__(self, method):
        self.method = method


class _StubResponse:
    """Stands in for a Playwright response; `request.method` is what the
    preflight guard reads."""

    def __init__(self, url, status=200, method="GET"):
        self.url = url
        self.status = status
        self.request = _StubRequest(method)


class _StubContext:
    def __init__(self):
        self.handlers = []

    def on(self, _event, handler):
        self.handlers.append(handler)

    def fire(self, resp):
        for h in self.handlers:
            h(resp)


def test_watch_flips_ok_on_an_authenticated_response():
    ctx = _StubContext()
    watch = login._AuthWatch().attach(ctx)
    ctx.fire(_StubResponse(AUTHED_URL))
    assert watch.ok


def test_watch_ignores_the_cors_preflight():
    # The browser preflights a cross-origin /svc/ call, and that OPTIONS
    # answers 200 for the marker URL about a second before the real call —
    # so an auth signal keyed on URL + status reads it as a completed
    # sign-in. The amex sibling hit exactly this live.
    ctx = _StubContext()
    watch = login._AuthWatch().attach(ctx)
    ctx.fire(_StubResponse(AUTHED_URL, method="OPTIONS"))
    assert not watch.ok


def test_the_preflight_does_not_hide_the_real_response():
    # Both arrive, preflight first; the signal must still be the real one's.
    ctx = _StubContext()
    watch = login._AuthWatch().attach(ctx)
    ctx.fire(_StubResponse(AUTHED_URL, method="OPTIONS"))
    ctx.fire(_StubResponse(AUTHED_URL))
    assert watch.ok


INVOCATION_URL = "https://secure.chase.com/svc/wl/auth/challenge-invocations"


def test_watch_marks_an_accepted_invocation():
    ctx = _StubContext()
    watch = login._AuthWatch().attach(ctx)
    ctx.fire(_StubResponse(INVOCATION_URL, status=200))
    assert watch.invoked
    assert watch.invocation_status is None


def test_watch_does_not_read_a_refused_invocation_as_sent():
    # Chase answering the invocation with an error status sends nothing to
    # the phone; reading it as sent leaves the run waiting on a push that
    # never comes.
    ctx = _StubContext()
    watch = login._AuthWatch().attach(ctx)
    ctx.fire(_StubResponse(INVOCATION_URL, status=403))
    assert not watch.invoked
    assert watch.invocation_status == 403


def test_parse_args_defaults():
    a = login.parse_args([])
    assert a.profile_dir == Path("/secrets/chase-profile")
    assert a.env_file == Path("/secrets/chase.env")
    assert a.bronze_dir is None            # login-only unless the verb sets it
    assert a.check is False
    assert a.cli_mfa is True               # terminal 2FA by default (no VNC)
    assert a.mfa_timeout == 300            # five minutes (root AGENTS.md §9)
    assert a.no_documents is False
    assert a.dry_run is False
    assert a.lookback is None              # standard download flag present


def test_parse_args_download_verb_flags():
    a = login.parse_args([
        "--bronze-dir", "/data", "--lookback", "1y",
        "--no-documents", "--dry-run", "-v",
    ])
    assert a.bronze_dir == Path("/data")
    assert a.lookback == "1y"
    assert a.no_documents and a.dry_run and a.verbose


def test_parse_args_no_cli_mfa():
    # The vnc-login fallback flips off the terminal-2FA default.
    assert login.parse_args(["--no-cli-mfa"]).cli_mfa is False
    assert login.parse_args(["--cli-mfa"]).cli_mfa is True


def test_parse_args_check():
    a = login.parse_args(["--check"])
    assert a.check is True


def test_no_password_flag():
    # Credentials via env only (root AGENTS.md §3).
    with pytest.raises(SystemExit):
        login.parse_args(["--password", "x"])


class _El:
    """A resolved element; only visibility matters for _locate."""

    def __init__(self, visible=True):
        self._visible = visible

    def is_visible(self):
        return self._visible


class _Match:
    """What frame.locator(sel) returns: N elements, addressable by nth()."""

    def __init__(self, els):
        self.els = list(els)

    def count(self):
        return len(self.els)

    def nth(self, i):
        return self.els[i]

    @property
    def first(self):
        return _Match(self.els[:1])


class _StubFrame:
    def __init__(self, url, matches=None):
        self.url = url
        self._matches = matches or {}

    def locator(self, selector):
        return self._matches.get(selector, _Match([]))


class _StubFramedPage:
    def __init__(self, frames):
        self.frames = frames
        self.main_frame = frames[0] if frames else None


PWD_SEL = "input[type='password']"


def test_locate_finds_element_in_chase_iframe():
    # The logon form is in a chase.com iframe (#logonbox); a main-frame-only
    # lookup misses it — _locate searches all chase frames.
    el = _El()
    page = _StubFramedPage([
        _StubFrame("https://secure.chase.com/web/auth/dashboard"),   # main, no match
        _StubFrame("https://secure05c.chase.com/logon", {PWD_SEL: _Match([el])}),
    ])
    assert login._locate(page, PWD_SEL) is el


def test_locate_returns_first_visible_past_hidden_duplicate():
    # The challenge ids are duplicated (a hidden template beside the live
    # control); _locate must skip the hidden .first and return the visible one.
    hidden, visible = _El(visible=False), _El(visible=True)
    page = _StubFramedPage([
        _StubFrame("https://secure05c.chase.com/logon",
                   {"#sms": _Match([hidden, visible])})])
    assert login._locate(page, "#sms") is visible


def test_locate_skips_foreign_frames():
    page = _StubFramedPage([
        _StubFrame("https://widgets.evil.example/x", {PWD_SEL: _Match([_El()])})])
    assert login._locate(page, PWD_SEL) is None


def test_locate_none_when_absent_or_all_hidden():
    assert login._locate(
        _StubFramedPage([_StubFrame("https://secure.chase.com/x")]), PWD_SEL) is None
    page = _StubFramedPage([_StubFrame(
        "https://secure.chase.com/x", {PWD_SEL: _Match([_El(False), _El(False)])})])
    assert login._locate(page, PWD_SEL) is None


def test_factor_control_covers_drivable_factors():
    # Each automatable factor is found by Chase's own code for it, and by
    # the id the other build of the page gives it.
    assert set(login.FACTOR_CONTROL) == set(auth_dialog.SUPPORTED_FACTORS)
    named = {auth_dialog.FACTOR_INAPP: "#inAppSend",
             auth_dialog.FACTOR_OTP_SMS: "#sms",
             auth_dialog.FACTOR_OTP_VOICE: "#voice"}
    for factor, (selector, labels) in login.FACTOR_CONTROL.items():
        assert selector.split(", ") == [f"#{factor}", named[factor]]
        assert labels


class _ChallengeFrame:
    """A chase frame on the 2FA challenge.

    `links` and `buttons` map the name of a rendered control to what a click
    on it does: "ok", "raises" (the trial passes; the click goes out, then
    raises, as a navigation that detaches the control does) or "covered" (the
    trial and the click raise before anything goes out). `items` maps the id
    of a host element to its `label`; a host has a box to click only with
    `boxed`. `texts` are what the deep-click script finds. Records in
    `gestures` every click that went out."""

    url = "https://secure.chase.com/web/auth/"

    def __init__(self, *, links=None, buttons=None, items=None, boxed=False,
                 texts=()):
        self.controls = {"link": links or {}, "button": buttons or {}}
        self.items = items or {}
        self.boxed = boxed
        self.texts = texts
        self.gestures = []

    def get_by_role(self, role, name=None, exact=False):
        shown = self.controls[role]
        hit = next((n for n in shown if name in n), None)
        return _ChallengeControl(self, hit, shown.get(hit))

    def locator(self, selector):
        ids = [s.strip().lstrip("#") for s in selector.split(",")]
        hit = next((i for i in ids if i in self.items), None)
        return _ChallengeControl(self, f"#{hit}", hit and "ok",
                                 label=self.items.get(hit), boxed=self.boxed)

    def evaluate(self, _js, arg):
        needle, exact = arg
        hit = next((t for t in self.texts
                    if (needle == t if exact else needle in t)), None)
        if hit is None:
            return None
        self.gestures.append(f"script click {hit}")
        return "a[role=link]"


class _ChallengeControl:
    """The one match of a lookup, or none when `behavior` is None."""

    def __init__(self, frame, name, behavior, *, label=None, boxed=True):
        self.frame, self.name, self.behavior = frame, name, behavior
        self.label, self.boxed = label, boxed

    @property
    def first(self):
        return self

    def nth(self, _i):
        return self

    def count(self):
        return 0 if self.behavior is None else 1

    def is_visible(self):
        return self.boxed

    def get_attribute(self, _name):
        return self.label

    def scroll_into_view_if_needed(self, timeout=None):
        pass

    def evaluate(self, _js):
        return None  # an empty shadow root: the script finds no control

    def click(self, timeout=None, trial=False):
        if self.behavior == "covered":
            raise TimeoutError("element is covered by another element")
        if trial:
            return
        self.frame.gestures.append(f"click {self.name}")
        if self.behavior == "raises":
            raise TimeoutError("Timeout 5000ms exceeded.")


class _ChallengePage:
    def __init__(self, frame):
        self.frames = [frame]


@pytest.fixture
def one_look(monkeypatch):
    """A wait evaluates its predicate once, as a wait whose condition already
    holds (or never will) ends."""
    monkeypatch.setattr(login, "wait_for",
                        lambda pred, _page, _timeout: bool(pred()))


PUSH = "Get a notification"


@pytest.mark.parametrize("items, want", [
    ({"INAPP": "Get a notification", "INAPP_PULL": "Open our mobile app"},
     "Get a notification"),
    ({"inAppSend": "Confirm using our mobile app"},
     "Confirm using our mobile app"),
    # A label no build is known by: it is read off the item.
    ({"INAPP_PULL": "Open our mobile app", "INAPP": "Send me a push"},
     "Send me a push"),
])
def test_the_push_is_picked_on_each_build_of_the_page(items, want):
    frame = _ChallengeFrame(items=items,
                            links=dict.fromkeys(items.values(), "ok"))
    assert login._click_factor(_ChallengePage(frame), auth_dialog.FACTOR_INAPP)
    assert frame.gestures == [f"click {want}"]


def test_the_pick_waits_for_the_row_of_its_item(monkeypatch):
    # The item is there before the list has drawn its row.
    frame = _ChallengeFrame(items={"INAPP": PUSH})

    def wait_for(pred, _page, _secs):
        assert not pred()
        frame.controls["link"][PUSH] = "ok"
        return pred()

    monkeypatch.setattr(login, "wait_for", wait_for)
    assert login._click_factor(_ChallengePage(frame), auth_dialog.FACTOR_INAPP)
    assert frame.gestures == [f"click {PUSH}"]


def test_a_pick_that_raised_is_not_made_again():
    # The click may have opened the next page: no fallback follows it.
    frame = _ChallengeFrame(items={"INAPP": PUSH}, links={PUSH: "raises"},
                            boxed=True, texts=[PUSH])
    assert login._click_factor(_ChallengePage(frame), auth_dialog.FACTOR_INAPP)
    assert frame.gestures == [f"click {PUSH}"]


@pytest.mark.parametrize("links", [{}, {PUSH: "covered"}])
@pytest.mark.parametrize("texts, want", [
    ([PUSH], f"script click {PUSH}"),
    ([], "click #INAPP"),
])
def test_a_row_the_role_click_misses_is_picked_once_by_a_fallback(
        one_look, links, texts, want):
    frame = _ChallengeFrame(items={"INAPP": PUSH}, links=links, boxed=True,
                            texts=texts)
    assert login._click_factor(_ChallengePage(frame), auth_dialog.FACTOR_INAPP)
    assert frame.gestures == [want]


def test_a_method_that_is_not_on_the_page_is_not_replaced(one_look):
    other = "Open our mobile app"
    frame = _ChallengeFrame(items={"INAPP_PULL": other}, links={other: "ok"},
                            boxed=True, texts=[other])
    assert not login._click_factor(_ChallengePage(frame), auth_dialog.FACTOR_INAPP)
    assert frame.gestures == []


NEXT_MISSING = "no Next button found"


@pytest.mark.parametrize("buttons, invoked, refused, gestures, logged", [
    # Known by its name alone.
    (["Cancel", "Next"], False, None, ["click Next"], False),
    (["Cancel"], False, None, [], True),          # no Next on the page
    (["Cancel", "Next"], True, None, [], False),  # the pick sent it
    (["Cancel", "Next"], False, 403, [], False),  # Chase refused it
])
def test_next_is_clicked_only_while_nothing_went_out(
        one_look, caplog, buttons, invoked, refused, gestures, logged):
    frame = _ChallengeFrame(buttons=dict.fromkeys(buttons, "ok"))
    watch = login._AuthWatch()
    watch.invoked, watch.invocation_status = invoked, refused
    with caplog.at_level("WARNING", logger=login.log.name):
        login._next_if_unsent(_ChallengePage(frame), watch)
    assert frame.gestures == gestures
    assert (NEXT_MISSING in caplog.text) is logged


def test_next_is_waited_for_on_the_page_after_the_pick(monkeypatch, caplog):
    frame = _ChallengeFrame()

    def wait_for(pred, _page, _secs):
        assert not pred()
        frame.controls["button"]["Next"] = "ok"
        return pred()

    monkeypatch.setattr(login, "wait_for", wait_for)
    with caplog.at_level("WARNING", logger=login.log.name):
        login._next_if_unsent(_ChallengePage(frame), login._AuthWatch())
    assert frame.gestures == ["click Next"]
    assert NEXT_MISSING not in caplog.text


# The "which number?" step: synthetic masks.
PHONES = ("xxx-xxx-1111", "xxx-xxx-2222")


def _phone_frame(behavior="ok", texts=PHONES):
    return _ChallengeFrame(links=dict.fromkeys(PHONES, behavior),
                           buttons={"Next": "ok"}, texts=texts)


@pytest.mark.parametrize("behavior, pick", [
    ("ok", "click xxx-xxx-2222"),
    # A pick that raised may have gone out: a second one could send a second
    # code.
    ("raises", "click xxx-xxx-2222"),
    ("covered", "script click xxx-xxx-2222"),
])
def test_a_phone_is_picked_once_then_next(one_look, behavior, pick):
    frame = _phone_frame(behavior)
    assert login._select_phone(_ChallengePage(frame), "2222",
                               login._AuthWatch()) is True
    assert frame.gestures == [pick, "click Next"]


@pytest.mark.parametrize("last4", [
    "3333",  # on no row
    "",      # a label without digits: every row holds an empty string
])
def test_a_phone_that_matches_no_row_clicks_nothing(one_look, last4):
    frame = _phone_frame()
    assert login._select_phone(_ChallengePage(frame), last4,
                               login._AuthWatch()) is False
    assert frame.gestures == []


def test_reuses_explore_prefill():
    # login.py must not fork a second copy of the prefill; the origin gate is
    # centralized in mdsui.chase_frames (itself built on explore.HOST_RE).
    import mdsui
    assert login._maybe_prefill_login is explore._maybe_prefill_login
    assert mdsui.HOST_RE is explore.HOST_RE


# A host that can be clicked by its id, and a text the script finds: what a
# fallback would click.
NEXT_FALLBACKS = {"items": {"next-content": "Next"}, "boxed": True,
                  "texts": ["Next"]}


def test_a_next_click_that_raised_is_not_followed_by_another_gesture():
    # Next sends the push or the code: a fallback click would send a second.
    frame = _ChallengeFrame(buttons={"Next": "raises"}, **NEXT_FALLBACKS)
    assert login._click_next(_ChallengePage(frame)) is True
    assert frame.gestures == ["click Next"]


def test_a_code_submit_that_raised_is_not_followed_by_another_gesture():
    frame = _ChallengeFrame(
        buttons={"Next": "raises", "Submit": "ok", "Verify": "ok"},
        **NEXT_FALLBACKS)
    assert login._submit_otp(_ChallengePage(frame)) is True
    assert frame.gestures == ["click Next"]


def test_the_code_submit_falls_back_only_when_no_next_button_is_found():
    frame = _ChallengeFrame(buttons={"Submit": "raises", "Verify": "ok"})
    assert login._submit_otp(_ChallengePage(frame)) is True
    assert frame.gestures == ["click Submit"]


def test_a_missing_next_button_falls_back_to_the_host():
    frame = _ChallengeFrame(**NEXT_FALLBACKS)
    assert login._click_next(_ChallengePage(frame)) is True
    assert frame.gestures == ["click #next-content"]


def test_a_next_button_that_fails_its_trial_gives_way_to_the_host():
    # Nothing went out on the covered button, so the host gets the only
    # click.
    frame = _ChallengeFrame(buttons={"Next": "covered"}, **NEXT_FALLBACKS)
    assert login._click_next(_ChallengePage(frame)) is True
    assert frame.gestures == ["click #next-content"]


def test_a_submit_button_that_fails_its_trial_gives_way_to_verify():
    frame = _ChallengeFrame(buttons={"Submit": "covered", "Verify": "ok"})
    assert login._submit_otp(_ChallengePage(frame)) is True
    assert frame.gestures == ["click Verify"]


# ============================================================
# login --check: alive, dead, or no verdict
# ============================================================

class _CheckFrame(_StubFrame):
    """A chase frame for the check: `authed` is what the app-shell probe
    answers, and `signin` puts a visible password field on it."""

    def __init__(self, *, authed=False, signin=False):
        super().__init__("https://secure.chase.com/web/auth/dashboard",
                         {PWD_SEL: _Match([_El()])} if signin else {})
        self.authed = authed

    def evaluate(self, _js):
        return self.authed


class _CheckPage(_StubFramedPage):
    def __init__(self, frame, goto_error=None):
        super().__init__([frame])
        self.goto_error = goto_error

    def goto(self, url, **_kwargs):
        if self.goto_error is not None:
            raise self.goto_error


class _CheckContext:
    def on(self, _event, _handler):
        pass


@pytest.fixture
def check(monkeypatch, one_look):
    """Run login.run_check on a stub browser."""
    def run(page=None, launch_error=None):
        @contextlib.contextmanager
        def browser(_profile_dir):
            if launch_error is not None:
                raise launch_error
            yield _CheckContext(), page
        monkeypatch.setattr(login.launch, "persistent_camoufox", browser)
        return login.run_check(Path("/nonexistent-profile"))

    return run


def test_the_check_reads_an_app_shell_as_alive(check):
    assert check(_CheckPage(_CheckFrame(authed=True))) == cli.EXIT_OK


def test_the_check_reads_the_sign_in_form_as_dead(check):
    assert check(_CheckPage(_CheckFrame(signin=True))) == cli.EXIT_FAILED


@pytest.mark.parametrize("page", [
    _CheckPage(_CheckFrame()),
    _CheckPage(_CheckFrame(), goto_error=TimeoutError("synthetic timeout")),
], ids=["neither shows", "the page did not load"])
def test_the_check_gives_no_verdict_when_neither_shows(check, page):
    # A page that is neither the app nor the sign-in form, as with no
    # network, says nothing about the session. A 1 would send a person
    # to sign in with a 2FA push for nothing.
    assert check(page) == cli.EXIT_NO_VERDICT


def test_the_check_gives_no_verdict_when_the_browser_does_not_start(check):
    assert check(launch_error=RuntimeError("synthetic launch failure")) \
        == cli.EXIT_NO_VERDICT


# ============================================================
# The download: the pre-fill, what is submitted, the exit status
# ============================================================

def _signin_form(monkeypatch, *, user="fills", pwd="fills", shown=False,
                 mounts_after=0):
    """Stand in for explore's fill on a sign-in form that mounts after
    `mounts_after` polls. A field `fills` (typed, and reads back its value)
    or `misses` (typed, and reads back another); `shown` is a username the
    form shows before the fill. Returns the fills asked for, as (field,
    overwrite)."""
    polls, asked = [0], []
    outcome = {"user": user, "pwd": pwd}

    def fill(page, _user, _pwd, done, *, overwrite=False):
        if polls[0] < mounts_after:
            return False
        (_, field), = {(id(page), "user"), (id(page), "pwd")} - done
        asked.append((field, overwrite))
        done.add((id(page), field))        # done, whatever the outcome
        if field == "user" and shown and not overwrite:
            return False                   # left as it is
        return outcome[field] == "fills"

    def pump(_page, _ms):
        polls[0] += 1

    monkeypatch.setattr(login, "_maybe_prefill_login", fill)
    monkeypatch.setattr(login, "_shown_username",
                        lambda _page: shown and polls[0] >= mounts_after)
    monkeypatch.setattr(login, "pump", pump)
    monkeypatch.setattr(login, "SIGNIN_FORM_WAIT_S", 4)
    return asked


@pytest.mark.parametrize("mounts_after", [0, 2])
def test_the_prefill_fills_both_fields(monkeypatch, mounts_after):
    asked = _signin_form(monkeypatch, mounts_after=mounts_after)
    assert login._prefill(object(), "u", "p") is True
    # The username first, then the password, which is written over
    # whatever its field shows.
    assert asked == [("user", False), ("pwd", True)]


def test_the_prefill_keeps_a_username_the_form_shows(monkeypatch):
    asked = _signin_form(monkeypatch, shown=True)
    assert login._prefill(object(), "u", "p") is True
    assert asked == [("user", False), ("pwd", True)]


@pytest.mark.parametrize("field, asked", [
    ("user", [("user", False)]),
    ("pwd", [("user", False), ("pwd", True)]),
])
def test_a_field_that_does_not_hold_its_value_fails_the_prefill(
        monkeypatch, field, asked):
    # The kit marks a field done whatever its read-back gave, so one good
    # field must not pass for a filled form.
    got = _signin_form(monkeypatch, **{field: "misses"})
    assert login._prefill(object(), "u", "p") is False
    assert got == asked


def test_a_form_that_never_mounts_is_not_filled(monkeypatch):
    assert _signin_form(monkeypatch, mounts_after=99) == []
    assert login._prefill(object(), "u", "p") is False


class _Field:
    """One input of a frame: `value` None when the frame has no such
    input."""

    def __init__(self, value=None, visible=True):
        self.value, self.visible = value, visible

    @property
    def first(self):
        return self

    def count(self):
        return 0 if self.value is None else 1

    def is_visible(self):
        return self.visible

    def input_value(self, timeout=None):
        return self.value


def _form_frame(url, username):
    fields = {PWD_SEL: _Field(""), explore.USER_SELECTOR: _Field(username)}
    return _StubFrame(url, fields)


class _Input(_Field):
    """An empty input the fill types into. One that `drops` keeps nothing
    typed into it."""

    def __init__(self, drops=False):
        super().__init__("")
        self.drops = drops

    def fill(self, value, timeout=None):
        if not self.drops:
            self.value = value


@pytest.mark.parametrize("drops, filled", [(False, True), (True, False)])
def test_the_prefill_reads_the_password_back_through_the_kit(monkeypatch,
                                                             drops, filled):
    # The kit's own fill: the username takes, and the password may not.
    monkeypatch.setattr(login, "pump", lambda *_a: None)
    monkeypatch.setattr(login, "SIGNIN_FORM_WAIT_S", 2)
    user, pwd = _Input(), _Input(drops=drops)
    page = _StubFramedPage([_StubFrame(
        "https://secure.chase.com/web/auth/",
        {PWD_SEL: pwd, explore.USER_SELECTOR: user})])
    assert login._prefill(page, "example-user", "example-pass") is filled
    assert user.value == "example-user"


@pytest.mark.parametrize("frames, shown", [
    ([_form_frame("https://secure.chase.com/web/auth/", "abc****")], True),
    ([_form_frame("https://secure.chase.com/web/auth/", "")], False),
    ([_form_frame("https://example.com/", "abc****")], False),
    ([_StubFrame("https://secure.chase.com/web/auth/")], False),
], ids=["remembered", "empty", "foreign frame", "no form"])
def test_a_shown_username_is_read_where_the_fill_writes(frames, shown):
    assert login._shown_username(_StubFramedPage(frames)) is shown


@pytest.fixture
def download_run(monkeypatch, tmp_path):
    """Run login.run_login_and_scrape on a stub browser, and return its exit
    status and the steps that reached the browser."""
    import download

    def run(*, creds=("example-user", "example-pass"), filled=True,
            two_factor=lambda: 0, short=False, bronze_dir=tmp_path):
        steps = []

        @contextlib.contextmanager
        def browser(_profile_dir):
            steps.append("launch")
            yield _CheckContext(), _CheckPage(_CheckFrame())

        def submit(_page):
            steps.append("submit")
            return True

        def walk(_page, _bronze_dir, **_kwargs):
            steps.append("walk")
            return {"short": short}

        monkeypatch.setattr(login.kit_explore, "load_credentials",
                            lambda *_a, **_k: (*creds, all(creds)))
        monkeypatch.setattr(login.launch, "persistent_camoufox", browser)
        monkeypatch.setattr(login, "_prefill", lambda *_a: filled)
        monkeypatch.setattr(login, "_submit_signin", submit)
        monkeypatch.setattr(login, "_cli_two_factor",
                            lambda *_a: two_factor())
        monkeypatch.setattr(download, "walk", walk)
        rc = login.run_login_and_scrape(
            login.parse_args(["--bronze-dir", str(bronze_dir)]))
        return rc, steps

    return run


@pytest.mark.parametrize("short, rc", [(False, cli.EXIT_OK),
                                       (True, cli.EXIT_SHORT)])
def test_the_download_exits_with_what_the_walk_covered(download_run, short,
                                                       rc):
    assert download_run(short=short) == (rc, ["launch", "submit", "walk"])


@pytest.mark.parametrize("creds, filled, said", [
    (("example-user", "example-pass"), False,
     "the sign-in form did not pre-fill"),
    (("", ""), False, "no credentials to pre-fill"),
], ids=["a fill that did not take", "no credentials"])
def test_a_form_that_did_not_pre_fill_is_not_submitted(download_run, caplog,
                                                       creds, filled, said):
    # A blank or half-filled submit counts as a failed sign-in at Chase.
    with caplog.at_level("ERROR"):
        assert download_run(creds=creds, filled=filled) \
            == (cli.EXIT_FAILED, ["launch"])
    assert f"{said}; the form is not submitted" in caplog.text
    assert "vnc-login" in caplog.text


def test_a_code_prompt_given_up_ends_the_run_with_a_message(download_run,
                                                            caplog):
    # A closed stdin at the code prompt: a message, not a traceback.
    def closed(_prompt):
        raise EOFError

    with caplog.at_level("ERROR"):
        rc, steps = download_run(
            two_factor=lambda: auth_dialog.read_otp(input_fn=closed,
                                                    output_fn=lambda _s: None))
    assert (rc, steps) == (cli.EXIT_FAILED, ["launch", "submit"])
    assert "2FA dialog ended: no input on stdin" in caplog.text
    assert "Retry with vnc-login" in caplog.text


def test_a_bronze_dir_that_cannot_be_written_stops_before_the_sign_in(
        download_run, tmp_path):
    # The run would otherwise fail at its first write, after the 2FA.
    with pytest.raises(SystemExit, match="does not exist"):
        download_run(bronze_dir=tmp_path / "absent")
