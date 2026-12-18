"""Tests for explore.py, the hand-driven discovery recorder.

The harness issues no navigation and no clicks of its own, so there is no
route policy to pin here. What is worth pinning is what this collector
decides about what reaches disk: that the contract number is masked in the
DOM captures, the host test that selects which frames are captured, and
the CLI defaults that keep artifacts out of bronze. The shared recording
machinery (collectorkit.explore) is tested in collectorkit.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path

import pytest

import explore
from collectorkit import debugcap
from collectorkit import explore as kit


# --------------------------------------------------------------------
# Redaction — the contract number must not reach an artifact
# --------------------------------------------------------------------

# collectorkit's SecretRedactorTest owns the redactor's contract — every
# wire spelling, longest-secret-first, the falsy identity. What belongs
# here is only that this collector's own artifacts route through it.


# --------------------------------------------------------------------
# Frame selection
# --------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "https://ebanking-ch.ubs.com/workbench/WorkbenchOpenAction.do",
    "https://ebanking-ch3.ubs.com/app/OQJ/1/ebanking/spa.html",
    "https://secure.ubs.com/global/en/legal/country.html",
])
def test_ubs_frames_are_captured(url):
    assert explore.is_ubs_host(url)


@pytest.mark.parametrize("url", [
    "https://example.test/tracker.html",
    "about:blank",
    "",
    # A lookalike host must not match: the anchor is the dot, not a substring.
    "https://ubs.com.example.test/phish",
    "https://notubs.com/x",
])
def test_other_frames_are_not_captured(url):
    assert not explore.is_ubs_host(url)


# --------------------------------------------------------------------
# Env-file resolution
# --------------------------------------------------------------------

def test_env_file_prefers_an_explicit_path(monkeypatch, tmp_path):
    explicit, candidate = tmp_path / "custom.env", tmp_path / "ubs-web.env"
    explicit.write_text("UBS_EXPLORE_TEST=explicit\n")
    candidate.write_text("UBS_EXPLORE_TEST=candidate\n")
    monkeypatch.setattr(explore, "DEFAULT_ENV_FILE_CANDIDATES", (candidate,))
    monkeypatch.setenv("UBS_EXPLORE_TEST", "exported")
    assert explore.source_env_file(explicit) == explicit
    assert os.environ["UBS_EXPLORE_TEST"] == "explicit"


def test_env_file_returns_none_when_nothing_exists(monkeypatch, tmp_path):
    monkeypatch.setattr(explore, "DEFAULT_ENV_FILE_CANDIDATES",
                        (tmp_path / "a.env", tmp_path / "b.env"))
    assert explore.source_env_file(None) is None


def test_env_file_falls_back_to_the_bank_level_file(monkeypatch, tmp_path):
    primary, fallback = tmp_path / "ubs-web.env", tmp_path / "ubs.env"
    fallback.write_text("UBS_EXPLORE_TEST=fallback\n")
    monkeypatch.setattr(explore, "DEFAULT_ENV_FILE_CANDIDATES",
                        (primary, fallback))
    monkeypatch.setenv("UBS_EXPLORE_TEST", "exported")
    assert explore.source_env_file(None) == fallback
    assert os.environ["UBS_EXPLORE_TEST"] == "fallback"


# --------------------------------------------------------------------
# CLI defaults
# --------------------------------------------------------------------

def test_artifacts_default_to_the_debug_mount_not_bronze():
    args = explore.parse_args([])
    assert args.debug_dir is None          # resolved to a stamped /debug subdir
    assert kit.DEFAULT_DEBUG_ROOT == Path("/debug")


def test_the_single_opened_url_is_the_login_entry_point():
    import landmarks
    assert explore.parse_args([]).url == landmarks.LOGIN_ENTRY_URL


def test_state_and_user_agent_are_shared_with_download():
    import download
    assert explore.DEFAULT_STATE_PATH == download.DEFAULT_STATE_PATH
    assert explore.USER_AGENT == download.USER_AGENT


def test_recording_ends_with_its_browser_by_default():
    assert explore.parse_args([]).max_duration is None       # ends with its browser


def test_prefill_and_state_saving_are_on_by_default():
    args = explore.parse_args([])
    assert args.no_prefill is False
    assert args.no_save_state is False


def test_trace_is_opt_in():
    assert explore.parse_args([]).trace is False


# --------------------------------------------------------------------
# The init script
# --------------------------------------------------------------------

def test_click_recorder_never_reads_a_field_value():
    # The contract-number field is the login's identifying input; its value
    # must never be echoed through the console channel. The recorder logs
    # a click's innerText, which is empty on an input, and no value at all.
    assert "loginalias" in explore.CLICK_RECORDER_JS
    assert ".value" not in explore.CLICK_RECORDER_JS


def test_click_recorder_tags_events_with_the_shared_prefix():
    assert explore.EVENT_PREFIX.strip() in explore.CLICK_RECORDER_JS


def test_click_recorder_records_the_qr_challenge_but_not_its_image():
    js = explore.CLICK_RECORDER_JS
    assert "qr-challenge-detected" in js
    # Recording the QR's src would persist the challenge itself.
    assert ".src" not in js


# --------------------------------------------------------------------
# The state save must not clobber a working session
# --------------------------------------------------------------------

class _Ctx:
    def __init__(self, urls):
        self.pages = [type("P", (), {"url": u})() for u in urls]


def test_authenticated_when_a_page_is_on_the_workbench():
    ctx = _Ctx(["https://ebanking-ch3.ubs.com/app/OQJ/1/ebanking/spa.html"])
    assert explore._looks_authenticated(ctx)


def test_not_authenticated_at_the_login_dialog():
    # The login URL differs from the post-auth one only by its query, which
    # is exactly the trap: a state saved here holds no session.
    ctx = _Ctx(["https://ebanking-ch3.ubs.com/workbench/"
                "WorkbenchOpenAction.do?login"])
    assert not explore._looks_authenticated(ctx)


def test_not_authenticated_with_no_pages_left():
    # The browser-closed path: nothing to read, so nothing is claimed.
    assert not explore._looks_authenticated(_Ctx([]))


def test_not_authenticated_when_the_context_is_dead():
    class _Dead:
        @property
        def pages(self):
            raise RuntimeError("target closed")
    assert not explore._looks_authenticated(_Dead())


# --------------------------------------------------------------------
# DOM captures are redacted too
# --------------------------------------------------------------------

def test_dom_capture_redacts_the_contract_number(tmp_path):
    # The contract number rides in the post-auth URL as well as in the
    # login form, so a DOM capture would otherwise carry the one value
    # every other artifact masks.
    contract = "987-654-321"
    redact = debugcap.secret_redactor(contract)

    class _Frame:
        url = "https://ebanking-ch3.ubs.com/app/x/ebanking/spa.html"

        def content(self):
            return f'<html><body><a href="?loginalias={contract}">x</a></body></html>'

    class _Page:
        url = f"https://ebanking-ch3.ubs.com/app/x/spa.html#/home?loginalias={contract}"
        frames = [_Frame()]

        def screenshot(self, **_kw):
            pass

    class _Ctx:
        pages = [_Page()]

    with contextlib.ExitStack() as stack:
        recording = kit.Session(stack, tmp_path, redact=redact, log=explore.log,
                                dom_interval=1, observe=explore.UBS_HOST_RE,
                                label="UBS")
        recording.context = _Ctx()
        recording.snapshot_dom()
    assert recording.screens == 1
    body = (tmp_path / "dom" / "001" / "frame0.html").read_text()
    urls = (tmp_path / "dom" / "001" / "url.txt").read_text()
    assert contract not in body and "<redacted>" in body
    assert contract not in urls and "<redacted>" in urls
