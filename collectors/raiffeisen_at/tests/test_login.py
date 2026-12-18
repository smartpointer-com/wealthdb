"""Unit tests for login.py's browserless surface: argument parsing (the
standard fleet flags + the collector's own), credential loading, the OIDC
Bearer harvest, and the auth-state helpers driven against stub objects — no
browser needed.

Synthetic values only.
"""
from __future__ import annotations

import contextlib
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import login  # noqa: E402


# ============================================================
# Argument parsing — the contract bin/wealthdb-collect relies on
# ============================================================

def test_parse_args_defaults():
    args = login.parse_args([])
    assert args.profile_dir == Path("/secrets/raiffeisen_at-profile")
    assert args.env_file == Path("/secrets/raiffeisen_at.env")
    assert args.bronze_dir is None
    assert args.cli_mfa is True
    assert args.check is False
    assert args.fresh is False
    assert args.dry_run is False
    assert args.no_documents is False
    assert args.mfa_timeout == login.PUSHTAN_TIMEOUT_S
    assert args.lookback is None          # standard download flag present
    assert args.verbose is False


def test_parse_args_download_flags():
    args = login.parse_args([
        "--bronze-dir", "/data", "--lookback", "1y", "--dry-run",
        "--no-documents", "--no-cli-mfa", "--fresh", "-v",
    ])
    assert args.bronze_dir == Path("/data")
    assert args.lookback == "1y"
    assert args.dry_run and args.no_documents and args.fresh and args.verbose
    assert args.cli_mfa is False


def test_a_sign_in_without_a_bronze_dir_is_refused(monkeypatch):
    # The session does not persist, so a sign-in that fetches nothing
    # would fire a pushTAN for nothing: refused before any browser starts.
    def no_browser(*a, **kw):
        raise AssertionError("a browser was started")

    monkeypatch.setattr(login, "camoufox", no_browser)
    assert login.main([]) == 2


def test_no_password_flag_exists():
    # Credentials reach the driver via env only (root AGENTS.md §3).
    import pytest
    with pytest.raises(SystemExit):
        login.parse_args(["--password", "x"])


def test_lookback_rejects_garbage():
    import pytest
    with pytest.raises(SystemExit):
        login.parse_args(["--lookback", "banana"])


# ============================================================
# Credential loading — the three env vars (username / PIN / region)
# ============================================================

def test_load_credentials_reads_all_three(monkeypatch, tmp_path):
    monkeypatch.setenv(login.USER_ENV, "3V000042")
    monkeypatch.setenv(login.PASS_ENV, "12345")
    monkeypatch.setenv(login.REGION_ENV, "zz00")
    user, pwd, region = login._load_credentials(tmp_path / "absent.env")
    assert (user, pwd, region) == ("3V000042", "12345", "zz00")


def test_the_env_file_wins_over_an_exported_credential(monkeypatch, tmp_path):
    env = tmp_path / "raiffeisen_at.env"
    env.write_text(f"{login.PASS_ENV}=from-file\n")
    monkeypatch.setenv(login.USER_ENV, "3V000042")
    monkeypatch.setenv(login.PASS_ENV, "exported")
    monkeypatch.setenv(login.REGION_ENV, "zz00")
    assert login._load_credentials(env)[1] == "from-file"


# ============================================================
# Bearer harvest + auth headers
# ============================================================

class _Req:
    def __init__(self, url, headers):
        self.url = url
        self.headers = headers


def test_watch_harvests_bearer_from_api_request():
    w = login._Watch()
    # A non-API request is ignored.
    w._on_request(_Req("https://mein.elba.raiffeisen.at/assets/x.js",
                       {"authorization": "Bearer nope"}))
    assert w.bearer is None
    # An /api/ request's Bearer is captured.
    w._on_request(_Req("https://mein.elba.raiffeisen.at/api/x/rest/produkte",
                       {"authorization": "Bearer TOK123"}))
    assert w.bearer == "TOK123"


def test_api_headers_includes_bearer_when_present():
    w = login._Watch()
    assert "Authorization" not in login.api_headers(w)
    w.bearer = "TOK123"
    h = login.api_headers(w)
    assert h["Authorization"] == "Bearer TOK123"
    assert h["Accept"] == "application/json"


