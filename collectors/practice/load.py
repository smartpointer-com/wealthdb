#!/usr/bin/env python3
"""
practice silver loader: the practice bank's statements.

Parses each bronze run dir (download.py has the layout) into the silver
schema (migrations/): the accounts, the funds, each day's balances and
positions, and the transactions. Each cell is kept as the bank wrote it;
a day becomes its 00:00 UTC.

The frame is the shared one (`collectorkit.loader`): an already-loaded
run is skipped, and `--force` builds a fresh silver beside the old one.
Every row is upserted on its key. Two runs that show the same day state
the same figures for it, so the runs may load in any order.

A run that lacks one of its four statements, or holds a row that cannot
be read, stops the load: nothing of that run is written.

Usage:
    load.py --silver-db <db> --bronze-dir <dir> [--force]
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from collectorkit import loader, parse, rebuild, series, silver

import download

MIGRATIONS = Path(__file__).resolve().parent / "migrations"

DEFAULT_SILVER_DB = Path("/data/practice.db")

RUN_COUNTS = ("accounts", "transactions", "balances", "positions")


# The projections below raise ValueError for a row that cannot be read.

def _day(row: dict, column: str) -> int:
    at = parse.iso_date_to_epoch(row.get(column))
    if at is None:
        raise ValueError(f"{column} {row.get(column)!r} is no date")
    return at


def _figure(row: dict, column: str, *, optional: bool = False) -> str | None:
    """The cell as a decimal string, as written. An empty optional cell
    is None."""
    raw = (row.get(column) or "").strip()
    if not raw and optional:
        return None
    value = series.decimal(raw)
    if value is None:
        raise ValueError(f"{column} {raw!r} is no number")
    return value


def _text(row: dict, column: str) -> str:
    value = (row.get(column) or "").strip()
    if not value:
        raise ValueError(f"{column} is empty")
    return value


def _account(row: dict) -> dict:
    return {"account_id": _text(row, "account_id"), "name": _text(row, "name"),
            "type": _text(row, "type"), "currency": _text(row, "currency")}


def _transaction(row: dict) -> dict:
    return {
        "transaction_id": _text(row, "transaction_id"),
        "account_id": _text(row, "account_id"),
        "booked_at": _day(row, "date"),
        "sequence": int(_text(row, "sequence")),
        "type": _text(row, "type"),
        "description": _text(row, "description"),
        "payee": row.get("payee") or None,
        "category": row.get("category") or None,
        "amount": _figure(row, "amount"),
        "security_id": row.get("security") or None,
        "quantity": _figure(row, "quantity", optional=True),
        "price": _figure(row, "price", optional=True),
    }


def _balance(row: dict) -> dict:
    return {"snapshot_at": _day(row, "date"),
            "account_id": _text(row, "account_id"),
            "balance": _figure(row, "balance")}


def _position(row: dict) -> dict:
    return {
        "snapshot_at": _day(row, "date"),
        "account_id": _text(row, "account_id"),
        "security_id": _text(row, "security"),
        "quantity": _figure(row, "quantity"),
        "price": _figure(row, "price"),
        "market_value": _figure(row, "value"),
        "cost_basis": _figure(row, "cost_basis"),
    }


def _security(row: dict) -> dict:
    return {"security_id": _text(row, "security"), "name": _text(row, "name"),
            "type": _text(row, "type")}


def _stop(run_dir: Path, reason: str):
    raise rebuild.LoadStop(
        f"{run_dir}: {reason}. The load stopped and left the silver as it "
        "was. Move that run dir out of the bronze dir, then load again.")


def _statement(run_dir: Path, name: str) -> list[dict]:
    """The rows of the run's statement `name`. A run without it stops the
    load."""
    path = run_dir / name
    if not path.is_file():
        _stop(run_dir, f"the run has no {name}")
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _project(run_dir: Path, name: str, rows: list[dict], project,
             cells: tuple[str, ...] | None = None) -> list[dict]:
    """Each row as its silver columns, with the row as its payload, or
    only its `cells`. A row that cannot be read stops the load."""
    out = []
    for number, row in enumerate(rows, start=2):
        kept = row if cells is None else {c: row.get(c) for c in cells}
        try:
            out.append({**project(row), "payload": silver.canonical_json(kept)})
        except ValueError as e:
            _stop(run_dir, f"{name} line {number}: {e}")
    return out


def _upsert(conn, table: str, rows: list[dict]) -> int:
    return silver.upsert_rows(conn, table, tuple(rows[0]), rows) if rows else 0


def load_run(conn, run: loader.Run) -> tuple[int, ...]:
    """Upsert one run's statements. Returns its RUN_COUNTS. The funds are
    the ones the positions name."""
    rows = {name: _statement(run.dir, name) for name in (
        download.ACCOUNTS_FILE, download.TRANSACTIONS_FILE,
        download.BALANCES_FILE, download.POSITIONS_FILE)}

    def write(table: str, name: str, project) -> int:
        return _upsert(conn, table,
                       _project(run.dir, name, rows[name], project))

    funds = _project(run.dir, download.POSITIONS_FILE,
                     rows[download.POSITIONS_FILE], _security,
                     ("security", "name", "type"))
    _upsert(conn, "securities",
            list({fund["security_id"]: fund for fund in funds}.values()))
    return (
        write("accounts", download.ACCOUNTS_FILE, _account),
        write("transactions", download.TRANSACTIONS_FILE, _transaction),
        write("balances", download.BALANCES_FILE, _balance),
        write("positions", download.POSITIONS_FILE, _position),
    )


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--bronze-dir", type=Path, required=True,
                   help="Bronze tree root (holds the <UTC-ts>/ run dirs).")
    p.add_argument("--silver-db", type=Path, default=DEFAULT_SILVER_DB,
                   help=f"Silver SQLite path. Default: {DEFAULT_SILVER_DB}.")
    return p


SPEC = loader.LoaderSpec(
    name="practice", schema=MIGRATIONS, load_run=load_run, parser=_parser,
    counts=RUN_COUNTS)


def main(argv: list[str] | None = None) -> int:
    return loader.main(SPEC, argv)


if __name__ == "__main__":
    sys.exit(main())
