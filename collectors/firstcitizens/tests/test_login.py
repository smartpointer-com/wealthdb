"""Unit tests for login.py's browserless surface: argument parsing, the
q2token header helper and the logon watcher. The browser-driven flow itself
needs a live site and is validated separately (DESIGN.md §4.2).

Synthetic values only.
"""
from __future__ import annotations

import contextlib
import sys
from pathlib import Path

import pytest
from collectorkit import cli

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import login  # noqa: E402
import q2client  # noqa: E402


def test_parse_args_defaults():
    args = login.parse_args([])
    assert args.profile_dir == Path("/secrets/firstcitizens-profile")
    assert args.env_file == Path("/secrets/firstcitizens.env")
    assert args.state_path == Path("/secrets/firstcitizens-state.json")
    assert args.cli_mfa is True          # terminal 2FA by default
    assert args.check is False
    assert args.mfa_timeout == 300


def test_no_cli_mfa_flag_toggles_vnc_path():
    assert login.parse_args(["--no-cli-mfa"]).cli_mfa is False


def test_check_flag():
    assert login.parse_args(["--check"]).check is True


def test_fresh_flag_defaults_off_and_parses():
    assert login.parse_args([]).fresh is False
    assert login.parse_args(["--fresh"]).fresh is True


def test_fresh_with_check_is_rejected():
    # A read-only probe must never wipe device trust.
    assert login.main(["--check", "--fresh"]) == 2


def test_no_password_flag_exists():
    # Credentials arrive via env only (root AGENTS.md §3) — never argv.
    with pytest.raises(SystemExit):
        login.parse_args(["--password", "x"])


class _StubContext:
    def __init__(self, cookies):
        self._cookies = cookies

    def cookies(self):
        return self._cookies


def test_q2_headers_reads_the_q2token_cookie():
    ctx = _StubContext([{"name": "other", "value": "x"},
                        {"name": q2client.Q2TOKEN, "value": "tok123"}])
    headers = login.q2_headers(ctx)
    assert headers[q2client.Q2TOKEN] == "tok123"
    assert headers["Accept"] == "application/json"


def test_q2_headers_without_cookie_omits_token():
    headers = login.q2_headers(_StubContext([]))
    assert q2client.Q2TOKEN not in headers
    assert headers["Accept"] == "application/json"


# ============================================================
# The logon watcher
# ============================================================

class _StubRequest:
    def __init__(self, method):
        self.method = method


class _StubResponse:
    def __init__(self, url, status=200, body=None, method="POST"):
        self.url = url
        self.status = status
        self._body = body
        self.request = _StubRequest(method)

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class _ResponseContext:
    def __init__(self):
        self.handlers = []

    def on(self, _event, handler):
        self.handlers.append(handler)

    def fire(self, resp):
        for h in self.handlers:
            h(resp)


def _watch_with(status, body, method="POST"):
    ctx = _ResponseContext()
    watch = login._LogonWatch().attach(ctx)
    ctx.fire(_StubResponse(q2client.logon_url(), status, body, method))
    return watch


def test_watch_reads_a_trusted_logon_as_authenticated():
    watch = _watch_with(200, {"data": {"userProfileData": {"name": "example"},
                                       "accessCodeTargets": None}})
    assert watch.outcome().authenticated


def test_watch_ignores_the_cors_preflight():
    # The browser preflights the logon URL, and that OPTIONS answers 200
    # with an EMPTY BODY — which classify_logon reads as a trusted-device
    # login. Taken for the outcome it declares a sign-in that never
    # happened.
    assert _watch_with(200, None, method="OPTIONS").outcome() is None


def test_the_preflight_does_not_mask_the_real_response():
    # Both arrive, preflight first; the verdict must be the POST's.
    ctx = _ResponseContext()
    watch = login._LogonWatch().attach(ctx)
    ctx.fire(_StubResponse(q2client.logon_url(), 200, None, "OPTIONS"))
    ctx.fire(_StubResponse(q2client.logon_url(), 203, {"data": {
        "userProfileData": None,
        "accessCodeTargets": [{"notificationType": 3,
                               "display": "Text: (XXX) XXX-XXXX",
                               "value": "1001"}]}}))
    assert watch.outcome().needs_2fa


def test_watch_ignores_an_unrelated_response():
    ctx = _ResponseContext()
    watch = login._LogonWatch().attach(ctx)
    ctx.fire(_StubResponse(q2client.accounts_url(), 200, {"data": []}))
    assert watch.outcome() is None


