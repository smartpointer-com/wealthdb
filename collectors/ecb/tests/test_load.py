"""
Bronze->silver tests for the ecb collector's load.py.

Seeds bronze runs (run.json manifest + the portal's CSV answer, in its
real layout) and runs the real loader, asserting the silver `fx_rates`
rows. The parser is tested on the quirks of the answer. No real data:
invented values only.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import load as loader
from conftest import exr_csv, key

RUN_SLUG = "20260105T030405Z"
LATER_SLUG = "20260106T030405Z"


def _epoch(d: str) -> int:
    return int(datetime.strptime(d, "%Y-%m-%d")
               .replace(tzinfo=timezone.utc).timestamp())


def _seed_run(root: Path, slug: str, rows, *, currencies=None,
              status="complete", file=True) -> Path:
    """One bronze run of rows [(currency, date, value)], whose manifest
    names currencies (each currency of rows by default)."""
    run = root / slug
    run.mkdir(parents=True)
    named = currencies if currencies is not None else sorted({r[0] for r in rows})
    portal = {}
    if file:
        (run / "ecb.csv").write_text(exr_csv(rows), encoding="utf-8")
        portal = {"url": "https://x.invalid/ecb", "file": "ecb.csv"}
    (run / "run.json").write_text(json.dumps({
        "slug": slug, "since": "2026-01-01", "until": "2026-01-06",
        "status": status, "portal": portal,
        "series": {key(c): {"base": c, "quote": "EUR", "rows": 0} for c in named},
    }), encoding="utf-8")
    return run


def _fx(db: Path) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(
            "SELECT snapshot_at, base_currency_iso, quote_currency_iso, mid, "
            "payload FROM fx_rates ORDER BY base_currency_iso, snapshot_at"
        ).fetchall()
    finally:
        conn.close()


def _load(db: Path, bronze: Path, *extra: str) -> int:
    return loader.main(["--silver-db", str(db), "--bronze-dir", str(bronze),
                        *extra])


# --- the parser -----------------------------------------------------------------

def test_parse_keys_rows_by_the_whole_key():
    text = exr_csv([("CHF", "2026-01-05", "0.9312"), ("USD", "2026-01-05", ""),
                    ("CHF", "2026-01-06", "0.9320")])
    assert loader.parse(text) == {
        key("CHF"): [("2026-01-05", "0.9312"), ("2026-01-06", "0.9320")]}
    assert loader.parse("") == {}


def test_parse_skips_a_value_that_is_no_rate(caplog):
    text = exr_csv([("CHF", "2026-01-05", "NaN"), ("CHF", "2026-01-06", "0"),
                    ("CHF", "2026-01-07", "-1.2"), ("CHF", "2026-01-08", "0.93")])
    with caplog.at_level(logging.WARNING, logger="ecb.load"):
        assert loader.parse(text) == {key("CHF"): [("2026-01-08", "0.93")]}
    assert "ecb: skipped 3 value(s) that are no rate" in caplog.text


def test_meaning_reads_the_currencies_from_the_key():
    assert loader.meaning(key("CHF")) == {"base": "CHF", "quote": "EUR"}
    for other in ("EXR.D.CHF.EUR.SP00", "YC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y",
                  "EXR.D.CHFX.EUR.SP00.A", "EXR.D.CH.EUR.SP00.A"):
        assert loader.meaning(other) is None, other


# --- a load ---------------------------------------------------------------------

def test_load_writes_each_rate_against_the_euro(tmp_path):
    bronze = tmp_path / "bronze"
    _seed_run(bronze, RUN_SLUG, [("USD", "2026-01-05", "1.0425"),
                                 ("CHF", "2026-01-05", "0.9312"),
                                 ("CHF", "2026-01-06", "")])
    db = tmp_path / "ecb.db"
    assert _load(db, bronze) == 0
    day = _epoch("2026-01-05")
    assert _fx(db) == [
        (day, "CHF", "EUR", "0.9312",
         '{"series_id":"EXR.D.CHF.EUR.SP00.A","value":"0.9312"}'),
        (day, "USD", "EUR", "1.0425",
         '{"series_id":"EXR.D.USD.EUR.SP00.A","value":"1.0425"}'),
    ]


def test_load_is_idempotent_and_force_rebuilds(tmp_path):
    bronze = tmp_path / "bronze"
    _seed_run(bronze, RUN_SLUG, [("USD", "2026-01-05", "1.0425")])
    db = tmp_path / "ecb.db"
    _load(db, bronze)
    before = _fx(db)
    assert _load(db, bronze) == 0
    assert _fx(db) == before
    assert _load(db, bronze, "--force") == 0
    assert _fx(db) == before


def test_a_later_run_upserts_a_revised_day(tmp_path):
    bronze = tmp_path / "bronze"
    _seed_run(bronze, RUN_SLUG, [("USD", "2026-01-05", "1.0425")])
    db = tmp_path / "ecb.db"
    assert _load(db, bronze) == 0
    _seed_run(bronze, LATER_SLUG, [("USD", "2026-01-05", "1.0430"),
                                   ("USD", "2026-01-06", "1.0450")])
    assert _load(db, bronze) == 0
    assert [(r[0], r[3]) for r in _fx(db)] == [
        (_epoch("2026-01-05"), "1.0430"), (_epoch("2026-01-06"), "1.0450")]


def test_each_row_names_the_run_that_last_wrote_it(tmp_path):
    # The engine reloads the days of runs past its watermark (loaded_at).
    bronze = tmp_path / "bronze"
    _seed_run(bronze, RUN_SLUG, [("USD", "2026-01-05", "1.0425"),
                                 ("USD", "2026-01-06", "1.0430")])
    db = tmp_path / "ecb.db"
    _load(db, bronze)
    _seed_run(bronze, LATER_SLUG, [("USD", "2026-01-06", "1.0430")])
    _load(db, bronze)
    conn = sqlite3.connect(db)
    try:
        got = conn.execute("SELECT snapshot_at, loaded_at FROM fx_rates "
                           "ORDER BY snapshot_at").fetchall()
    finally:
        conn.close()
    first, later = (int(datetime.strptime(s, "%Y%m%dT%H%M%SZ")
                        .replace(tzinfo=timezone.utc).timestamp())
                    for s in (RUN_SLUG, LATER_SLUG))
    assert got == [(_epoch("2026-01-05"), first), (_epoch("2026-01-06"), later)]


def test_a_series_the_manifest_does_not_name_is_not_loaded(tmp_path):
    bronze = tmp_path / "bronze"
    _seed_run(bronze, RUN_SLUG, [("USD", "2026-01-05", "1.0425"),
                                 ("CHF", "2026-01-05", "0.9312")],
              currencies=["USD"])
    db = tmp_path / "ecb.db"
    assert _load(db, bronze) == 0
    assert [r[1] for r in _fx(db)] == ["USD"]


def test_a_run_whose_portal_failed_loads_nothing(tmp_path):
    bronze = tmp_path / "bronze"
    _seed_run(bronze, RUN_SLUG, [], file=False)
    db = tmp_path / "ecb.db"
    assert _load(db, bronze) == 0
    assert _fx(db) == []


def test_a_missing_answer_file_is_skipped_with_a_warning(tmp_path, caplog):
    bronze = tmp_path / "bronze"
    run = _seed_run(bronze, RUN_SLUG, [("USD", "2026-01-05", "1.0425")])
    (run / "ecb.csv").unlink()
    db = tmp_path / "ecb.db"
    with caplog.at_level(logging.WARNING, logger="ecb.load"):
        assert _load(db, bronze) == 0
    assert "answer file ecb.csv missing" in caplog.text
    assert _fx(db) == []


def test_an_incomplete_run_is_not_loaded(tmp_path):
    bronze = tmp_path / "bronze"
    _seed_run(bronze, RUN_SLUG, [("USD", "2026-01-05", "1.0425")],
              status="in-progress")
    db = tmp_path / "ecb.db"
    assert _load(db, bronze) == 0
    assert _fx(db) == []
