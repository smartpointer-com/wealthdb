"""Tests for relevate's `login --check`: it loads the stored state,
replays its cookies into a fresh session, and reports the probe's
verdict: 0 alive, 6 dead or missing, 3 when the probe cannot tell. The
probe is stubbed; no request leaves the test.

Synthetic cookie values only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import login  # noqa: E402
from collectorkit import cli, session as ck_session  # noqa: E402


def _state(tmp_path: Path) -> Path:
    path = tmp_path / "relevate-state.json"
    ck_session.save_state(path, {
        "minted_at": "2099-01-01T00:00:00+00:00",
        "cookies": [{"name": "AL_SESS-S", "value": "synthetic",
                     "domain": "portal.pens-expert.ch", "path": "/"}]})
    return path


def test_check_without_a_state_file_is_missing(tmp_path, capsys):
    # No session is a login needed, the same verdict as a dead one.
    assert login.do_check(tmp_path / "absent.json") == login.cli.EXIT_NEEDS_PERSON
    assert capsys.readouterr().out.strip() == "MISSING"


def test_check_reports_the_probe_verdict(tmp_path, monkeypatch, capsys):
    seen = []

    def probe(session):
        seen.append(session.cookies.get("AL_SESS-S"))
        return True

    monkeypatch.setattr(login, "step_probe", probe)
    assert login.do_check(_state(tmp_path)) == 0
    assert capsys.readouterr().out.strip() == "ALIVE"
    assert seen == ["synthetic"]

    monkeypatch.setattr(login, "step_probe", lambda session: False)
    assert login.do_check(_state(tmp_path)) == login.cli.EXIT_NEEDS_PERSON == 6
    assert capsys.readouterr().out.strip() == "DEAD"


class _Session(requests.Session):
    """A session whose GET answers with `status`, or raises `error`."""

    def __init__(self, status: int = 200, error: Exception | None = None):
        super().__init__()
        self.status = status
        self.error = error

    def get(self, url, **kw):
        if self.error is not None:
            raise self.error
        resp = requests.Response()
        resp.status_code = self.status
        return resp


def test_the_probe_reads_the_landmark_answer():
    assert login.step_probe(_Session(200)) is True
    for status in (301, 302, 401, 403):
        assert login.step_probe(_Session(status)) is False
    for status in (404, 429, 500, 502, 503):
        assert login.step_probe(_Session(status)) is None
    for error in (requests.ConnectionError("no route"),
                  requests.Timeout("timed out")):
        assert login.step_probe(_Session(error=error)) is None


def _check_with(tmp_path, monkeypatch, session: _Session) -> int:
    monkeypatch.setattr(login, "new_session", lambda: session)
    return login.main(["--check", "--state-path", str(_state(tmp_path))])


def test_a_live_session_checks_alive(tmp_path, monkeypatch, capsys):
    assert _check_with(tmp_path, monkeypatch, _Session(200)) == cli.EXIT_OK
    assert capsys.readouterr().out.strip() == "ALIVE"


@pytest.mark.parametrize("status", [302, 401, 403])
def test_a_refused_session_checks_dead(tmp_path, monkeypatch, capsys, status):
    assert _check_with(tmp_path, monkeypatch, _Session(status)) == \
        cli.EXIT_NEEDS_PERSON
    assert capsys.readouterr().out.strip() == "DEAD"


@pytest.mark.parametrize("session", [
    _Session(error=requests.ConnectionError("no route")),
    _Session(error=requests.Timeout("timed out")),
    _Session(503),
    _Session(404),
])
def test_a_probe_that_cannot_tell_gives_no_verdict(tmp_path, monkeypatch,
                                                   capsys, session):
    assert _check_with(tmp_path, monkeypatch, session) == cli.EXIT_NO_VERDICT
    assert capsys.readouterr().out.strip() == ""
