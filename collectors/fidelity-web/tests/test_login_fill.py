"""
Tests for the signin fill — that a credential which does not land is
never submitted.

The failure these exist to stop: Fidelity renamed the username input
and turned its `autocomplete` into a token list, so every candidate
selector missed and the code fell through to a last-resort "first
visible text input" fill that verified nothing. When the PVD component
re-rendered under that fill the field ended up empty, the form
submitted blank credentials, and the run reported only "neither 2FA
input nor post-auth URL within 15s" — fifteen seconds and a wrong
diagnosis away from the real cause.

A blank submit is not a harmless no-op either: Fidelity counts it as a
failed sign-in attempt, so a nightly that makes one walks the account
towards a lockout.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402


class FakeInput:
    """An input whose value can be wiped `wipes` times before it
    sticks — a component re-rendering under the fill."""

    def __init__(self, wipes=0, visible=True, count=1):
        self.wipes, self._value = wipes, ""
        self._visible, self._count = visible, count
        self.fills = 0

    # -- locator surface
    def count(self):
        return self._count

    def is_visible(self, timeout=None):
        return self._visible

    @property
    def first(self):
        return self

    def fill(self, value):
        self.fills += 1
        if self.wipes > 0:
            self.wipes -= 1
            self._value = ""
        else:
            self._value = value

    def input_value(self, timeout=None):
        return self._value

    def click(self, timeout=None):
        self.clicked = True


def test_a_value_that_lands_is_accepted_on_the_first_try():
    box = FakeInput()
    assert download._fill_verified(box, "secret-value", "password") is True
    assert box.fills == 1


def test_a_value_wiped_by_a_re_render_is_refilled():
    box = FakeInput(wipes=1)
    assert download._fill_verified(box, "secret-value", "password") is True
    assert box.fills == 2


def test_a_value_that_never_lands_is_reported_rather_than_submitted():
    box = FakeInput(wipes=99)
    assert download._fill_verified(box, "secret-value", "password") is False


def test_the_fill_never_logs_the_value(caplog):
    """It runs on a username and a password; only lengths may be
    logged."""
    caplog.set_level("DEBUG")
    download._fill_verified(FakeInput(wipes=99), "hunter2-secret", "password")
    assert "hunter2-secret" not in caplog.text


def test_a_password_that_will_not_hold_aborts_before_submitting():
    class Page:
        def locator(self, sel):
            return FakeInput(wipes=99)
    with pytest.raises(download.SigninFormError):
        download.fill_password(Page(), "secret-value")


def test_the_form_is_never_submitted_with_an_empty_field():
    """The lockout guard: a blank submit counts against the account."""
    empty, button = FakeInput(), FakeInput()
    empty._value = ""

    class Page:
        def locator(self, sel):
            if sel == download.SEL_LOGIN_BUTTON:
                return button
            return empty
    with pytest.raises(download.SigninFormError) as e:
        download.click_login(Page())
    assert "empty" in str(e.value)
    assert not hasattr(button, "clicked")


def test_a_filled_form_does_submit():
    """Proves the guard above is not vacuous."""
    filled, button = FakeInput(), FakeInput()
    filled._value = "something"

    class Page:
        def locator(self, sel):
            if sel == download.SEL_LOGIN_BUTTON:
                return button
            return filled
    download.click_login(Page())
    assert button.clicked is True


class _SigninPage:
    """The sign-in form as `login` drives it: every field is ``field``,
    and the button is ``button``."""

    def __init__(self, field, button):
        self.field, self.button = field, button

    def goto(self, *a, **k):
        pass

    def locator(self, sel):
        return self.button if sel == download.SEL_LOGIN_BUTTON else self.field


def _signin(monkeypatch, page):
    """Run `login` up to its submit; return its verdict and the captures
    it took."""
    shots = []
    monkeypatch.setattr(download.time, "sleep", lambda s: None)
    monkeypatch.setattr(download, "capture",
                        lambda page, where, label: shots.append(label))
    monkeypatch.setattr(download, "wait_for_signin_or_iua",
                        lambda page, timeout_s: ("signin", None))
    monkeypatch.setattr(download, "fill_username", lambda page, value: None)
    args = types.SimpleNamespace(screenshot_dir=None, vnc=False)
    return download.login(page, args, "user", "secret-value"), shots


def test_a_fill_that_will_not_hold_is_captured_and_fails_the_signin(
        monkeypatch):
    """The capture the message points to is saved, and `login` fails,
    which `download` ends with no verdict like any failed sign-in."""
    button = FakeInput()
    page = _SigninPage(FakeInput(wipes=99), button)
    ok, shots = _signin(monkeypatch, page)
    assert ok is False
    assert shots[-1] == "02-prefill-failed"
    assert not hasattr(button, "clicked")


def test_a_submit_refused_for_an_empty_field_is_captured(monkeypatch):
    button = FakeInput()
    page = _SigninPage(FakeInput(), button)
    monkeypatch.setattr(download, "fill_password", lambda page, value: None)
    ok, shots = _signin(monkeypatch, page)
    assert ok is False
    assert shots[-1] == "03-submit-failed"
    assert not hasattr(button, "clicked")


def test_a_lookback_the_run_cannot_take_is_refused_before_the_signin(
        monkeypatch):
    """No browser opens, so no 2FA code is asked for and no session is
    left open."""
    monkeypatch.setenv(download.USERNAME_ENVS[0], "example-user")
    monkeypatch.setenv(download.PASSWORD_ENVS[0], "example-password")

    def no_browser(*a, **k):
        raise AssertionError("the browser opened")
    monkeypatch.setattr(download, "open_camoufox_context", no_browser)
    with pytest.raises(SystemExit) as e:
        download.run_oneshot(types.SimpleNamespace(lookback="2099-01-01"))
    assert "starts after today" in str(e.value)


def test_the_username_selectors_match_a_tokenized_autocomplete():
    """`autocomplete="username webauthn"` is a space-separated token
    list, so `=` misses it and `~=` does not. That one operator would
    have survived the rename on its own."""
    cands = download.SEL_USERNAME_TEXT_INPUT_CANDIDATES
    assert "input#dom-username-input" in cands
    assert any("autocomplete~=username" in c for c in cands)
    assert not any("autocomplete=username]" in c for c in cands)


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


def test_a_capture_masks_the_login_credentials(tmp_path, monkeypatch):
    # A sign-in capture masks the credentials by value, not only the
    # password inputs.
    monkeypatch.setenv(download.USERNAME_ENVS[0], "example-user")
    monkeypatch.setenv(download.PASSWORD_ENVS[1], "example-password")
    download.capture(_CapturePage("<div>example-user example-password</div>"),
                     tmp_path, "signin")
    (html,) = tmp_path.glob("*-signin.html")
    text = html.read_text()
    assert "example-user" not in text and "example-password" not in text


def test_a_challenge_with_no_terminal_needs_a_person(monkeypatch):
    # With no terminal to type a code into, the sign-in stops at the
    # challenge at once and says so, rather than reading an empty code.
    for name in ("capture", "fill_username", "fill_password", "click_login"):
        monkeypatch.setattr(download, name, lambda *a, **k: None)
    monkeypatch.setattr(download.time, "sleep", lambda s: None)
    monkeypatch.setattr(download, "wait_for_signin_or_iua", lambda page, timeout_s: ("signin", None))
    monkeypatch.setattr(download, "wait_for_mfa_input_or_post_auth",
                        lambda page, timeout_s: ("mfa", object()))
    asked = []
    monkeypatch.setattr(download.cli, "prompt_on_stderr", lambda msg: asked.append(msg) or "")
    monkeypatch.setattr(download.sys, "stdin", types.SimpleNamespace(isatty=lambda: False))
    page = types.SimpleNamespace(goto=lambda *a, **k: None)
    args = types.SimpleNamespace(screenshot_dir=None, vnc=False, mfa_page_timeout=1,
                                 trust_this_browser=True)
    with pytest.raises(download.NeedsPerson):
        download.login(page, args, "user", "secret")
    assert asked == []
