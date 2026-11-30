"""Tests for `download.py --check`, the probe behind `ecb login --check`.

The portal has no session or key, so the probe asks it for its cheapest
answer: the newest rate of the US dollar. The transport is stubbed:
these assert what the probe asks and how it maps the answer to its exit
code.
"""
from __future__ import annotations

import http.client
import urllib.error
import urllib.parse
import urllib.request

import pytest
from collectorkit import cli

import download
from conftest import FakePortal


def test_check_needs_no_bronze_dir():
    args = download.parse_args(["--check"])
    assert args.check is True and args.bronze_dir is None


def test_a_bare_download_still_requires_a_bronze_dir():
    with pytest.raises(SystemExit):
        download.main([])


def test_check_asks_for_the_dollars_newest_rate(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    portal = FakePortal()
    monkeypatch.setattr(urllib.request, "urlopen", portal)
    assert download.check() == 0
    (url,) = map(urllib.parse.urlsplit, portal.urls)
    assert url.path == "/service/data/EXR/D.USD.EUR.SP00.A"
    assert urllib.parse.parse_qs(url.query)["lastNObservations"] == ["1"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("fake", [
    FakePortal(code=403),
    FakePortal(code=429),
    FakePortal(code=500),
    FakePortal(body=b""),                                         # no rate
    FakePortal(body=b"TIME_PERIOD,OBS_VALUE\r\n2026-01-05,1.04\r\n"),  # no KEY
])
def test_an_answer_without_a_rate_gives_no_verdict(monkeypatch, fake):
    # The portal has no key to refuse, so even a 403 says nothing dead.
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    assert download.check() == cli.EXIT_NO_VERDICT == 3


@pytest.mark.parametrize("error", [
    urllib.error.URLError("no route"),
    TimeoutError("timed out"),
    http.client.IncompleteRead(b"KEY", 10),
])
def test_no_answer_gives_no_verdict(monkeypatch, error):
    def urlopen(req, timeout=None):
        raise error

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert download.check() == cli.EXIT_NO_VERDICT
    assert download.main(["--check"]) == cli.EXIT_NO_VERDICT


def test_main_check_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(urllib.request, "urlopen", FakePortal())
    assert download.main(["--check"]) == 0
    assert not list(tmp_path.iterdir())
