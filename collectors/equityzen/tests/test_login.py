"""Unit tests for login.py (no browser).

A typed code goes through the shared `cli.read_code`: separators are
stripped and a malformed entry is re-prompted a bounded number of times,
so a typo does not end a login whose credentials were already accepted.
A `--totp` value is checked once.

`login --check` exits 0 when the dashboard shows, 1 when EquityZen sends
it to the sign-in, and 3 when the probe cannot tell. The browser is a
stand-in; no request leaves the test. Synthetic codes and URLs only.
"""
from __future__ import annotations

import contextlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import login  # noqa: E402
from collectorkit import cli  # noqa: E402


def _typed(*lines: str):
    """An input_fn answering each prompt with the next line, then EOF."""
    answers = iter(lines)

    def input_fn(prompt: str) -> str:
        try:
            return next(answers)
        except StopIteration:
            raise EOFError from None
    return input_fn


def test_a_typed_code_is_returned_without_its_separators():
    assert login._read_totp(None, input_fn=_typed("123 456")) == "123456"
    assert login._read_totp(None, input_fn=_typed("123-456")) == "123456"


def test_a_malformed_typed_code_is_asked_for_again(capsys):
    assert login._read_totp(None, input_fn=_typed("12345", "12a456",
                                                  "654321")) == "654321"
    out = capsys.readouterr().out
    assert "6 digits (got 5)" in out
    assert "all digits" in out


def test_three_malformed_codes_stop_the_login():
    with pytest.raises(SystemExit, match="no valid code after 3 attempts"):
        login._read_totp(None, input_fn=_typed("1", "12", "123"))


def test_no_input_stops_the_login():
    with pytest.raises(SystemExit, match="no input on stdin"):
        login._read_totp(None, input_fn=_typed())


def test_a_supplied_code_is_checked_once():
    assert login._read_totp(" 123456 ") == "123456"
    with pytest.raises(SystemExit, match="exactly 6 digits"):
        login._read_totp("123 456")


# --- login --check -----------------------------------------------------------

class _Response:
    def __init__(self, status: int):
        self.status = status


class _Page:
    """A page whose goto lands on `url` with HTTP `status`, or raises
    `error`. The settle wait returns at once, as on a page that has
    rendered."""

    def __init__(self, url: str, status: int = 200,
                 error: Exception | None = None):
        self.url = "about:blank"
        self.landing = url
        self.status = status
        self.error = error
        self.visits = []

    def set_default_timeout(self, ms) -> None:
        pass

    def goto(self, url, **kw):
        self.visits.append(url)
        if self.error is not None:
            raise self.error
        self.url = self.landing
        return _Response(self.status)

    def wait_for_function(self, expression, **kw) -> None:
        pass


def _browser(page: _Page | None = None, error: Exception | None = None):
    """A stand-in for launch.headed_camoufox: a context that opens `page`,
    or a launch that raises `error`."""
    class _Context:
        def new_page(self):
            return page

        def on(self, event, handler) -> None:
            pass

    @contextlib.contextmanager
    def launch_it(profile_dir, **kw):
        if error is not None:
            raise error
        yield _Context()
    return launch_it


@pytest.fixture()
def check(monkeypatch, tmp_path):
    """Run `login --check` against a stand-in browser."""
    monkeypatch.setattr(login.launch, "prepare_profile_dir", lambda d: None)

    def run(launch_it) -> int:
        monkeypatch.setattr(login.launch, "headed_camoufox", launch_it)
        return login.main(["--check", "--profile-dir", str(tmp_path)])
    return run


def test_the_dashboard_checks_alive(check):
    page = _Page("https://equityzen.com/welcome/")
    assert check(_browser(page)) == cli.EXIT_OK
    assert page.visits == [login.DASHBOARD_URL]


def test_the_sign_in_checks_dead(check):
    page = _Page("https://equityzen.com/accounts/login/?next=/welcome/")
    assert check(_browser(page)) == cli.EXIT_FAILED


@pytest.mark.parametrize("status", [403, 500, 503])
def test_an_error_answer_gives_no_verdict(check, status):
    page = _Page("https://equityzen.com/welcome/", status=status)
    assert check(_browser(page)) == cli.EXIT_NO_VERDICT


def test_another_site_gives_no_verdict(check):
    page = _Page("https://status.example.com/")
    assert check(_browser(page)) == cli.EXIT_NO_VERDICT


def test_a_page_that_does_not_load_gives_no_verdict(check):
    page = _Page("", error=RuntimeError("NS_ERROR_UNKNOWN_HOST"))
    assert check(_browser(page)) == cli.EXIT_NO_VERDICT


def test_a_browser_that_does_not_start_gives_no_verdict(check):
    assert check(_browser(error=RuntimeError("browser closed"))) == \
        cli.EXIT_NO_VERDICT
