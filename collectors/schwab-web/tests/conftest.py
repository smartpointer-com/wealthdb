"""Every test gets a cache root of its own, so no parse or extraction a
load caches reaches another test. `WEALTHDB_CACHE_DIR` names a root
ahead of `XDG_CACHE_HOME`, so it is cleared.

No test installs collectorkit's error guard: a main() run in-process
calls it, and the guard would stay for the rest of the session, cleaning
every later test's log lines and hiding a leak a test asserts against."""
from __future__ import annotations

import pytest
from collectorkit import cli


@pytest.fixture(autouse=True)
def _own_cache_root(tmp_path, monkeypatch):
    monkeypatch.delenv("WEALTHDB_CACHE_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


@pytest.fixture(autouse=True)
def _no_error_guard(monkeypatch):
    monkeypatch.setattr(cli, "_GUARDED", True)