def test_watch_harvests_bearer_from_token_response():
    # The token exchange's own response body is the authoritative Bearer
    # source (in case the per-request header harvest misses it).
    class _Resp:
        url = "https://sso.raiffeisen.at/as/token.oauth2"

        class request:
            method = "POST"

        @staticmethod
        def json():
            return {"access_token": "FROMTOKEN", "id_token": "x"}
    w = login._Watch()
    w._on_response(_Resp())
    assert w.bearer == "FROMTOKEN"


# ============================================================
# Auth-state detection — the Bearer is the gate, never the shared URL
# ============================================================

def test_probe_authenticated_requires_a_bearer():
    # Without a harvested Bearer the probe never fires (produkte 401s on
    # cookies alone), so it is False before any token is in hand — no
    # context call is even attempted.
    w = login._Watch()
    assert w.bearer is None
    assert login._probe_authenticated(context=None, watch=w) is False

# ============================================================
# The sign-in submit, the session probe, the pushTAN announcement
# ============================================================

class _FormPage:
    """A page whose locator(...).first names the selector it came from."""

    def locator(self, selector):
        return types.SimpleNamespace(first=("first", selector))


def test_the_sign_in_submits_once_by_its_button_else_enter_in_the_pin(
        monkeypatch):
    # The click may go out before it raises, and a second submit would
    # fire a second pushTAN: loginform.submit_once makes the one gesture.
    calls = []
    results = iter(["click", "enter", None])

    def submit_once(choices, *, what):
        calls.append((choices, what))
        return next(results)

    monkeypatch.setattr(login.loginform, "submit_once", submit_once)
    page = _FormPage()
    assert [login._submit(page) for _ in range(3)] == [True, True, False]
    assert calls[0] == ([(("first", login.elba.SEL_SUBMIT), "click"),
                         (("first", login.elba.SEL_PIN), "enter")],
                        "the sign-in form")



class _Card:
    """One saved-user card locator; `clicks` records the clicks that went
    out. `covered` fails Playwright's actionability checks, so the trial and
    the click both raise before anything goes out. `raises` lets the trial
    pass and makes the click go out and then raise, the way a navigation
    that detaches the card does."""

    def __init__(self, clicks, selector, present=True, covered=False,
                 raises=False):
        self._clicks = clicks
        self._selector = selector
        self._present = present
        self._covered = covered
        self._raises = raises
        self.first = self

    def count(self):
        return 1 if self._present else 0

    def click(self, timeout=None, trial=False):
        if self._covered:
            raise TimeoutError("Timeout 5000ms exceeded.")
        if trial:
            return
        self._clicks.append(self._selector)
        if self._raises:
            raise TimeoutError("Timeout 5000ms exceeded.\nCall log:\n"
                               "  - cookie: SYNTHETICSECRET")


class _CardPage:
    def __init__(self, *, row=True, covered=False, raises=False,
                 host_covered=False):
        self.clicks = []
        self._cards = {
            login.elba.SEL_PROFILE_CARD_CLICK: _Card(
                self.clicks, "row", present=row, covered=covered,
                raises=raises),
            login.elba.SEL_PROFILE_CARD: _Card(
                self.clicks, "host", covered=host_covered),
        }

    def locator(self, selector):
        return self._cards[selector]


def test_the_saved_user_card_gets_one_click_on_its_row():
    page = _CardPage()
    assert login._click_profile_card(page) is True
    assert page.clicks == ["row"]


def test_a_card_click_that_raised_is_not_followed_by_a_host_click(caplog):
    # The click fires the pushTAN and may have gone out before it raised:
    # a host click could fire a second one.
    page = _CardPage(raises=True)
    with caplog.at_level("WARNING", logger=login.log.name):
        assert login._click_profile_card(page) is True
    assert page.clicks == ["row"]
    assert "may have gone out" in caplog.text
    assert "SYNTHETICSECRET" not in caplog.text


def test_the_card_host_is_clicked_only_when_the_row_is_absent():
    page = _CardPage(row=False)
    assert login._click_profile_card(page) is True
    assert page.clicks == ["host"]


def test_a_row_that_fails_its_trial_gives_way_to_the_host():
    # Nothing went out on the row, so the host gets the only click.
    page = _CardPage(covered=True)
    assert login._click_profile_card(page) is True
    assert page.clicks == ["host"]


def test_no_clickable_card_is_no_click():
    page = _CardPage(covered=True, host_covered=True)
    assert login._click_profile_card(page) is False
    assert page.clicks == []


