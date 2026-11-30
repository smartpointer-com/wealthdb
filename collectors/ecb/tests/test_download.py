"""Tests for a `download.py` run against a fake portal.

The transport is stubbed (conftest.FakePortal): the portal answers with
invented rates in its real layout, or fails when told to, and records
what it was asked. These assert what a run asks, what it writes to
bronze, and that load reads it back. No network, no real data.
"""
from __future__ import annotations

import json
import sqlite3
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

import download
import load
from conftest import FakePortal, exr_csv, key


def _download(bronze: Path, *extra: str) -> int:
    return download.main(["--bronze-dir", str(bronze), *extra])


def _runs(bronze: Path) -> list[Path]:
    return sorted(p for p in bronze.iterdir() if p.is_dir())


def _manifest(run: Path) -> dict:
    return json.loads((run / "run.json").read_text())


def _asked(portal: FakePortal) -> list[urllib.parse.SplitResult]:
    return [urllib.parse.urlsplit(u) for u in portal.urls]


# --- what a run asks ------------------------------------------------------------

def test_a_run_asks_once_for_every_currency_over_the_window(portal, tmp_path):
    assert _download(tmp_path, "--lookback", "2026-01-01") == 0
    (url,) = _asked(portal)
    assert url.netloc == "data-api.ecb.europa.eu"
    assert url.path == "/service/data/EXR/D..EUR.SP00.A"
    query = urllib.parse.parse_qs(url.query)
    assert query["startPeriod"] == ["2026-01-01"]
    assert query["format"] == ["csvdata"] and query["detail"] == ["dataonly"]


def test_currency_names_the_currencies_asked(portal, tmp_path):
    assert _download(tmp_path, "--currency", "chf, usd") == 0
    (url,) = _asked(portal)
    assert url.path == "/service/data/EXR/D.CHF+USD.EUR.SP00.A"
    assert set(_manifest(_runs(tmp_path)[0])["series"]) == {key("CHF"), key("USD")}


@pytest.mark.parametrize("spec", ["CH", "CHF,US1", "francs"])
def test_a_currency_that_is_no_three_letters_is_refused(portal, tmp_path, spec):
    with pytest.raises(SystemExit):
        _download(tmp_path, "--currency", spec)
    assert portal.urls == []


# --- what a run writes ----------------------------------------------------------

def test_a_run_keeps_the_answer_and_names_each_currency(portal, tmp_path):
    assert _download(tmp_path) == 0
    (run,) = _runs(tmp_path)
    m = _manifest(run)
    assert m["status"] == "complete"
    assert m["portal"]["file"] == "ecb.csv"
    assert m["series"][key("CHF")] == {"base": "CHF", "quote": "EUR", "rows": 2}
    assert set(m["series"]) == {key(c) for c in FakePortal.RATES}
    assert (run / "ecb.csv").read_text().startswith("KEY,FREQ,CURRENCY")


def test_load_reads_back_what_a_run_wrote(portal, tmp_path):
    bronze = tmp_path / "bronze"
    assert _download(bronze) == 0
    db = tmp_path / "ecb.db"
    assert load.main(["--silver-db", str(db), "--bronze-dir", str(bronze)]) == 0
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute("SELECT base_currency_iso, quote_currency_iso, mid "
                            "FROM fx_rates WHERE base_currency_iso = 'USD' "
                            "ORDER BY snapshot_at").fetchall()
    finally:
        conn.close()
    assert rows == [("USD", "EUR", "1.0425")] * 2


def test_a_key_of_another_shape_is_left_out(monkeypatch, tmp_path):
    body = (exr_csv([("CHF", "2026-01-05", "0.93")])
            + "EXR.D.CHF.EUR.SP00,D,CHF,EUR,SP00,A,2026-01-05,0.93\r\n")
    monkeypatch.setattr(urllib.request, "urlopen", FakePortal(body=body.encode()))
    assert _download(tmp_path) == 0
    assert set(_manifest(_runs(tmp_path)[0])["series"]) == {key("CHF")}


def test_a_window_with_no_business_day_is_an_empty_run(monkeypatch, tmp_path):
    # The portal answers such a window with 404, or with an empty 200.
    for i, fake in enumerate((FakePortal(code=404), FakePortal(body=b""))):
        monkeypatch.setattr(urllib.request, "urlopen", fake)
        bronze = tmp_path / f"case{i}"
        assert _download(bronze) == 0
        (run,) = _runs(bronze)
        assert _manifest(run)["series"] == {}
        assert _manifest(run)["status"] == "complete"


def test_a_failing_portal_fails_the_run_and_names_no_answer(monkeypatch, tmp_path):
    monkeypatch.setattr(urllib.request, "urlopen", FakePortal(code=500))
    assert _download(tmp_path) == 5
    (run,) = _runs(tmp_path)
    m = _manifest(run)
    assert m["portal"] == {} and m["series"] == {}
    assert not (run / "ecb.csv").exists()


def test_a_dry_run_writes_nothing(portal, tmp_path):
    assert _download(tmp_path, "--dry-run") == 0
    assert list(tmp_path.iterdir()) == []
    assert len(portal.urls) == 1
