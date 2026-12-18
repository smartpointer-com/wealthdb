"""
CLI-MFA outcome handling: the 2FA code is submitted at most ONCE per
run and the outcome verified — a rejection logs Schwab's own on-page
error verbatim and aborts (re-running the command is the fresh start),
and a dead challenge aborts fast instead of entering the long post-auth
wait. The login form gets one submit gesture plus one DOM-verified
fallback click, never more.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import login  # noqa: E402


POST_AUTH = "https://client.schwab.com/app/accounts/summary/"
PLACEHOLDER = "https://sws-gateway-nr.schwab.com/ui/host/#/placeholder"


def _page():
    page = MagicMock()
    page.frames = []
    return page


# ============================================================
# _verify_mfa_outcome
# ============================================================

def _outcome(monkeypatch, url, input_visible, iframe_visible,
             budget_s=0.5, errors="", errors_before=""):
    monkeypatch.setattr(login, "_live_url", lambda p: url)
    monkeypatch.setattr(login, "_visible_error_text_anywhere",
                        lambda p: errors)
    page = _page()
    page.locator.return_value.is_visible.return_value = iframe_visible
    code_input = MagicMock()
    code_input.is_visible.return_value = input_visible
    return login._verify_mfa_outcome(
        page, code_input, errors_before=errors_before, budget_s=budget_s,
        grace_s=0, poll_s=0.05)


def test_outcome_auth(monkeypatch):
    assert _outcome(monkeypatch, POST_AUTH, False, False) == "auth"


def test_outcome_rejected(monkeypatch):
    # Schwab's own error under the code input is the rejection.
    assert _outcome(monkeypatch, PLACEHOLDER, True, False,
                    errors="The code entered is not valid.") == "rejected"


def test_an_input_still_up_without_an_error_is_no_rejection(monkeypatch):
    # No error from Schwab: the code is waited on to the budget, then the
    # run reports that no answer came.
    assert _outcome(monkeypatch, PLACEHOLDER, True, False) == "unanswered"


def test_an_error_shown_before_the_submit_is_no_rejection(monkeypatch):
    notice = "Never share your code."
    assert _outcome(monkeypatch, PLACEHOLDER, True, False, errors=notice,
                    errors_before=notice) == "unanswered"


def test_a_slow_but_accepted_code_lands(monkeypatch):
    # The input stays up past the grace time with no error, then the
    # signed-in site comes: no rejection is read from the wait.
    urls = iter([PLACEHOLDER] * 5)
    monkeypatch.setattr(login, "_live_url",
                        lambda p: next(urls, POST_AUTH))
    monkeypatch.setattr(login, "_visible_error_text_anywhere", lambda p: "")
    code_input = MagicMock()
    code_input.is_visible.return_value = True
    assert login._verify_mfa_outcome(
        _page(), code_input, budget_s=5, grace_s=0, poll_s=0.01) == "auth"


def test_outcome_login_session_expired(monkeypatch):
    assert _outcome(monkeypatch, PLACEHOLDER, False, True) == "login"


def test_outcome_pending(monkeypatch):
    assert _outcome(monkeypatch, PLACEHOLDER, False, False) == "pending"


def test_outcome_auth_in_another_tab(monkeypatch):
    # The signed-in site can open in a new tab while the challenge page
    # stays where it was.
    page, other = _page(), _page()
    page.context.pages = [page, other]
    other.is_closed.return_value = False
    monkeypatch.setattr(login, "_live_url",
                        lambda p: POST_AUTH if p is other else PLACEHOLDER)
    code_input = MagicMock()
    code_input.is_visible.return_value = True
    assert login._verify_mfa_outcome(
        page, code_input, budget_s=0.5, grace_s=0, poll_s=0.05) == "auth"


# ============================================================
# _run_cli_mfa
# ============================================================

def _wire(monkeypatch, outcomes, submit_results=None,
          codes=("111111", "222222"), form_verdict="progress"):
    calls = {"prompts": 0, "submitted_codes": []}
    monkeypatch.setattr(login, "_submit_login_form", lambda p: form_verdict)
    monkeypatch.setattr(login, "_wait_for_mfa_input",
                        lambda p, timeout_s: ("page :: #code", MagicMock()))

    codes_it = iter(codes)

    def prompt():
        calls["prompts"] += 1
        return next(codes_it)

    monkeypatch.setattr(login, "_prompt_for_mfa_code", prompt)

    submits_it = iter(submit_results or ["click"] * 4)

    def submit_mfa(_page, _locator, c):
        calls["submitted_codes"].append(c)
        return next(submits_it)

    monkeypatch.setattr(login, "_submit_mfa_code", submit_mfa)
    outcomes_it = iter(outcomes)
    monkeypatch.setattr(login, "_verify_mfa_outcome",
                        lambda _page, _code_input, **_k: next(outcomes_it))
    monkeypatch.setattr(login, "_visible_error_text_anywhere", lambda p: "")
    monkeypatch.setattr(login.time, "sleep", lambda s: None)
    return calls


def test_clean_landing_needs_one_code(monkeypatch):
    calls = _wire(monkeypatch, outcomes=["auth"])
    assert login._run_cli_mfa(MagicMock(), None, mfa_wait_s=300) == "ok"
    assert calls["prompts"] == 1


def test_rejection_is_terminal_after_one_submission(monkeypatch):
    calls = _wire(monkeypatch, outcomes=["rejected"])
    assert login._run_cli_mfa(MagicMock(), None, mfa_wait_s=300) == "abort"
    assert calls["prompts"] == 1
    assert calls["submitted_codes"] == ["111111"]


def test_login_form_back_aborts(monkeypatch):
    calls = _wire(monkeypatch, outcomes=["login"])
    assert login._run_cli_mfa(MagicMock(), None, mfa_wait_s=300) == "abort"
    assert calls["prompts"] == 1


def test_pending_defers_to_the_long_wait(monkeypatch):
    calls = _wire(monkeypatch, outcomes=["pending"])
    assert login._run_cli_mfa(MagicMock(), None, mfa_wait_s=300) == "ok"
    assert calls["prompts"] == 1


def test_an_unanswered_code_aborts_after_one_submission(monkeypatch,
                                                         caplog):
    import logging as _logging
    calls = _wire(monkeypatch, outcomes=["unanswered"])
    with caplog.at_level(_logging.ERROR, logger="schwab-web.login"):
        assert login._run_cli_mfa(MagicMock(), None,
                                  mfa_wait_s=300) == "abort"
    assert calls["submitted_codes"] == ["111111"]
    assert any("no answer to the 2FA code" in r.getMessage()
               for r in caplog.records)


def test_the_error_reading_before_the_code_reaches_the_verdict(
        monkeypatch):
    calls = _wire(monkeypatch, outcomes=["auth"])
    seen = {}
    monkeypatch.setattr(login, "_visible_error_text_anywhere",
                        lambda p: "Never share your code.")
    monkeypatch.setattr(
        login, "_verify_mfa_outcome",
        lambda _p, _c, *, errors_before: seen.update(before=errors_before)
        or "auth")
    assert login._run_cli_mfa(MagicMock(), None, mfa_wait_s=300) == "ok"
    assert seen == {"before": "Never share your code."}
    assert calls["prompts"] == 1


def test_a_sign_in_in_another_tab_needs_no_code(monkeypatch):
    # No code input came, but the signed-in site opened in a new tab.
    calls = _wire(monkeypatch, outcomes=[])
    monkeypatch.setattr(login, "_wait_for_mfa_input",
                        lambda p, timeout_s: None)
    page, other = _page(), _page()
    page.context.pages = [page, other]
    other.is_closed.return_value = False
    monkeypatch.setattr(login, "_live_url",
                        lambda p: POST_AUTH if p is other else PLACEHOLDER)
    assert login._run_cli_mfa(page, None, mfa_wait_s=300) == "ok"
    assert calls["prompts"] == 0


def test_wait_for_mfa_input_sees_a_sign_in_in_another_tab(monkeypatch):
    page, other = _page(), _page()
    page.context.pages = [page, other]
    other.is_closed.return_value = False
    monkeypatch.setattr(login, "_live_url",
                        lambda p: POST_AUTH if p is other else PLACEHOLDER)
    assert login._wait_for_mfa_input(page, timeout_s=5) is None
    page.locator.assert_not_called()      # no input was looked for


def test_empty_code_aborts(monkeypatch):
    calls = _wire(monkeypatch, outcomes=[], codes=("",))
    assert login._run_cli_mfa(MagicMock(), None, mfa_wait_s=300) == "abort"
    assert calls["submitted_codes"] == []


def test_an_unsubmittable_code_falls_back_to_manual(monkeypatch):
    calls = _wire(monkeypatch, outcomes=[], submit_results=[None])
    assert login._run_cli_mfa(MagicMock(), None, mfa_wait_s=300) == "manual"
    assert calls["prompts"] == 1
    assert calls["submitted_codes"] == ["111111"]


def test_unsubmittable_form_falls_back_to_manual(monkeypatch):
    calls = _wire(monkeypatch, outcomes=[], form_verdict="failed")
    assert login._run_cli_mfa(MagicMock(), None, mfa_wait_s=300) == "manual"
    assert calls["prompts"] == 0


def test_login_error_aborts_before_any_mfa(monkeypatch):
    calls = _wire(monkeypatch, outcomes=[], form_verdict="error")
    assert login._run_cli_mfa(MagicMock(), None, mfa_wait_s=300) == "abort"
    assert calls["prompts"] == 0
    assert calls["submitted_codes"] == []


def test_error_text_prefers_alerts_and_dedupes():
    page = MagicMock()
    page.evaluate.return_value = {
        "alerts": ["Please call for assistance.",
                   "Enter a valid 6 digit security code."],
        "other": ["More info about security code ... Close"],
    }
    assert login._visible_error_text(page) == (
        "Please call for assistance.\n"
        "  - Enter a valid 6 digit security code.")
    page.evaluate.return_value = {
        "alerts": [],
        "other": ["Enter a valid 6 digit security code.",
                  "Enter a valid 6 digit security code."],
    }
    assert login._visible_error_text(page) == (
        "Enter a valid 6 digit security code.")


def test_rejection_reports_schwabs_own_words(monkeypatch, caplog):
    import logging as _logging
    _wire(monkeypatch, outcomes=["rejected"])
    monkeypatch.setattr(login, "_visible_error_text_anywhere",
                        lambda p: "The code entered is not valid.")
    with caplog.at_level(_logging.WARNING, logger="schwab-web.login"):
        assert login._run_cli_mfa(MagicMock(), None, mfa_wait_s=300) == "abort"
    assert any("Schwab reports:\n  - The code entered is not valid."
               in r.message for r in caplog.records)


# ============================================================
# _submit_login_form — one gesture + one DOM-verified fallback
# ============================================================

def _form_page(monkeypatch, *, pwd_count=1, progress=(),
               error_text="", pwd_still_present=True,
               button_counts=(1, 1, 1)):
    """A page whose gateway iframe exposes a password field and Log In
    button candidates. `progress` is the sequence of
    _wait_iframe_progress results."""
    page = MagicMock()
    page.frames = []
    gateway = MagicMock()
    page.frame_locator.return_value = gateway

    pwd = MagicMock()
    pwd.count.return_value = pwd_count
    buttons = []
    for c in button_counts:
        b = MagicMock()
        b.count.return_value = c
        buttons.append(b)

    def locate(sel):
        if "password" in sel.lower():
            return pwd
        loc = MagicMock()
        loc.first = buttons[locate.calls % len(buttons)]
        locate.calls += 1
        return loc
    locate.calls = 0
    gateway.locator.side_effect = locate

    progress_it = iter(progress)
    monkeypatch.setattr(login, "_wait_iframe_progress",
                        lambda p, b, timeout_s: next(progress_it, False))
    monkeypatch.setattr(login, "_iframe_url", lambda p: "about:blank")
    monkeypatch.setattr(login, "_visible_error_text_anywhere",
                        lambda p: error_text)
    monkeypatch.setattr(login, "_password_field_present",
                        lambda g: pwd_still_present)
    monkeypatch.setattr(login.time, "sleep", lambda s: None)
    return page, pwd, buttons


def _real_clicks(button):
    """The clicks made on `button`, trial clicks left out."""
    return sum(1 for c in button.click.call_args_list
               if not c.kwargs.get("trial"))


def _covered(*_args, trial=False, **_kwargs):
    """A click on a button that fails Playwright's actionability checks:
    the trial and the click both raise before anything goes out."""
    raise TimeoutError("Timeout 10000ms exceeded.")


def _raises_after_trial(*_args, trial=False, **_kwargs):
    """A click whose trial passes; the click goes out, then raises."""
    if not trial:
        raise TimeoutError("Timeout 10000ms exceeded.")


def test_enter_that_progresses_is_the_only_gesture(monkeypatch):
    page, pwd, buttons = _form_page(monkeypatch, progress=(True,))
    assert login._submit_login_form(page) == "progress"
    pwd.press.assert_called_once_with("Enter")
    assert not any(b.click.called for b in buttons)


def test_stalled_enter_gets_exactly_one_fallback_click(monkeypatch):
    page, pwd, buttons = _form_page(monkeypatch,
                                       progress=(False, True))
    assert login._submit_login_form(page) == "progress"
    pwd.press.assert_called_once_with("Enter")
    assert sum(1 for b in buttons if b.click.called) == 1


def test_no_progress_after_fallback_never_clicks_again(monkeypatch):
    page, pwd, buttons = _form_page(monkeypatch,
                                       progress=(False, False))
    assert login._submit_login_form(page) == "failed"
    assert sum(_real_clicks(b) for b in buttons) == 1


def test_on_page_error_is_reported_and_terminal(monkeypatch, caplog):
    import logging as _logging
    page, pwd, buttons = _form_page(
        monkeypatch, progress=(False,),
        error_text="Login information is incorrect.")
    with caplog.at_level(_logging.ERROR, logger="schwab-web.login"):
        assert login._submit_login_form(page) == "error"
    assert not any(b.click.called for b in buttons)
    assert any("Login information is incorrect." in r.message
               for r in caplog.records)


def test_ambiguous_mid_transition_state_never_resubmits(monkeypatch):
    # Enter dispatched, form gone, but the gateway never moved: a second
    # submit could double up, so nothing else may be clicked.
    page, pwd, buttons = _form_page(monkeypatch, progress=(False,),
                                       pwd_still_present=False)
    assert login._submit_login_form(page) == "failed"
    assert not any(b.click.called for b in buttons)


def test_a_fallback_click_that_raised_is_the_last_gesture(monkeypatch):
    # The click may have gone out before it raised: the next candidate is
    # the same Log In button by text or type, so it is never clicked, and
    # the wait still tells whether the first click registered.
    page, pwd, buttons = _form_page(monkeypatch, progress=(False, True))
    buttons[0].click.side_effect = _raises_after_trial
    assert login._submit_login_form(page) == "progress"
    assert [_real_clicks(b) for b in buttons] == [1, 0, 0]


def test_a_button_that_fails_its_trial_gives_way_to_the_next(monkeypatch):
    # Nothing went out on the first candidate, so the next one gets the
    # only click, and that click ends the loop.
    page, pwd, buttons = _form_page(monkeypatch, progress=(False, False))
    buttons[0].click.side_effect = _covered
    assert login._submit_login_form(page) == "failed"
    assert [_real_clicks(b) for b in buttons] == [0, 1, 0]


def test_an_enter_that_raised_still_waits_for_progress(monkeypatch):
    # The key may have gone out before the press raised: the gateway gets
    # the same wait as after a clean Enter, before any click.
    page, pwd, buttons = _form_page(monkeypatch, progress=(True,))
    pwd.press.side_effect = TimeoutError("Timeout 30000ms exceeded.")
    assert login._submit_login_form(page) == "progress"
    assert not any(b.click.called for b in buttons)


def test_an_enter_that_raised_with_the_form_gone_is_not_resubmitted(
        monkeypatch):
    page, pwd, buttons = _form_page(monkeypatch, progress=(False,),
                                       pwd_still_present=False)
    pwd.press.side_effect = TimeoutError("Timeout 30000ms exceeded.")
    assert login._submit_login_form(page) == "failed"
    assert not any(b.click.called for b in buttons)


# ============================================================
# --trace on the download path
# ============================================================

def test_download_path_records_and_saves_a_trace(monkeypatch, tmp_path):
    import contextlib

    opened: list = []
    context = MagicMock()
    context.new_page.return_value.goto.side_effect = RuntimeError("stop")

    @contextlib.contextmanager
    def fake_context(profile_dir, trace):
        opened.append(trace)
        yield context

    monkeypatch.setattr(login, "open_camoufox_context", fake_context)
    monkeypatch.delenv(login.LOGIN_ID_ENV, raising=False)
    monkeypatch.delenv(login.PASSWORD_ENV, raising=False)
    rc = login.run_manual(tmp_path / "profile", tmp_path / "debug",
                          bronze_dir=tmp_path / "bronze", mfa_timeout_s=1,
                          trace=True)
    assert rc == 1
    assert opened == [True]
    context.tracing.stop.assert_called_once()


# ============================================================
# run_manual: the --mfa-timeout wait and the exit codes
# ============================================================

def _signed_in_run(monkeypatch, walk, cli_mfa=lambda *a, **k: "ok"):
    """Wire run_manual to a stub browser that signs in at once, with
    `walk` in place of download.walk. Returns run_manual's kwargs."""
    import contextlib

    context = MagicMock()

    @contextlib.contextmanager
    def fake_context(profile_dir, trace):
        yield context

    monkeypatch.setattr(login, "open_camoufox_context", fake_context)
    monkeypatch.setenv(login.LOGIN_ID_ENV, "example-id")
    monkeypatch.setenv(login.PASSWORD_ENV, "example-pass")
    monkeypatch.setattr(login, "_prefill_login_iframe", lambda *a: None)
    monkeypatch.setattr(login, "_run_cli_mfa", cli_mfa)
    monkeypatch.setattr(login, "_wait_for_post_auth",
                        lambda ctx, timeout_s: context.new_page.return_value)
    monkeypatch.setattr(login, "_live_url", lambda p: POST_AUTH)
    monkeypatch.setattr(login.time, "sleep", lambda s: None)
    monkeypatch.setattr(login.download, "walk", walk)


