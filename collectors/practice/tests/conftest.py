"""Shared test setup for practice.

Puts the collector dir on `sys.path` so the tests can `import bank`,
`login`, `download`, `load` and `prune`, and provides a signed-in session
and a download helper. Nothing here touches a network: the collector has
none to touch.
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
