"""Tests for `download.py --check`, the probe behind `curves login
--check`.

No portal has a session or a key, so the probe asks each one for its
cheapest answer: the ECB for one observation, the SNB for its latest
update, since the SNB asks clients not to poll its data. The transport
is stubbed: these assert what the probe asks and how it maps the answers
to its exit code.
"""
from __future__ import annotations

import http.client
import urllib.error
import urllib.parse
import urllib.request

import pytest
from collectorkit import cli

import download
from conftest import FakePortals


def test_check_needs_no_bronze_dir():
    args = download.parse_args(["--check"])
    assert args.check is True and args.bronze_dir is None


def test_a_bare_download_still_requires_a_bronze_dir():
    with pytest.raises(SystemExit):
        download.main([])


def test_check_asks_the_ecb_for_one_observation_and_the_snb_its_update(
        monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    portals = FakePortals()
    monkeypatch.setattr(urllib.request, "urlopen", portals)
    assert download.check() == 0
    ecb, snb = map(urllib.parse.urlsplit, portals.urls)
    assert ecb.path.endswith(".SV_C_YM.SR_10Y")
    assert urllib.parse.parse_qs(ecb.query)["lastNObservations"] == ["1"]
    assert snb.path == "/api/warehouse/cube/SNB1A.SNB.NSS.KZS.EID/lastUpdate"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("code", [403, 429, 500, 503])
@pytest.mark.parametrize("failing", ["ecb", "snb"])
def test_a_portal_that_answers_an_error_gives_no_verdict(monkeypatch,
                                                         failing, code):
    # No portal has a key to refuse, so even a 403 says nothing dead.
    portals = FakePortals(failing={failing}, code=code)
    monkeypatch.setattr(urllib.request, "urlopen", portals)
    assert download.check() == cli.EXIT_NO_VERDICT == 3
    assert len(portals.urls) == 2   # the other portal is still asked


@pytest.mark.parametrize("error", [
    urllib.error.URLError("no route"),
    TimeoutError("timed out"),
    http.client.IncompleteRead(b"KEY", 10),
])
@pytest.mark.parametrize("failing", ["ecb", "snb"])
def test_a_portal_that_does_not_answer_gives_no_verdict(monkeypatch,
                                                        failing, error):
    portals = FakePortals()
    host = {"ecb": "data-api.ecb.europa.eu", "snb": "data.snb.ch"}[failing]

    def urlopen(req, timeout=None):
        if urllib.parse.urlsplit(req.full_url).netloc == host:
            portals.urls.append(req.full_url)
            raise error
        return portals(req, timeout)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert download.check() == cli.EXIT_NO_VERDICT
    assert len(portals.urls) == 2


@pytest.mark.parametrize("bodies", [
    {"ecb": b""},                              # no observation
    {"ecb": b"TIME_PERIOD,OBS_VALUE\r\n2026-01-05,2.5\r\n"},  # no KEY column
])
def test_an_ecb_answer_without_an_observation_gives_no_verdict(monkeypatch,
                                                                bodies):
    monkeypatch.setattr(urllib.request, "urlopen",
                        FakePortals(bodies=bodies))
    assert download.check() == cli.EXIT_NO_VERDICT


def test_an_snb_update_without_its_date_gives_no_verdict(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen",
                        FakePortals(published=""))
    assert download.check() == cli.EXIT_NO_VERDICT


def test_main_check_without_an_answer_exits_no_verdict(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen",
                        FakePortals(failing={"ecb", "snb"}))
    assert download.main(["--check"]) == cli.EXIT_NO_VERDICT


def test_main_check_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(urllib.request, "urlopen", FakePortals())
    assert download.main(["--check"]) == 0
    assert not list(tmp_path.iterdir())