def _run(tmp_path, **kw):
    return login.run_manual(tmp_path / "profile", None,
                            bronze_dir=tmp_path / "bronze",
                            mfa_timeout_s=kw.pop("mfa_timeout_s", 300), **kw)


def test_cli_mfa_without_credentials_submits_nothing(monkeypatch, tmp_path,
                                                    caplog):
    """Without both credentials the form is neither filled nor
    submitted, and the warning names the verb that signs in by hand."""
    calls = []
    _signed_in_run(monkeypatch, lambda *a, **k: {"status": "complete"},
                   cli_mfa=lambda *a, **k: calls.append("cli-mfa") or "ok")
    monkeypatch.setattr(login, "_prefill_login_iframe",
                        lambda *a: calls.append("prefill"))
    monkeypatch.delenv(login.PASSWORD_ENV)
    with caplog.at_level("WARNING", logger=login.log.name):
        _run(tmp_path)
    assert calls == []
    assert "nothing is submitted" in caplog.text
    assert "schwab-web vnc-login" in caplog.text


def test_cli_mfa_without_a_terminal_names_vnc_login(monkeypatch, tmp_path):
    import io
    monkeypatch.setattr(login, "maybe_source_env_files", lambda args: None)
    monkeypatch.setattr(login.cli, "guard_errors", lambda: None)
    monkeypatch.setattr(login.sys, "stdin", io.StringIO())
    with pytest.raises(SystemExit) as exc:
        login.main(["--profile-dir", str(tmp_path / "profile"),
                    "--bronze-dir", str(tmp_path / "bronze"), "--cli-mfa"])
    assert "schwab-web vnc-login" in str(exc.value.code)
    assert "--no-cli-mfa" not in str(exc.value.code)