# ============================================================
# The front half: never submit a form that is not pre-filled
# ============================================================

class _StubPage:
    url = "about:blank"

    def goto(self, *_args, **_kwargs):
        pass

    def locator(self, _selector):
        raise LookupError("no DOM in a unit test")


@pytest.fixture
def front_half(monkeypatch, tmp_path):
    """`_reveal_prefill_submit` against a stub page: no env file, no
    credentials in the environment, and a recorder in place of `_submit`.
    Returns (run, submits), where `run(by_hand, creds, prefills)` calls it."""
    for var in (login.USER_ENV, login.PASS_ENV):
        monkeypatch.delenv(var, raising=False)
    submits = []
    monkeypatch.setattr(login, "_submit",
                        lambda page: submits.append(page) or True)
    args = login.parse_args(["--env-file", str(tmp_path / "absent.env")])

    def run(*, by_hand=False, creds=False, prefills=True):
        if creds:
            monkeypatch.setenv(login.USER_ENV, "example-user")
            monkeypatch.setenv(login.PASS_ENV, "example-pass")
        monkeypatch.setattr(login, "_prefill", lambda *_a: prefills)
        return login._reveal_prefill_submit(_StubPage(), args, by_hand=by_hand)
    return run, submits


def test_a_prefilled_form_is_submitted(front_half):
    run, submits = front_half
    assert run(creds=True) == login.PREFILLED
    assert len(submits) == 1


def test_no_credentials_is_not_submitted(front_half):
    # A blank submit counts as a failed sign-in: login, download and
    # --check stop here instead.
    run, submits = front_half
    assert run() is None
    assert submits == []


def test_a_form_that_did_not_prefill_is_not_submitted(front_half):
    run, submits = front_half
    assert run(creds=True, prefills=False) is None
    assert submits == []


def test_vnc_login_leaves_sign_in_to_the_person(front_half):
    # vnc-login waits for the outcome without clicking Sign In itself.
    run, submits = front_half
    assert run(by_hand=True) == login.BY_HAND
    assert run(by_hand=True, creds=True, prefills=False) == login.BY_HAND
    assert submits == []


# ============================================================
# Device registration: a miss is said, not swallowed
# ============================================================

class _RegisterLocator:
    def __init__(self, present):
        self.present = present
        self.first = self

    def count(self):
        return 1 if self.present else 0


class _RegisterPage:
    def __init__(self, url, present):
        self.url = url
        self._present = present

    def locator(self, _selector):
        return _RegisterLocator(self._present)


@pytest.fixture
def register(monkeypatch):
    monkeypatch.setattr(login, "wait_for", lambda *_a, **_k: True)
    monkeypatch.setattr(login, "page_url", lambda page: page.url)
    monkeypatch.setattr(login, "_click_q2btn", lambda _loc: True)
    return login.parse_args([])


def test_a_register_button_is_clicked(register, caplog):
    page = _RegisterPage("https://bank.example/app/#/login/mfa/register",
                         present=True)
    with caplog.at_level("INFO", logger=login.log.name):
        assert login._register_device(page, register) is True
    assert "registered this device" in caplog.text


def test_a_missing_register_step_warns_with_the_route(register, caplog):
    # The login still succeeds, but the next download would meet the 2FA
    # challenge again: the warning names where the page went instead.
    page = _RegisterPage("https://bank.example/app/#/landingPage",
                         present=False)
    with caplog.at_level("INFO", logger=login.log.name):
        assert login._register_device(page, register) is False
    assert "registered this device" not in caplog.text
    assert "/landingPage" in caplog.text
    assert any(r.levelname == "WARNING" for r in caplog.records)


class _Button:
    """A q2-btn's inner button, or its host. `covered` makes a click fail
    the way Playwright's actionability check does under an overlay, before
    anything goes out. `raises` makes a click or a dispatch go out and then
    raise, the way a navigation that detaches the button does."""

    def __init__(self, covered=False, raises=(), present=True):
        self.covered = covered
        self.raises = set(raises)
        self.present = present
        self.first = self
        self.events = []

    def count(self):
        return 1 if self.present else 0

    def click(self, *, timeout=None, trial=False):
        if self.covered:
            raise TimeoutError("element is covered by another element")
        if trial:
            return
        self.events.append("click")
        if "click" in self.raises:
            raise TimeoutError("Timeout 5000ms exceeded.\nCall log:\n"
                               "  - cookie: SYNTHETICSECRET")

    def dispatch_event(self, kind):
        self.events.append(f"dispatched {kind}")
        if "dispatch" in self.raises:
            raise RuntimeError("Element is not attached to the DOM")


