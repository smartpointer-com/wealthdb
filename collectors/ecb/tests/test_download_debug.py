"""Tests for `download.py --debug`, the bronze-resident HTTP trace.

The transport is stubbed. The trace records the run's request, a failed
one included, and nothing is captured without --debug.
"""
from __future__ import annotations

import json
import urllib.request

import download
from conftest import FakePortal


def _trace(tmp_path) -> list[dict]:
    hits = list(tmp_path.glob("*/screenshots/http-trace.jsonl"))
    return [json.loads(x) for x in hits[0].read_text().splitlines()] if hits else []


def test_without_debug_nothing_is_captured(monkeypatch, tmp_path):
    monkeypatch.setattr(urllib.request, "urlopen", FakePortal())
    assert download.main(["--bronze-dir", str(tmp_path)]) == 0
    assert _trace(tmp_path) == []


def test_debug_traces_the_request(monkeypatch, tmp_path):
    monkeypatch.setattr(urllib.request, "urlopen", FakePortal())
    assert download.main(["--bronze-dir", str(tmp_path), "--debug"]) == 0
    (line,) = _trace(tmp_path)
    assert line["status"] == 200
    assert "data-api.ecb.europa.eu/service/data/EXR/" in line["url"]
    assert "body" not in line


def test_debug_traces_a_failed_request(monkeypatch, tmp_path):
    monkeypatch.setattr(urllib.request, "urlopen", FakePortal(code=500))
    assert download.main(["--bronze-dir", str(tmp_path), "--debug"]) == 5
    assert [line.get("status") for line in _trace(tmp_path)] == [500]