def test_mfa_timeout_reaches_the_first_mfa_wait(monkeypatch, tmp_path):
    waits = []
    _signed_in_run(monkeypatch, lambda *a, **k: {"status": "complete"},
                   cli_mfa=lambda page, shots, *, mfa_wait_s:
                   waits.append(mfa_wait_s) or "ok")
    assert _run(tmp_path, mfa_timeout_s=42) == 0
    assert waits == [42]


def test_the_post_auth_wait_gets_what_the_2fa_wait_left(monkeypatch,
                                                        tmp_path, caplog):
    """--mfa-timeout covers both waits: after a CLI-MFA that gave up, the
    wait for the signed-in site gets only what is left of it, and the
    log names the verb that signs in by hand."""
    import logging as _logging
    clock = [1000.0]
    waits = []

    def cli_mfa(page, shots, *, mfa_wait_s):
        clock[0] += 290            # the 2FA wait ran out
        return "manual"

    _signed_in_run(monkeypatch, lambda *a, **k: {"status": "complete"},
                   cli_mfa=cli_mfa)
    monkeypatch.setattr(login.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(login, "_wait_for_post_auth",
                        lambda ctx, timeout_s: waits.append(timeout_s))
    with caplog.at_level(_logging.INFO, logger="schwab-web.login"):
        assert _run(tmp_path, mfa_timeout_s=300) == 7
    assert waits == [10]
    text = caplog.text
    assert "vnc-login" in text
    assert "open a VNC session" not in text


def test_the_post_auth_wait_reads_the_pages_once_with_no_time_left(
        monkeypatch):
    page = _page()
    page.is_closed.return_value = False
    context = MagicMock()
    context.pages = [page]
    monkeypatch.setattr(login, "_live_url", lambda p: POST_AUTH)
    assert login._wait_for_post_auth(context, 0) is page


def test_a_dry_run_walk_exits_zero(monkeypatch, tmp_path):
    _signed_in_run(monkeypatch, lambda *a, **k: {"status": "dry-run"})
    assert _run(tmp_path, dry_run=True) == 0


def test_a_walk_that_finds_no_accounts_fails(monkeypatch, tmp_path):
    # walk() returns its summary still in-progress when the account
    # selector yields nothing; that is a failed run, not an empty one.
    _signed_in_run(monkeypatch, lambda *a, **k: {
        "status": "in-progress", "statements": [], "transactions": []})
    assert _run(tmp_path) == 1


@pytest.mark.parametrize("kind", ["statements", "transactions"])
def test_an_account_whose_files_are_missing_makes_the_run_short(
        monkeypatch, tmp_path, kind):
    summary = {"status": "complete", "statements": [{}],
               "transactions": [{}]}
    _signed_in_run(monkeypatch, lambda *a, **k: summary)
    assert _run(tmp_path) == 0
    summary[kind] = [{}, {"error": "synthetic"}]
    assert _run(tmp_path) == login.cli.EXIT_SHORT == 4


def test_documents_missing_from_an_account_make_the_run_short(
        monkeypatch, tmp_path):
    summary = {"status": "complete", "transactions": [],
               "statements": [{"missing": 0}]}
    _signed_in_run(monkeypatch, lambda *a, **k: summary)
    assert _run(tmp_path) == 0
    summary["statements"] = [{"missing": 0}, {"missing": 2}]
    assert _run(tmp_path) == login.cli.EXIT_SHORT


def test_an_interrupt_exits_130(monkeypatch, tmp_path):
    def interrupted(*a, **k):
        raise KeyboardInterrupt
    _signed_in_run(monkeypatch, interrupted)
    assert _run(tmp_path) == 130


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


def test_a_landmark_masks_the_login_credentials(tmp_path, monkeypatch):
    # A sign-in capture masks the credentials by value, not only the
    # password inputs.
    monkeypatch.setenv(login.LOGIN_ID_ENV, "example-login")
    monkeypatch.setenv(login.PASSWORD_ENV, "example-password")
    login.maybe_screenshot(
        _CapturePage("<div>example-login example-password</div>"),
        tmp_path, "signin")
    (html,) = tmp_path.glob("*-signin.html")
    text = html.read_text()
    assert "example-login" not in text and "example-password" not in text