class _Q2Btn(_Button):
    """A q2-btn host whose shadow root renders `inner`."""

    def __init__(self, inner, **host):
        super().__init__(**host)
        self.inner = inner

    def locator(self, _selector):
        return self.inner


def test_a_q2_button_gets_a_plain_click():
    inner = _Button()
    host = _Q2Btn(inner)
    assert login._click_q2btn(host) is True
    assert inner.events == ["click"]
    assert host.events == []


def test_a_covered_q2_button_gets_the_click_dispatched():
    # The cookie banner covers the Register Device button; the banner itself
    # is never clicked.
    inner = _Button(covered=True)
    assert login._click_q2btn(_Q2Btn(inner)) is True
    assert inner.events == ["dispatched click"]


def test_a_q2_click_that_raised_is_the_only_gesture(caplog):
    # The click went out and then raised: a dispatch or a host click would
    # send a second code. The raise is logged without its call log.
    inner = _Button(raises={"click"})
    host = _Q2Btn(inner)
    with caplog.at_level("WARNING", logger=login.log.name):
        assert login._click_q2btn(host) is True
    assert inner.events == ["click"]
    assert host.events == []
    assert "may have gone out" in caplog.text
    assert "SYNTHETICSECRET" not in caplog.text


def test_a_dispatch_that_raised_is_the_only_gesture():
    inner = _Button(covered=True, raises={"dispatch"})
    host = _Q2Btn(inner)
    assert login._click_q2btn(host) is True
    assert inner.events == ["dispatched click"]
    assert host.events == []


def test_the_host_is_clicked_only_without_an_inner_button():
    inner = _Button(present=False)
    host = _Q2Btn(inner)
    assert login._click_q2btn(host) is True
    assert host.events == ["click"]
    assert inner.events == []


def test_a_host_click_that_raised_counts_as_made():
    host = _Q2Btn(_Button(present=False), raises={"click"})
    assert login._click_q2btn(host) is True
    assert host.events == ["click"]


def test_no_q2_button_is_no_gesture():
    host = _Q2Btn(_Button(present=False), present=False)
    assert login._click_q2btn(host) is False
    assert host.events == []


# ============================================================
# The pre-fill: both fields, or no submit
# ============================================================

class _FormField:
    """One field of the sign-in form. `refuses` drops what is typed, the way
    a field that resets itself does; `raises` fails that many fills first."""

    def __init__(self, value="", refuses=False, raises=0):
        self.value, self.refuses, self.raises = value, refuses, raises
        self.first = self

    def count(self):
        return 1

    def is_visible(self):
        return True

    def input_value(self, timeout=None):
        return self.value

    def fill(self, value, timeout=None):
        if self.raises:
            self.raises -= 1
            raise TimeoutError("synthetic")
        self.value = "" if self.refuses else value


class _FormPage:
    def __init__(self, user, pwd):
        class _Frame:
            url = q2client.START_URL

            def locator(self, selector):
                return pwd if "password" in selector else user
        self.frames = [_Frame()]

    def wait_for_timeout(self, _ms):
        pass


def test_prefill_fills_both_fields():
    user, pwd = _FormField(value="left-over"), _FormField(raises=1)
    assert login._prefill(_FormPage(user, pwd), "example-user",
                          "example-pass") is True
    assert (user.value, pwd.value) == ("example-user", "example-pass")


@pytest.mark.parametrize("bad", ["user", "pwd"])
@pytest.mark.parametrize("how", [{"refuses": True}, {"raises": 99}])
def test_one_field_of_two_is_not_a_filled_form(bad, how):
    # The kit's fill answers True for any one field. A form holding only one
    # of the two would be submitted, and count as a failed sign-in.
    fields = {"user": _FormField(), "pwd": _FormField()}
    fields[bad] = _FormField(**how)
    assert login._prefill(_FormPage(**fields), "example-user",
                          "example-pass") is False


# ============================================================
# The Secure Access Code screens
# ============================================================

