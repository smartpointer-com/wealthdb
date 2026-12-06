"""The practice bank's download: one run dir of CSV statements.

The session, the instant and the bank's day are handed in (conftest), so
each run is the same on every computer.
"""
from __future__ import annotations

import csv
import json
from datetime import timedelta

import pytest
from collectorkit import cli

import bank
import download
from conftest import NOW

RUN = "20260310T090000Z"
LATER = "20260313T090000Z"


def _rows(run_dir, name):
    with (run_dir / name).open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_no_session_needs_a_person_and_writes_nothing(tmp_path):
    bronze = tmp_path / "bronze"
    bronze.mkdir()
    args = download.parse_args(["--bronze-dir", str(bronze), "--state-path",
                                str(tmp_path / "none.json")])
    assert download.run(args, now=NOW) == cli.EXIT_NEEDS_PERSON
    assert list(bronze.iterdir()) == []


def test_an_ended_session_needs_a_person(fetch, state):
    args = download.parse_args(["--bronze-dir", str(fetch.bronze),
                                "--state-path", str(state)])
    assert download.run(args, now=NOW + timedelta(days=31)) == cli.EXIT_NEEDS_PERSON
    assert list(fetch.bronze.iterdir()) == []


def test_a_run_holds_the_four_statements_and_a_complete_manifest(fetch):
    assert fetch(RUN) == 0
    run_dir = fetch.bronze / RUN
    assert sorted(p.name for p in run_dir.iterdir()) == [
        "accounts.csv", "balances.csv", "positions.csv", "run.json",
        "transactions.csv"]
    manifest = json.loads((run_dir / "run.json").read_text())
    assert manifest["status"] == "complete"
    assert manifest["bank"] == bank.BANK
    assert manifest["as_of"] == "2026-03-09"
    assert manifest["since"] == "2025-12-10"
    assert manifest["currency"] == "USD"
    for name, n in manifest["counts"].items():
        assert len(_rows(run_dir, f"{name}.csv")) == n > 0


def test_the_statements_read_as_a_banks_export(fetch):
    assert fetch(RUN) == 0
    run_dir = fetch.bronze / RUN
    assert _rows(run_dir, "accounts.csv") == [
        {"account_id": bank.CHECKING, "name": "Practice Checking Account",
         "type": "Checking", "currency": "USD"},
        {"account_id": bank.INVESTMENT, "name": "Practice Investment Account",
         "type": "Investment", "currency": "USD"}]
    rent = next(r for r in _rows(run_dir, "transactions.csv")
                if r["category"] == "Rent")
    assert rent == {
        "transaction_id": f"{bank.CHECKING}:{rent['date']}:rent",
        "account_id": bank.CHECKING, "date": rent["date"], "sequence": "0",
        "type": "Payment", "description": "Rent", "payee": "Practice Homes",
        "category": "Rent", "amount": "-1850.00", "security": "",
        "quantity": "", "price": ""}
    buy = next(r for r in _rows(run_dir, "transactions.csv")
               if r["type"] == "Buy")
    assert buy["security"].startswith("PB-") and int(buy["quantity"]) > 0
    assert buy["price"].count(".") == 1 and buy["amount"].startswith("-")
    last = _rows(run_dir, "positions.csv")[-1]
    assert last["date"] == "2026-03-09" and last["name"].startswith("Practice ")
    assert set(last) == {"date", "account_id", "security", "name", "type",
                         "quantity", "price", "value", "cost_basis"}
    assert _rows(run_dir, "balances.csv")[-1]["date"] == "2026-03-09"


def test_the_same_day_writes_the_same_statements(fetch):
    assert fetch(RUN) == 0 and fetch(LATER) == 0
    for name in ("accounts.csv", "transactions.csv", "balances.csv",
                 "positions.csv"):
        assert ((fetch.bronze / RUN / name).read_bytes()
                == (fetch.bronze / LATER / name).read_bytes())