def _probe(monkeypatch, *, alive=False, signin=False, launch_fails=False):
    """run_check over a stub browser: a session that is alive or not, a
    sign-in page that shows or not, or a browser that does not start."""
    @contextlib.contextmanager
    def camoufox(*a, **kw):
        if launch_fails:
            raise RuntimeError("browser did not start\nCall log:\n  - x")
        yield object(), types.SimpleNamespace(goto=lambda *a, **kw: None)

    monkeypatch.setattr(login, "camoufox", camoufox)
    monkeypatch.setattr(login, "_Watch",
                        lambda: types.SimpleNamespace(attach=lambda c: None))
    monkeypatch.setattr(login, "wait_for", lambda pred, page, t: pred())
    monkeypatch.setattr(login, "_probe_authenticated", lambda c, w: alive)
    monkeypatch.setattr(login, "_signin_shown", lambda page: signin)
    return login.run_check(types.SimpleNamespace(profile_dir=Path("/x")))


def test_check_alive_is_0(monkeypatch):
    assert _probe(monkeypatch, alive=True) == 0


def test_check_dead_is_1_only_when_the_sign_in_shows(monkeypatch):
    assert _probe(monkeypatch, signin=True) == 1


def test_check_with_neither_is_no_verdict(monkeypatch):
    assert _probe(monkeypatch) == login.cli.EXIT_NO_VERDICT == 3


def test_check_whose_browser_did_not_start_is_no_verdict(monkeypatch):
    assert _probe(monkeypatch, launch_fails=True) == 3


def _announce(monkeypatch, caplog, *, screen, code=None):
    """authenticate's CLI path up to the wait for approval, with the
    pushTAN screen up or not and a code read or not."""
    monkeypatch.setattr(login, "_drive_to_pushtan", lambda *a: True)
    monkeypatch.setattr(login, "wait_for", lambda pred, page, t: screen)
    monkeypatch.setattr(login, "_read_vergleichswert", lambda page: code)
    monkeypatch.setattr(login, "_probe_authenticated", lambda c, w: False)
    monkeypatch.setattr(login, "_capture", lambda *a: None)
    waited = []
    monkeypatch.setattr(login, "_wait_for_auth",
                        lambda *a: waited.append(1) or True)
    watch = types.SimpleNamespace(pushtan_display=None)
    args = types.SimpleNamespace(debug=False)
    caplog.set_level("INFO")
    ok = login.authenticate(object(), object(), watch, args=args,
                            cli_mfa=True, pushtan_timeout=1)
    return ok, waited, caplog.text


def test_no_pushtan_is_announced_when_its_screen_did_not_appear(
        monkeypatch, caplog):
    ok, waited, text = _announce(monkeypatch, caplog, screen=False)
    assert ok is False and not waited
    assert "pushTAN sent" not in text
    assert "did not appear" in text and "vnc-login" in text


def test_the_pushtan_is_announced_with_its_vergleichswert(monkeypatch, caplog):
    ok, waited, text = _announce(monkeypatch, caplog, screen=True, code="4711")
    assert ok and waited
    assert "Vergleichswert (compare on your phone): 4711" in text


def test_a_vergleichswert_that_could_not_be_read_is_said(monkeypatch, caplog):
    ok, waited, text = _announce(monkeypatch, caplog, screen=True)
    assert ok and waited
    assert "could not be read" in text


# ============================================================
# Failures that show before the pushTAN
# ============================================================

def test_a_bronze_dir_that_does_not_exist_ends_the_run_before_the_browser(
        monkeypatch, tmp_path):
    import pytest

    def no_browser(*a, **kw):
        raise AssertionError("a browser was started")

    monkeypatch.setattr(login, "camoufox", no_browser)
    args = login.parse_args(["--bronze-dir", str(tmp_path / "absent")])
    with pytest.raises(SystemExit, match="does not exist"):
        login.run_login_and_fetch(args)


def test_an_unknown_region_is_named_without_quotes(monkeypatch, caplog):
    monkeypatch.setattr(login, "_load_credentials",
                        lambda env_file: ("1234", "pin", "zz99"))
    watch = types.SimpleNamespace(
        mandanten=[{"code": "zz01", "verfuegerKennung": "ELXXX01V",
                    "sortOrder": 1}])
    args = types.SimpleNamespace(env_file=None, debug=False)
    assert login._drive_login_form(object(), object(), watch, args) is False
    line = caplog.records[-1].getMessage()
    assert line.startswith(f"{login.REGION_ENV}: ")
    assert "zz99" in line
    assert not line.startswith(f"{login.REGION_ENV}: \"")
    assert "\\'" not in line
