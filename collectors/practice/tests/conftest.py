"""Shared test setup for practice.

Puts the collector dir on `sys.path` so the tests can `import bank`,
`login`, `download`, `load` and `prune`, and provides a signed-in session
and a download helper. No setting of the calling shell reaches a test.
Nothing here touches a network: the collector has none to touch.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402
import login  # noqa: E402

# The instant the tests sign in and download at, and the day the bank
# takes as today.
NOW = datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc)
TODAY = "2026-03-10"
# The run dir a download at NOW writes, and one three days later.
RUN = "20260310T090000Z"
LATER = "20260313T090000Z"


@pytest.fixture(autouse=True)
def _no_shell_settings(monkeypatch):
    """The first download's currency and the words of a printed command
    are the defaults, whatever the calling shell exports."""
    monkeypatch.delenv(download.CURRENCY_ENV, raising=False)
    monkeypatch.delenv("WEALTHDB_COLLECT", raising=False)


@pytest.fixture
def state(tmp_path) -> Path:
    """A state file that holds a session signed in at NOW."""
    path = tmp_path / "secrets" / "practice-state.json"
    assert login.mint_session(path, "any", now=NOW, code="123456",
                              input_fn=lambda _: "123456",
                              output_fn=lambda _: None) == 0
    return path


@pytest.fixture
def fetch(tmp_path, state):
    """fetch(slug, *args): one download into tmp_path/bronze at NOW, with
    TODAY as the bank's day unless args name another. Returns the exit
    status."""
    bronze = tmp_path / "bronze"
    bronze.mkdir()

    def run(slug: str, *args: str) -> int:
        argv = ["--bronze-dir", str(bronze), "--state-path", str(state)]
        if "--today" not in args:
            argv += ["--today", TODAY]
        return download.run(download.parse_args([*argv, *args]), now=NOW,
                            slug=slug)

    run.bronze = bronze
    return run
