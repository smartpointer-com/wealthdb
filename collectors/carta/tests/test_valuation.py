"""
Unit tests for the loader's side-loaded valuation override (captable).

In-memory SQLite + a tmp_path bronze edir. Exercises the valuation-CSV
parsing, the carry-forward FMV lookup, and the core contract: a position's
share count AND per-share price both move correctly over time
(quantity-held-as-of x FMV-as-of), with exit on cancellation. Synthetic
data only — no real holdings, ids, or valuations.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import captable


def _ts(iso: str) -> int:
    return int(dt.datetime.fromisoformat(iso)
               .replace(tzinfo=dt.timezone.utc).timestamp())


# ---- CSV parsing + carry-forward -------------------------------------------

def test_read_valuation_csv_parses_sorts_and_skips_comments(tmp_path):
    p = tmp_path / "ACME.csv"
    p.write_text("# header comment\n"
                 "# date,fmv_per_share_usd\n"
                 "\n"
                 "2019-06-30,0.50\n"
                 "2018-01-01,0.10\n"   # deliberately out of order
                 "2021-12-31,3.00\n")
    assert captable._read_valuation_csv(p) == [
        (_ts("2018-01-01"), 0.10),
        (_ts("2019-06-30"), 0.50),
        (_ts("2021-12-31"), 3.00),
    ]


def test_a_valuation_line_that_cannot_be_read_is_told(tmp_path, caplog):
    p = tmp_path / "7-valuations.csv"
    p.write_text("date,fmv\n"
                 "2019-06-30,0.50\n"
                 "2020-06-30\n"
                 "2021-06-30,n/a\n")
    with caplog.at_level("WARNING", logger="carta.load"):
        assert captable._read_valuation_csv(p) == [(_ts("2019-06-30"), 0.50)]
    assert [r.getMessage() for r in caplog.records] == [
        f"7-valuations.csv: line {n} has no date and value that read; skipped"
        for n in (1, 3, 4)]


def test_read_valuation_csv_absent(tmp_path):
    assert captable._read_valuation_csv(tmp_path / "missing.csv") == []


def test_fmv_as_of_carries_forward():
    tl = [(_ts("2018-01-01"), 0.10), (_ts("2021-12-31"), 3.00)]
    assert captable._fmv_as_of(tl, _ts("2017-06-01")) is None    # before first row
    assert captable._fmv_as_of(tl, _ts("2018-01-01")) == 0.10    # exactly on it
    assert captable._fmv_as_of(tl, _ts("2020-06-30")) == 0.10    # carried forward
    assert captable._fmv_as_of(tl, _ts("2022-06-30")) == 3.00    # latest


def test_held_market_value_convertible_at_principal():
    # A SAFE / convertible note carries at its principal (cost), independent of
    # any share FMV — it has no shares until it converts.
    note = {"cost": 100000.0}
    assert captable._held_market_value("convertible", None, None, note) == 100000.0
    assert captable._held_market_value("convertible", 0.0, 2.5, note) == 100000.0  # price ignored
    assert captable._held_market_value("convertible", None, None, {}) == 0.0       # missing cost → 0
    # A share is quantity x FMV; every other line (options, warrants, …) is 0.
    assert captable._held_market_value("share", 100.0, 2.5, {"cost": 9}) == 250.0
    assert captable._held_market_value("share", 100.0, None, {}) == 0.0            # no FMV as-of
    assert captable._held_market_value("option", 100.0, 2.5, {}) == 0.0


# ---- load_securities_valued: count + price move over time ------------------

def _synthetic_edir(tmp_path: Path) -> Path:
    """Two share certs issued on different dates + one option grant."""
    edir = tmp_path / "entities" / "corp_42"
    edir.mkdir(parents=True)
    (edir / "shares.json").write_text(json.dumps({"rows": [
        {"id": 1, "label": "CS-1", "issue_date": "01/01/2021",
         "quantity": 1000, "currency": "$", "is_canceled": True},
        {"id": 2, "label": "CS-2", "issue_date": "01/01/2023",
         "quantity": 500, "currency": "$", "is_canceled": True},
    ]}))
    (edir / "options.json").write_text(json.dumps({"rows": [
        {"id": 3, "label": "ES-1", "issue_date": "01/01/2021",
         "quantity": 200, "exercise_price": 0.5, "is_canceled": True},
    ]}))
    return edir


def _holdings_as_of(conn, asof_ts):
    """Mirror the gold read: each position's latest delta <= D, drop exited.
    Returns (shares_held, total_market_value)."""
    rows = conn.execute(
        "WITH l AS (SELECT security_type, security_external_id, "
        "                  MAX(snapshot_at) s FROM securities "
        "            WHERE snapshot_at<=? GROUP BY 1,2) "
        "SELECT s.security_type, COALESCE(s.quantity,0), "
        "       COALESCE(s.market_value,0) "
        "  FROM securities s JOIN l ON s.security_type=l.security_type "
        "   AND s.security_external_id=l.security_external_id "
        "   AND s.snapshot_at=l.s "
        " WHERE s.position_status='held'", (asof_ts,)).fetchall()
    shares = sum(q for t, q, _ in rows if t == "share")
    value = sum(v for _, _, v in rows)
    return shares, value


def test_valued_count_and_price_over_time(migrated, tmp_path):
    edir = _synthetic_edir(tmp_path)
    fmv = [(_ts("2021-01-01"), 1.0), (_ts("2022-01-01"), 2.0),
           (_ts("2024-01-01"), 5.0)]
    cancel = _ts("2025-01-01")
    n = captable.load_securities_valued(migrated, 42, edir,
                                    fmv_timeline=fmv, cancel_ts=cancel,
                                    exercises={})
    # The count covers every delta row written, the exit rows included.
    assert n == migrated.execute(
        "SELECT COUNT(*) FROM securities").fetchone()[0]

    # only cert-1 held (cert-2 issued 2023), FMV 1.0
    assert _holdings_as_of(migrated, _ts("2021-06-01")) == (1000, 1000.0)
    # FMV stepped to 2.0
    assert _holdings_as_of(migrated, _ts("2022-06-01")) == (1000, 2000.0)
    # cert-2 now held too; both carry FMV 2.0
    assert _holdings_as_of(migrated, _ts("2023-06-01")) == (1500, 3000.0)
    # FMV stepped to 5.0
    assert _holdings_as_of(migrated, _ts("2024-06-01")) == (1500, 7500.0)
    # after cancellation everything is exited
    assert _holdings_as_of(migrated, _ts("2025-06-01")) == (0, 0.0)


def test_options_carry_zero_value(migrated, tmp_path):
    edir = _synthetic_edir(tmp_path)
    captable.load_securities_valued(migrated, 42, edir,
                                fmv_timeline=[(_ts("2021-01-01"), 1.0)],
                                cancel_ts=None, exercises={})
    vals = migrated.execute("SELECT DISTINCT market_value FROM securities "
                            "WHERE security_type='option'").fetchall()
    assert vals == [(0.0,)]