class _Targets:
    """The delivery buttons of the targets screen."""

    def __init__(self, labels):
        self.buttons = [_Q2Btn(_Button()) for _ in labels]
        self.labels = labels

    def count(self):
        return len(self.buttons)

    def nth(self, i):
        button = self.buttons[i]
        button.inner_text = lambda: self.labels[i]
        return button


class _TargetsPage:
    def __init__(self, labels):
        self.targets = _Targets(labels)

    def locator(self, _selector):
        return self.targets


def test_the_chosen_delivery_button_is_clicked_by_its_index():
    page = _TargetsPage(["Text: (XXX) XXX-0000", "Call: (XXX) XXX-0000"])
    target = q2client.AccessCodeTarget(value="1", display="", kind="voice")
    assert login._click_mfa_target(page, target) is True
    assert [b.inner.events for b in page.targets.buttons] == [[], ["click"]]


@pytest.mark.parametrize("kind", ["sms", "other"])
def test_a_delivery_button_that_is_gone_is_not_replaced_by_another(kind):
    # The page no longer shows the button that was picked. Any other one is
    # a phone number or a channel the person did not choose.
    page = _TargetsPage(["Text: (XXX) XXX-0000"])
    target = q2client.AccessCodeTarget(value="3", display="", kind=kind)
    assert login._click_mfa_target(page, target) is False
    assert page.targets.buttons[0].inner.events == []


class _CodeField(_Button):
    """The code input. `bulk` says whether a whole-value fill lands; `keys`
    what the field holds per key typed (1 a faithful field, 2 one that
    doubles each key)."""

    def __init__(self, bulk=True, keys=1):
        super().__init__()
        self.bulk, self.keys, self.value = bulk, keys, ""

    def fill(self, value):
        self.value = value if (self.bulk or value == "") else ""

    def input_value(self):
        return self.value


class _CodePage:
    def __init__(self, field):
        self.field = field
        self.submit = _Q2Btn(_Button())
        self.keyboard = self

    def type(self, text, delay=None):
        self.field.value += "".join(c * self.field.keys for c in text)

    def locator(self, selector):
        return self.submit if selector == q2client.SEL_MFA_SUBMIT else self.field


@pytest.mark.parametrize("bulk", [True, False])
def test_a_code_that_reads_back_is_submitted(bulk):
    page = _CodePage(_CodeField(bulk=bulk))
    assert login._enter_mfa_code(page, "123456") is True
    assert page.field.value == "123456"
    assert page.submit.inner.events == ["click"]


def test_a_code_that_did_not_land_is_not_submitted():
    # A doubled or partial code uses up the attempt.
    page = _CodePage(_CodeField(bulk=False, keys=2))
    assert login._enter_mfa_code(page, "123456") is False
    assert page.submit.inner.events == []
    assert page.field.value == ""


def test_the_log_names_the_kind_of_delivery_not_its_label(monkeypatch,
                                                           caplog):
    # The button's label carries the masked phone number.
    label = "Text: (XXX) XXX-0000"
    target = q2client.AccessCodeTarget(value="0", display=label, kind="sms")
    monkeypatch.setattr(login, "wait_for", lambda *_a: True)
    monkeypatch.setattr(login, "_read_mfa_targets", lambda _p: (target,))
    monkeypatch.setattr(login.auth_dialog, "choose_target", lambda t: t[0])
    monkeypatch.setattr(login.auth_dialog, "read_otp", lambda: "123456")
    for step in ("_click_mfa_target", "_enter_mfa_code", "_register_device"):
        monkeypatch.setattr(login, step, lambda *_a: True)
    with caplog.at_level("INFO", logger=login.log.name):
        assert login._drive_mfa_cli(_StubPage(), login.parse_args([])) is True
    assert "access code sent via sms" in caplog.text
    assert "0000" not in caplog.text


# ============================================================
# The wait after a challenge
# ============================================================

@pytest.fixture
def probes(monkeypatch):
    """A clock the test moves, and a count of the REST probes sent."""
    state = {"now": 0.0, "sent": 0}

    def _probe(_context):
        state["sent"] += 1
        return False
    monkeypatch.setattr(login.time, "monotonic", lambda: state["now"])
    monkeypatch.setattr(login, "_probe_authenticated", _probe)
    return state


class _RoutePage:
    def __init__(self, route):
        self.url = f"{q2client.APP_UUX}#{route}"