def test_a_later_day_adds_that_days_rows(fetch):
    assert fetch(RUN) == 0
    assert fetch(LATER, "--today", "2026-03-13") == 0
    first, second = fetch.bronze / RUN, fetch.bronze / LATER
    for name, key in (("balances.csv", "date"), ("positions.csv", "date"),
                      ("transactions.csv", "date")):
        new = {r[key] for r in _rows(second, name)} - {
            r[key] for r in _rows(first, name)}
        assert new and all(day > "2026-03-09" for day in new), name
    # A day both runs show reads the same in both.
    old = {r["transaction_id"]: r for r in _rows(first, "transactions.csv")}
    for row in _rows(second, "transactions.csv"):
        if row["transaction_id"] in old:
            assert row == old[row["transaction_id"]]


def test_lookback_bounds_the_window_and_all_reads_the_year(fetch):
    assert fetch(RUN, "--lookback", "4w") == 0
    assert json.loads((fetch.bronze / RUN / "run.json").read_text())[
        "since"] == "2026-02-10"
    assert fetch(LATER, "--lookback", "all") == 0
    manifest = json.loads((fetch.bronze / LATER / "run.json").read_text())
    assert manifest["since"] == "2025-03-10"
    assert manifest["counts"]["balances"] == 2 * bank.HISTORY_DAYS


def test_a_dry_run_checks_the_session_and_writes_nothing(fetch, caplog):
    caplog.set_level("INFO")
    assert fetch(RUN, "--dry-run") == 0
    assert list(fetch.bronze.iterdir()) == []
    assert "nothing written" in caplog.text


def test_the_first_download_decides_the_currency(fetch, monkeypatch, caplog):
    monkeypatch.setenv(download.CURRENCY_ENV, "chf")
    assert fetch(RUN) == 0
    assert json.loads((fetch.bronze / RUN / "run.json").read_text())[
        "currency"] == "CHF"
    assert _rows(fetch.bronze / RUN, "accounts.csv")[0]["currency"] == "CHF"
    # A later download keeps it, whatever it is asked for.
    monkeypatch.setenv(download.CURRENCY_ENV, "EUR")
    assert fetch(LATER, "--currency", "EUR") == 0
    assert json.loads((fetch.bronze / LATER / "run.json").read_text())[
        "currency"] == "CHF"
    assert "CHF" in caplog.text and "EUR" in caplog.text


def test_the_flag_names_the_first_currency_ahead_of_the_environment(
        fetch, monkeypatch):
    monkeypatch.setenv(download.CURRENCY_ENV, "CHF")
    assert fetch(RUN, "--currency", "eur") == 0
    assert json.loads((fetch.bronze / RUN / "run.json").read_text())[
        "currency"] == "EUR"


def test_an_unfinished_run_decides_no_currency(fetch, monkeypatch):
    crashed = fetch.bronze / "20260301T000000Z"
    crashed.mkdir()
    (crashed / "run.json").write_text(
        json.dumps({"status": "in-progress", "currency": "CHF"}))
    assert fetch(RUN) == 0
    assert json.loads((fetch.bronze / RUN / "run.json").read_text())[
        "currency"] == "USD"


def test_a_currency_that_is_no_code_is_passed_over(fetch, monkeypatch, caplog):
    monkeypatch.setenv(download.CURRENCY_ENV, "dollars")
    assert fetch(RUN) == 0
    assert json.loads((fetch.bronze / RUN / "run.json").read_text())[
        "currency"] == "USD"
    assert download.CURRENCY_ENV in caplog.text
    with pytest.raises(SystemExit):
        download.parse_args(["--bronze-dir", "x", "--currency", "dollars"])


def test_a_day_before_the_banks_first_is_a_usage_error(fetch):
    assert fetch(RUN, "--today", "2020-01-01") == cli.EXIT_USAGE
    assert list(fetch.bronze.iterdir()) == []
