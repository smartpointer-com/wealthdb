"""Shared fixtures for the collectorkit suite."""
from __future__ import annotations

import pytest

from collectorkit import cli


@pytest.fixture(autouse=True)
def _no_error_guard(monkeypatch):
    """Keep cli.guard_errors out of the test process.

    A main() run in-process calls cli.configure_logging, and the guard it
    installs stays for the rest of the session: it would clean every later
    test's log lines and hide a leak that test asserts against.
    test_guard_errors.py runs the guard in processes of its own."""
    monkeypatch.setattr(cli, "_GUARDED", True)
