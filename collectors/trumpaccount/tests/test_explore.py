"""Unit tests for the browserless half of explore.py: argument parsing,
the trumpaccount.com origin gate, the click-recorder-JS ↔ Python contract,
the pre-fill's frame gate, and how the credentials reach the session's
redactor.

Synthetic values only (no real credentials or account data).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest import mock

import pytest
from collectorkit import explore as kit_explore

import explore

USERNAME = "parent@example.com"
PASSWORD = "example-password"


# ============================================================
# Argument parsing
# ============================================================

def test_parse_args_defaults():
    args = explore.parse_args([])
    assert args.url == "https://trumpaccount.com/"
    assert args.profile_dir == Path("/secrets/trumpaccount-profile")
    assert args.env_file == Path("/secrets/trumpaccount.env")
    assert args.debug_dir is None          # → /debug/<UTC-ts>/ at runtime
    assert args.max_duration == 3600       # human-in-the-loop: 1 hour
    assert args.dom_interval == 3          # DOM snapshots on by default
    assert args.trace is False             # opt-in: a trace holds input values
    assert args.fresh is False
    assert args.no_prefill is False        # the form is pre-filled
    assert args.verbose is False


def test_parse_args_overrides():
    args = explore.parse_args([
        "--url", "https://trumpaccount.com/us/en/support/",
        "--profile-dir", "/tmp/p",
        "--debug-dir", "/tmp/d",
        "--env-file", "/tmp/e.env",
        "--max-duration", "60",
        "--no-prefill", "--fresh", "-v",
    ])
    assert args.url == "https://trumpaccount.com/us/en/support/"
    assert args.profile_dir == Path("/tmp/p")
    assert args.debug_dir == Path("/tmp/d")
    assert args.env_file == Path("/tmp/e.env")
    assert args.max_duration == 60
    assert args.no_prefill and args.fresh and args.verbose


def test_no_password_flag_exists():
    # Credentials reach the harness via env only (root AGENTS.md §3);
    # a --password flag must never parse.
    with pytest.raises(SystemExit):
        explore.parse_args(["--password", "x"])


# ============================================================
# The trumpaccount.com origin gate
# ============================================================

def test_host_gate_accepts_trumpaccount_and_subdomains():
    for host in ("trumpaccount.com", "www.trumpaccount.com",
                 "employer.trumpaccount.com", "TRUMPACCOUNT.COM"):
        assert explore.HOST_RE.search(host), host


def test_host_gate_rejects_lookalikes_and_third_parties():
    # The plural .com is an unrelated site, the .gov one is the Treasury's
    # information site (no sign-in), and the identity-check, captcha and
    # API hosts must never receive a pre-filled credential.
    for host in ("trumpaccount.com.evil.example", "nottrumpaccount.com",
                 "evil-trumpaccount.com", "trumpaccounts.com",
                 "trumpaccounts.gov", "trumpaccountsplatform.com",
                 "withpersona.com", "inquiry.withpersona.com",
                 "www.google.com", "api.robinhood.com", ""):
        assert not explore.HOST_RE.search(host), host


def test_the_site_gates_snapshots_and_fill_on_one_origin():
    assert explore.SITE.observe_re is explore.HOST_RE
    assert explore.SITE.host_re is explore.HOST_RE
    assert explore.SITE.prefill is True


# ============================================================
# Click-recorder JS ↔ Python contract
# ============================================================

def test_js_uses_the_python_event_prefix():
    # The console listener matches on EVENT_PREFIX (trailing space
    # included); the injected JS must emit exactly that sentinel or every
    # event is silently dropped.
    assert json.dumps(explore.EVENT_PREFIX) in explore.CLICK_RECORDER_JS


def test_js_carries_the_python_host_gate():
    assert json.dumps(explore.HOST_RE.pattern) in explore.CLICK_RECORDER_JS


def test_js_redacts_password_values():
    assert "<redacted>" in explore.CLICK_RECORDER_JS
    assert "type === 'password'" in explore.CLICK_RECORDER_JS


def test_user_selector_leads_with_the_email_conventions():
    first = explore.USER_SELECTOR.split(",")[0].strip()
    assert first == "input[type='email']"
    assert json.dumps(explore.USER_SELECTOR) in explore.CLICK_RECORDER_JS


# ============================================================
# The pre-fill reaches trumpaccount.com frames only
# ============================================================

class _Field:
    """A Playwright Locator resolving to one visible input field."""

    def __init__(self, value=""):
        self.value = value
        self.fill_calls = []

    @property
    def first(self):
        return self

    def count(self):
        return 1

    def is_visible(self):
        return True

    def fill(self, v, timeout=None):
        self.fill_calls.append(v)
        self.value = v

    def input_value(self, timeout=None):
        return self.value


class _Absent(_Field):
    """A Locator that matches nothing."""

    def count(self):
        return 0

    def fill(self, v, timeout=None):
        raise AssertionError("fill() on an absent field")


class _Frame:
    def __init__(self, url, user=None, pwd=None):
        self.url = url
        self._user = user if user is not None else _Absent()
        self._pwd = pwd if pwd is not None else _Absent()

    def locator(self, selector):
        if selector == kit_explore.DEFAULT_PASSWORD_SELECTOR:
            return self._pwd
        return self._user


class _Page:
    def __init__(self, *frames):
        self.frames = list(frames)
        self.url = frames[0].url


def _fill(page) -> bool:
    return kit_explore.prefill_login(
        page, USERNAME, PASSWORD, set(), host_re=explore.HOST_RE,
        user_selector=explore.USER_SELECTOR, log=logging.getLogger("test"))


def test_prefill_fills_a_form_on_the_site():
    user, pwd = _Field(), _Field()
    page = _Page(_Frame("https://trumpaccount.com/login/", user=user, pwd=pwd))
    assert _fill(page)
    assert user.value == USERNAME and pwd.value == PASSWORD


def test_prefill_never_reaches_a_foreign_frame():
    # An identity-check iframe with a login-shaped form beside the app must
    # not receive the credentials, and neither must a lookalike host.
    for url in ("https://inquiry.withpersona.com/verify",
                "https://trumpaccount.com.evil.example/login"):
        user, pwd = _Field(), _Field()
        page = _Page(_Frame("https://trumpaccount.com/"),
                     _Frame(url, user=user, pwd=pwd))
        assert not _fill(page), url
        assert user.fill_calls == [] and pwd.fill_calls == []


# ============================================================
# The credentials feed the redactor, from the env file
# ============================================================

class _Stop(Exception):
    """Ends a harness run where the session would start."""


def _session_redactor(tmp_path, monkeypatch, env_file: Path):
    """The redactor main() hands the recording session, from a run that
    stops there: no profile is touched and no browser starts. What the env
    file sets is undone after."""
    handed = {}

    def from_args(stack, args, *, redact, **kwargs):
        handed["redact"] = redact
        raise _Stop

    monkeypatch.setattr(kit_explore.launch, "prepare_profile_dir",
                        lambda path: None)
    monkeypatch.setattr(kit_explore.Session, "from_args", from_args)
    with mock.patch.dict("os.environ"), pytest.raises(_Stop):
        explore.main(["--env-file", str(env_file),
                      "--profile-dir", str(tmp_path / "profile")])
    return handed["redact"]


@pytest.fixture
def _no_inherited_credentials(monkeypatch):
    for name in (*explore.USER_ENVS, explore.PASS_ENV):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.usefixtures("_no_inherited_credentials")
@pytest.mark.parametrize("user_env", explore.USER_ENVS)
def test_the_env_files_credentials_are_masked(tmp_path, monkeypatch,
                                              user_env):
    # TRUMPACCOUNT_EMAIL is the documented alias: either name masks.
    env = tmp_path / "trumpaccount.env"
    env.write_text(f"{user_env}='{USERNAME}'\n"
                   f"{explore.PASS_ENV}='{PASSWORD}'\n", encoding="utf-8")
    redact = _session_redactor(tmp_path, monkeypatch, env)
    blob = redact(json.dumps({"email": USERNAME, "pw": PASSWORD}))
    assert USERNAME not in blob and PASSWORD not in blob
