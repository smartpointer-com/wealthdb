"""Unit tests for login._cli_two_factor around the challenge invocation.
Chase refuses it: no push or code is on its way, and the run ends at once.
No sign of it shows: the push may be out all the same, and the run waits for
the approval. A code is out already: no phone is asked for. The page, the
menu and the waits are stubs; no browser, credentials or live navigation.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import auth_dialog  # noqa: E402
import login  # noqa: E402


@pytest.fixture
def flow(monkeypatch):
    """Stub every browser step of _cli_two_factor and record its captures.
    A wait evaluates its predicate once, as a wait whose condition already
    holds (or never will) ends."""
    captures = []
    monkeypatch.setattr(login, "wait_for", lambda pred, _page, _timeout: bool(pred()))
    monkeypatch.setattr(login, "_session_authed", lambda _page, _watch: False)
    monkeypatch.setattr(login, "_capture", lambda _page, _args, name: captures.append(name))
    monkeypatch.setattr(login, "_click_factor", lambda _page, _factor: True)
    monkeypatch.setattr(login, "_click_next", lambda _page: True)
    monkeypatch.setattr(login, "_first_in_frames", lambda _page, _selector: None)
    monkeypatch.setattr(login, "_locate", lambda _page, _selector: None)

    def no_otp():
        raise AssertionError("read_otp prompted after a refused invocation")

    monkeypatch.setattr(auth_dialog, "read_otp", no_otp)

    def run(factor, refused=403, approved=False, invoked=False, phones=()):
        monkeypatch.setattr(
            auth_dialog, "parse_challenge_options",
            lambda _body: auth_dialog.ChallengeMenu(token="t", factors=(),
                                                    phones=phones))
        monkeypatch.setattr(auth_dialog, "choose_factor", lambda _menu: factor)
        watch = login._AuthWatch()
        watch.challenge_options = {}
        watch.invoked = invoked
        watch.invocation_status = refused
        if approved:
            # The session shows once the push wait has begun.
            monkeypatch.setattr(login, "_session_authed",
                                lambda _page, _watch: "push-not-seen" in captures)
        return login._cli_two_factor(
            object(), watch, types.SimpleNamespace(mfa_timeout=300)), captures

    return run


def test_a_refused_push_ends_the_run(flow):
    rc, captures = flow(auth_dialog.FACTOR_INAPP)
    assert rc == 1
    assert captures[-1] == "push-refused"


@pytest.mark.parametrize("factor", [auth_dialog.FACTOR_OTP_SMS, auth_dialog.FACTOR_OTP_VOICE])
def test_a_refused_code_ends_the_run_before_the_prompt(flow, factor):
    rc, captures = flow(factor)
    assert rc == 1
    assert captures[-1] == "code-refused"
    assert "before-otp" not in captures


def test_a_push_with_no_sign_of_it_is_waited_for(flow):
    rc, captures = flow(auth_dialog.FACTOR_INAPP, refused=None, approved=True)
    assert rc == 0
    assert captures[-1] == "push-not-seen"


@pytest.mark.parametrize("invoked, picked", [(False, ["2222"]), (True, [])])
def test_the_phone_is_asked_for_only_while_no_code_is_out(
        flow, monkeypatch, invoked, picked):
    phones = (auth_dialog.Target("1001", "xxx-xxx-1111"),
              auth_dialog.Target("1002", "xxx-xxx-2222"))
    monkeypatch.setattr(auth_dialog, "choose_phone", lambda menu: menu.phones[1])
    monkeypatch.setattr(auth_dialog, "read_otp", lambda: "0" * 8)
    monkeypatch.setattr(login, "_enter_otp", lambda _page, _code: True)
    seen = []

    def select_phone(_page, last4, watch):
        seen.append(last4)
        watch.invoked = True
        return True

    monkeypatch.setattr(login, "_select_phone", select_phone)
    _rc, captures = flow(auth_dialog.FACTOR_OTP_SMS, refused=None,
                         invoked=invoked, phones=phones)
    assert seen == picked
    assert ("after-phone" in captures) is bool(picked)
    assert "before-otp" in captures