def test_the_probe_is_sent_at_most_once_per_interval(probes):
    probe = login._session_probe(None, _RoutePage("/somewhere"))
    assert probe() is probe() is False
    assert probes["sent"] == 1
    probes["now"] = login.PROBE_INTERVAL_S
    probe()
    assert probes["sent"] == 2


@pytest.mark.parametrize("route, sent", [
    ("/login/mfa/entertarget", 0), ("/login", 0), ("/somewhere", 10)])
def test_the_wait_after_a_challenge_never_probes_on_a_login_route(
        probes, monkeypatch, route, sent):
    # Over VNC the person is on #/login/mfa/* for the whole wait, and a
    # probe there stops the challenge from advancing (DESIGN.md §4.2).
    def _ticks(predicate, _page, _timeout):
        for tick in range(10):
            probes["now"] = tick * 5.0
            assert predicate() is False
        return False
    monkeypatch.setattr(login, "wait_for", _ticks)
    monkeypatch.setattr(login, "_await_outcome", lambda *_a, **_k: "mfa")
    assert login.authenticate(None, _RoutePage(route), login._LogonWatch(),
                              two_factor=login.TWOFACTOR_VNC,
                              args=login.parse_args([]),
                              prefilled=True) is False
    assert probes["sent"] == sent


# ============================================================
# login --check: trusted, refused, or no verdict
# ============================================================

class _CheckContext:
    def on(self, _event, _handler):
        pass


@pytest.fixture
def check(monkeypatch):
    """run_check on a stub browser. `run(submitted, state, status,
    launch_error)` sets what the front half returns, the outcome the poll
    reads, and the logonUser status the watcher saw."""
    def run(*, submitted=True, state=None, status=None, launch_error=None):
        @contextlib.contextmanager
        def browser(_profile_dir, fresh=False):
            if launch_error is not None:
                raise launch_error
            yield _CheckContext(), _StubPage()

        def outcome(_context, _page, watch, **_kwargs):
            watch.status = status
            return state
        monkeypatch.setattr(login, "camoufox", browser)
        monkeypatch.setattr(
            login, "_reveal_prefill_submit",
            lambda _page, _args: login.PREFILLED if submitted else None)
        monkeypatch.setattr(login, "_await_outcome", outcome)
        return login.run_check(login.parse_args(["--check"]))
    return run


def test_the_check_reads_a_signed_in_logon_as_trusted(check):
    assert check(state="authed", status=200) == cli.EXIT_OK


@pytest.mark.parametrize("state,status", [
    ("mfa", 203),
    ("refused", 401),
    ("refused", 403),
])
def test_the_check_reads_a_challenge_or_a_refusal_as_dead(check, state,
                                                          status):
    assert check(state=state, status=status) == cli.EXIT_FAILED


@pytest.mark.parametrize("kwargs", [
    {"state": None, "status": None},
    {"state": None, "status": 503},
    {"submitted": False},
    {"launch_error": RuntimeError("synthetic launch failure")},
], ids=["no outcome", "a 5xx", "form not submitted", "browser did not start"])
def test_the_check_gives_no_verdict_when_it_cannot_tell(check, kwargs):
    # No network, an outage or a page that never offered the form says
    # nothing about the device trust. A 1 would send a person to sign in
    # with a Secure Access Code for nothing.
    assert check(**kwargs) == cli.EXIT_NO_VERDICT


class _NoOutcomePage:
    """A page still on the sign-in route that never signs in or asks for
    a code; it counts each pump of the wait loop."""
    url = "https://example.invalid/login"

    def __init__(self):
        self.pumps = 0


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_logon_ends_the_wait_at_once(monkeypatch, status):
    # The refusal is the bank's answer: waiting out OUTCOME_TIMEOUT_S
    # would only delay it.
    page = _NoOutcomePage()
    watch = login._LogonWatch()
    watch.status = status
    monkeypatch.setattr(login, "_authed_cheap", lambda _p, _w: False)
    monkeypatch.setattr(login, "_is_mfa", lambda _p, _w: False)
    monkeypatch.setattr(login, "pump", lambda p: setattr(p, "pumps", p.pumps + 1))
    assert login._await_outcome(None, page, watch) == "refused"
    assert page.pumps == 0


