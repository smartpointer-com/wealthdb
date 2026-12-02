"""Shared test setup for erstebank_at: the collector's modules import from
the directory above, and no test installs collectorkit's error guard. A
main() run in-process calls it, and the guard would stay for the rest of
the session, cleaning every later test's log lines and hiding a leak a
test asserts against."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from collectorkit import cli

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def _no_error_guard(monkeypatch):
    monkeypatch.setattr(cli, "_GUARDED", True)
