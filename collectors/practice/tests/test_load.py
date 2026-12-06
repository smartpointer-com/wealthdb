"""The practice loader: a run's statements become silver rows.

The bronze is what download.py writes for the day conftest pins.
"""
from __future__ import annotations

import shutil
import sqlite3

import pytest
from collectorkit import incremental

import bank
import load

RUN = "20260310T090000Z"
LATER = "20260313T090000Z"
DAY = 86400
# 2026-03-09 at 00:00 UTC, the last day the run of RUN shows.
AS_OF = 1773014400


def _load(silver, bronze, *extra) -> int:
    return load.main(["--silver-db", str(silver), "--bronze-dir", str(bronze),
                      *extra])


def _all(silver, sql, *args):
    conn = sqlite3.connect(silver)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def _count(silver, table) -> int:
    return _all(silver, f"SELECT COUNT(*) FROM {table}")[0][0]


@pytest.fixture
def silver(tmp_path, fetch):
    assert fetch(RUN, "--lookback", "all") == 0
    path = tmp_path / "practice.db"
    assert _load(path, fetch.bronze) == 0
    return path


def test_a_run_loads_every_statement(silver):
    assert _all(silver, "SELECT account_id, name, type, currency FROM accounts "
                        "ORDER BY account_id") == [
        (bank.CHECKING, "Practice Checking Account", "Checking", "USD"),
        (bank.INVESTMENT, "Practice Investment Account", "Investment", "USD")]
    assert _all(silver, "SELECT security_id, name, type FROM securities "
                        "ORDER BY security_id") == sorted(
        (s.symbol, s.name, s.kind) for s in bank.SECURITIES)
    assert _count(silver, "balances") == 2 * bank.HISTORY_DAYS
    assert _count(silver, "positions") == len(bank.SECURITIES) * bank.HISTORY_DAYS
    assert _count(silver, "transactions") > 300
    assert _all(silver, "SELECT MAX(snapshot_at) FROM balances") == [(AS_OF,)]
    assert _all(silver, "SELECT MAX(snapshot_at) FROM positions") == [(AS_OF,)]
    assert _count(silver, "dump_runs") == 1


def test_a_row_keeps_the_banks_cells(silver):
    (row,) = _all(
        silver, "SELECT account_id, booked_at, sequence, type, description, "
                "payee, category, amount, security_id, quantity, price, "
                "json_extract(payload, '$.date') FROM transactions "
                "WHERE category = 'Rent' ORDER BY booked_at DESC LIMIT 1")
    assert row == (bank.CHECKING, AS_OF - 8 * DAY, 0, "Payment", "Rent",
                   "Practice Homes", "Rent", "-1850.00", None, None, None,
                   "2026-03-01")
    (buy,) = _all(
        silver, "SELECT type, payee, category, security_id, quantity, price, "
                "amount FROM transactions WHERE type = 'Buy' "
                "ORDER BY booked_at DESC LIMIT 1")
    assert buy[:3] == ("Buy", None, None) and buy[3].startswith("PB-")
    assert int(buy[4]) > 0 and "." in buy[5] and buy[6].startswith("-")
    (position,) = _all(
        silver, "SELECT quantity, price, market_value, cost_basis, "
                "json_extract(payload, '$.name') FROM positions "
                "WHERE snapshot_at = ? AND security_id = 'PB-WORLD'", AS_OF)
    assert all("." in cell for cell in position[1:4])
    assert position[4] == "Practice World Equity Fund"


def test_a_second_load_reads_no_run_again(silver, fetch):
    before = _count(silver, "transactions")
    assert _load(silver, fetch.bronze) == 0
    assert _count(silver, "transactions") == before
    assert _count(silver, "dump_runs") == 1


def test_a_later_days_run_adds_its_days(silver, fetch):
    before = {t: _count(silver, t)
              for t in ("balances", "positions", "transactions")}
    assert fetch(LATER, "--today", "2026-03-13") == 0
    assert _load(silver, fetch.bronze) == 0
    assert _count(silver, "balances") == before["balances"] + 2 * 3
    assert _count(silver, "positions") == before["positions"] + 4 * 3
    assert _count(silver, "transactions") > before["transactions"]
    assert _all(silver, "SELECT MAX(snapshot_at) FROM balances") == [
        (AS_OF + 3 * DAY,)]
    assert _count(silver, "dump_runs") == 2


def test_runs_loaded_one_by_one_build_the_silver_of_one_force_load(
        tmp_path, fetch):
    assert fetch(RUN) == 0
    assert fetch(LATER, "--today", "2026-03-13", "--lookback", "4w") == 0
    incremental.check(
        load.main,
        lambda silver, bronze: ["--silver-db", str(silver),
                                "--bronze-dir", str(bronze)],
        [fetch.bronze / RUN, fetch.bronze / LATER], tmp_path / "work")


def test_a_run_without_a_statement_stops_the_load(tmp_path, fetch, caplog):
    assert fetch(RUN) == 0
    (fetch.bronze / RUN / "balances.csv").unlink()
    silver = tmp_path / "practice.db"
    assert _load(silver, fetch.bronze) == 1
    assert "has no balances.csv" in caplog.text
    assert _count(silver, "dump_runs") == 0
    assert _count(silver, "transactions") == 0


def test_a_row_that_cannot_be_read_stops_the_load(tmp_path, fetch, caplog):
    assert fetch(RUN) == 0
    path = fetch.bronze / RUN / "balances.csv"
    lines = path.read_text().splitlines()
    lines[2] = lines[2].rsplit(",", 1)[0] + ",a lot"
    path.write_text("\n".join(lines) + "\n")
    silver = tmp_path / "practice.db"
    assert _load(silver, fetch.bronze) == 1
    assert "balances.csv line 3" in caplog.text
    assert _count(silver, "dump_runs") == 0
    assert _count(silver, "accounts") == 0


def test_an_unfinished_run_is_no_load_input(tmp_path, fetch):
    assert fetch(RUN) == 0
    crashed = fetch.bronze / "20260311T000000Z"
    shutil.copytree(fetch.bronze / RUN, crashed)
    manifest = (crashed / "run.json").read_text().replace(
        '"complete"', '"in-progress"')
    (crashed / "run.json").write_text(manifest)
    silver = tmp_path / "practice.db"
    assert _load(silver, fetch.bronze) == 0
    assert _count(silver, "dump_runs") == 1