def test_a_logon_with_no_answer_yet_keeps_waiting(monkeypatch):
    page = _NoOutcomePage()
    watch = login._LogonWatch()
    monkeypatch.setattr(login, "OUTCOME_TIMEOUT_S", 0.05)
    monkeypatch.setattr(login, "_authed_cheap", lambda _p, _w: False)
    monkeypatch.setattr(login, "_is_mfa", lambda _p, _w: False)
    monkeypatch.setattr(login, "pump", lambda p: setattr(p, "pumps", p.pumps + 1))
    assert login._await_outcome(None, page, watch) is None
    assert page.pumps > 0


def test_a_hand_typed_refusal_keeps_the_wait(monkeypatch):
    # A person at the VNC display corrects the entry in the bank's form and
    # submits again; the poll waits for that next answer.
    page = _NoOutcomePage()
    watch = login._LogonWatch()
    watch.status = 401
    monkeypatch.setattr(login, "OUTCOME_TIMEOUT_S", 0.05)
    monkeypatch.setattr(login, "_authed_cheap", lambda _p, _w: False)
    monkeypatch.setattr(login, "_is_mfa", lambda _p, _w: False)
    monkeypatch.setattr(login, "pump", lambda p: setattr(p, "pumps", p.pumps + 1))
    assert login._await_outcome(None, page, watch,
                                stop_on_refusal=False) is None
    assert page.pumps > 0


def _stub_outcome(monkeypatch, state):
    """authenticate's poll replaced by one that returns `state`, recording
    whether it was asked to stop at a refusal."""
    asked = {}

    def outcome(_context, _page, _watch, *, stop_on_refusal=True,
                timeout_s=None):
        asked.update(stop_on_refusal=stop_on_refusal, timeout_s=timeout_s)
        return state
    monkeypatch.setattr(login, "_await_outcome", outcome)
    return asked


def test_a_prefilled_sign_in_stops_at_a_refusal(monkeypatch, caplog):
    watch = login._LogonWatch()
    watch.status = 401
    asked = _stub_outcome(monkeypatch, "refused")
    with caplog.at_level("ERROR"):
        assert login.authenticate(None, _StubPage(), watch,
                                  two_factor=login.TWOFACTOR_CLI, args=None,
                                  prefilled=True) is False
    assert asked == {"stop_on_refusal": True,
                     "timeout_s": login.OUTCOME_TIMEOUT_S}
    assert "refused the sign-in (HTTP 401)" in caplog.text
    assert f"Check {login.USER_ENV} and {login.PASS_ENV}" in caplog.text


def test_a_hand_typed_sign_in_does_not_blame_the_env_file(monkeypatch,
                                                          caplog):
    # Nothing came from the env file, and the person had the whole wait to
    # correct the entry; the last refusal is what is said.
    watch = login._LogonWatch()
    watch.status = 403
    asked = _stub_outcome(monkeypatch, None)
    with caplog.at_level("ERROR"):
        assert login.authenticate(None, _StubPage(), watch,
                                  two_factor=login.TWOFACTOR_VNC,
                                  args=login.parse_args(
                                      ["--mfa-timeout", "77"]),
                                  prefilled=False) is False
    # A person signing in by hand gets --mfa-timeout, which covers a VNC
    # login through the challenge (root AGENTS.md §9).
    assert asked == {"stop_on_refusal": False, "timeout_s": 77}
    assert "within 77s" in caplog.text
    assert "refused the sign-in (HTTP 403)" in caplog.text
    assert "env file" not in caplog.text


@pytest.mark.parametrize("body,expected", [
    (None, "HTTP 401"),
    ({}, "HTTP 401"),
    ({"message": "Synthetic refusal text."},
     "HTTP 401: Synthetic refusal text."),
    ({"data": {"errorMessage": "Synthetic refusal text."}},
     "HTTP 401: Synthetic refusal text."),
    ({"errors": [{"message": "Synthetic refusal text."}]},
     "HTTP 401: Synthetic refusal text."),
    ({"message": "   "}, "HTTP 401"),
], ids=["no body", "empty", "top level", "in data", "in errors", "blank"])
def test_a_refusal_carries_the_banks_own_message(body, expected):
    watch = login._LogonWatch()
    watch.status = 401
    watch.body = body
    assert watch.refusal() == expected


def test_the_check_names_the_env_file_at_a_refusal(check, caplog):
    with caplog.at_level("INFO"):
        assert check(state="refused", status=401) == cli.EXIT_FAILED
    assert "REFUSED (HTTP 401)" in caplog.text
    assert "env file" in caplog.text
    assert "run login" not in caplog.text
