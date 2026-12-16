#!/usr/bin/env python3
"""trumpaccount silver loader: bronze REST captures → source-shaped SQLite.

Parses each bronze run dir (download.py has the layout) into the silver
schema (migrations/): the 530A accounts, their positions, the account's
value as the run read it and the value series, the orders and their
executions, the dividends, the transfers with their contribution detail,
the instruments, the trade-confirmation and statement listings and PDFs,
and the gift feeds as served. After the runs, the statement pass reads
each statement PDF the current parser has not read into the statement
tables (statement_parser.py, migration 0002). The frame is the shared
one (`collectorkit.loader`): an already-loaded run is skipped, every
write converges on its key, and `--force` builds a fresh silver beside
the old one, so a failed rebuild loses nothing. An event row read again
replaces silver's only from a run as new or newer, so the runs may load
in any order.

A run whose run.json or account list is unreadable stops the load, since
gold reads each run's list as the whole roster. So does any other file
that is there but unreadable: loaded as absent, the run would be marked
loaded without it. So does an account's file that holds another
account's rows. A listing that failed is absent from bronze by design,
and loads as absent. The stop names the run dir and the way on: move
that run dir out of the bronze dir, then load again.

The SIGN CONVENTION in migrations/0001_initial.sql is the one place the
loader changes a figure: a transfer's amounts take the sign of its
direction, seen from the account's side. JSON numbers are read as
decimals, so no figure passes through a float.

Browserless: imports only collectorkit, the stdlib, robinhood.py (the
wire contract, itself stdlib only) and statement_parser.py, so the `load`
runtime never pulls in login.py's Playwright dependency. The statement
pass needs `pdftotext` (poppler-utils), which the image installs.
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from collectorkit import (bronze, derivations, documents, loader, parse,
                          pdftotext, rebuild, series, silver, srcfp)

import robinhood as rh
import statement_parser

log = logging.getLogger("trumpaccount.load")

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

TRADE_CONFIRM_KIND = "trade_confirm"
STATEMENT_KIND = "statement"

# `document_derivations` (migration 0002) records which generation of the
# statement parser read each statement. A moved one reads every statement
# again. The extraction side is the `pdftotext` binary, pinned by the
# version it reports.
STATEMENT_SCOPE = "statements"
STATEMENT_GENERATION = srcfp.parser_fingerprint(
    [statement_parser], extra_tools=(("pdftotext", "-v"),))


# ============================================================
# Scalars
# ============================================================

def dec(value: object) -> str | None:
    """A finite decimal figure as the API serves it, or None. A string
    keeps its own digits; a JSON number, read as a Decimal (read_json), is
    written in plain notation. A spelling the engine's decimal reader
    refuses is None (`series.decimal`)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, Decimal)):
        value = format(Decimal(value), "f")
    return series.decimal(value) if isinstance(value, str) else None


def signed(figure: str | None, flow: str | None) -> str | None:
    """`figure`, a decimal string, with the sign `flow` gives it: positive
    into the account, negative out of it, whatever sign it was served
    with. Without a flow it stays as served."""
    if figure is None or flow is None:
        return figure
    d = abs(Decimal(figure))
    return format(-d if flow == "out" and d else d, "f")


def instant(value: object) -> int | None:
    """Unix seconds of an ISO timestamp, or None."""
    return parse.iso_timestamp_to_epoch(value) if isinstance(value, str) else None


def text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def flag(value: object) -> int | None:
    return int(value) if isinstance(value, bool) else None


def money(raw: object) -> tuple[str | None, str | None]:
    """An `{amount, currency_code}` money object as (amount, currency)."""
    if not isinstance(raw, dict):
        return None, None
    currency = raw.get("currency_code") or raw.get("currency")
    return dec(raw.get("amount")), text(currency.upper()
                                        if isinstance(currency, str) else None)


def url_id(url: object) -> str | None:
    """The last path segment of an API resource URL: the instrument uuid
    of `…/instruments/<uuid>/`."""
    if not isinstance(url, str):
        return None
    segments = [s for s in urlsplit(url).path.split("/") if s]
    return segments[-1] if segments else None


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] \
        if isinstance(value, list) else []


# ============================================================
# Projections
# ============================================================

def account_row(acct: dict) -> dict | None:
    number = text(acct.get("account_number"))
    if number is None:
        return None
    return {
        "account_external_id": number,
        "brokerage_account_type": text(acct.get("brokerage_account_type")),
        "account_type": text(acct.get("type")),
        "state": text(acct.get("state")),
        "management_type": text(acct.get("management_type")),
        "nickname": text(acct.get("nickname")),
        "opened_at": instant(acct.get("created_at")),
        "deactivated": flag(acct.get("deactivated")),
        "portfolio_cash": dec(acct.get("portfolio_cash")),
        "cash": dec(acct.get("cash")),
        "buying_power": dec(acct.get("buying_power")),
        "payload": acct,
    }


def position_row(account: str, pos: dict) -> dict | None:
    instrument = text(pos.get("instrument_id")) or url_id(pos.get("instrument"))
    if instrument is None:
        return None
    return {
        "account_external_id": account,
        "instrument_external_id": instrument,
        "symbol": text(pos.get("symbol")),
        "quantity": dec(pos.get("quantity")),
        "average_buy_price": dec(pos.get("average_buy_price")),
        "clearing_cost_basis": dec(pos.get("clearing_cost_basis")),
        "clearing_average_cost": dec(pos.get("clearing_average_cost")),
        "clearing_running_quantity": dec(pos.get("clearing_running_quantity")),
        "opened_at": instant(pos.get("created_at")),
        "updated_at": instant(pos.get("updated_at")),
        "payload": pos,
    }


def _chart_values(chart: object) -> dict:
    """The three figures of a `price_chart_data` block."""
    chart = _dict(chart)
    value, currency = money(chart.get("dollar_value"))
    return {"value": value, "currency": currency,
            "value_for_return": money(chart.get("dollar_value_for_return"))[0],
            "value_for_rate_of_return":
                money(chart.get("dollar_value_for_rate_of_return"))[0]}


def value_points(perf: dict) -> list[dict]:
    """The points of the value series' primary line, each with its
    timestamp and figures, oldest first. The line is the one flagged
    primary, or the only line; with none or several flagged, no line is
    the account's, and no point is read. A point without a value or a
    timestamp is left out."""
    lines = _list(perf.get("lines"))
    primary = [ln for ln in lines if ln.get("is_primary")]
    if not primary and len(lines) == 1:
        primary = lines
    if len(primary) != 1:
        return []
    out: dict[int, dict] = {}
    for segment in _list(primary[0].get("segments")):
        for point in _list(segment.get("points")):
            at = point.get("timestamp")
            if isinstance(at, bool) or not isinstance(at, (int, float, Decimal)):
                continue
            row = _chart_values(_dict(point.get("cursor_data"))
                                .get("price_chart_data"))
            if row["value"] is not None:
                out[round(at)] = {"at": round(at), **row}
    return [out[at] for at in sorted(out)]


def headline_row(account: str, perf: dict, points: list[dict],
                 snapshot_at: int) -> dict | None:
    """The account's value as the run read it: the series' headline, at
    its last point, the instant of the read. Beside it, the series' latest
    point before the run opened, a regular-session value (DESIGN.md §F).
    Without a point the headline has no instant, and no row is written."""
    if not points:
        return None
    row = _chart_values(_dict(perf.get("default_display")).get("price_chart_data"))
    if row["value"] is None:
        row = {k: v for k, v in points[-1].items() if k != "at"}
    bars = [p for p in points if p["at"] < snapshot_at]
    return {"account_external_id": account, "valued_at": points[-1]["at"],
            "display_span": text(perf.get("display_span")), **row,
            "last_bar_at": bars[-1]["at"] if bars else None,
            "last_bar_value": bars[-1]["value"] if bars else None}


def order_row(account: str, order: dict) -> dict | None:
    order_id = text(order.get("id"))
    if order_id is None:
        return None
    executed, currency = money(order.get("executed_notional"))
    total, total_currency = money(order.get("total_notional"))
    requested, requested_currency = money(order.get("dollar_based_amount"))
    return {
        "order_external_id": order_id,
        "account_external_id": account,
        "instrument_external_id": text(order.get("instrument_id"))
        or url_id(order.get("instrument")),
        "side": text(order.get("side")),
        "order_type": text(order.get("type")),
        "trigger": text(order.get("trigger")),
        "time_in_force": text(order.get("time_in_force")),
        "state": text(order.get("state")),
        "placed_agent": text(order.get("placed_agent")),
        "quantity": dec(order.get("quantity")),
        "cumulative_quantity": dec(order.get("cumulative_quantity")),
        "average_price": dec(order.get("average_price")),
        "requested_amount": requested,
        "executed_notional": executed,
        "total_notional": total,
        "fees": dec(order.get("fees")),
        "currency": currency or total_currency or requested_currency,
        "created_at": instant(order.get("created_at")),
        "last_transaction_at": instant(order.get("last_transaction_at")),
        "updated_at": instant(order.get("updated_at")),
        "payload": order,
    }


def execution_rows(account: str, order: dict) -> list[dict]:
    order_id = text(order.get("id"))
    rows = []
    for ex in _list(order.get("executions")):
        ex_id = text(ex.get("id"))
        if order_id is None or ex_id is None:
            continue
        rows.append({
            "execution_external_id": ex_id,
            "order_external_id": order_id,
            "account_external_id": account,
            "quantity": dec(ex.get("quantity")),
            "price": dec(ex.get("price")),
            "notional": dec(ex.get("rounded_notional")),
            "fees": dec(ex.get("fees")),
            "executed_at": instant(ex.get("timestamp")),
            "trade_date": text(ex.get("trade_execution_date")),
            "settlement_date": text(ex.get("settlement_date")),
            "payload": ex,
        })
    return rows


def dividend_row(account: str, div: dict) -> dict | None:
    div_id = text(div.get("id"))
    if div_id is None:
        return None
    return {
        "dividend_external_id": div_id,
        "account_external_id": account,
        "instrument_external_id": text(div.get("instrument_id"))
        or url_id(div.get("instrument")),
        "state": text(div.get("state")),
        "amount": dec(div.get("amount")),
        "rate": dec(div.get("rate")),
        "position": dec(div.get("position")),
        "withholding": dec(div.get("withholding")),
        "record_date": text(div.get("record_date")),
        "payable_date": text(div.get("payable_date")),
        "paid_at": instant(div.get("paid_at")),
        "payload": div,
    }


def transfer_flow(transfer: dict, account: str) -> str | None:
    """'in' or 'out' of `account`, or None when that cannot be told
    (DESIGN.md §D). On the originating side, the ACH detail's direction
    says it first ('deposit', 'withdrawal'), then the transfer's own: a
    pull brings money in, a push sends it out. On the receiving side the
    other account pulled or pushed, so the two turn round. An account on
    neither side has no flow."""
    direction = transfer.get("direction")
    if transfer.get("originating_account_id") == account:
        detail = _dict(transfer.get("details")).get("direction")
        if detail in ("deposit", "withdrawal"):
            return "in" if detail == "deposit" else "out"
        return {"pull": "in", "push": "out"}.get(direction)
    if transfer.get("receiving_account_id") == account:
        return {"pull": "out", "push": "in"}.get(direction)
    return None


def transfer_row(entry: dict) -> dict | None:
    """The `transfers` row of one transfers.json entry: the transfer, the
    account it was kept for, and its contribution detail."""
    t = _dict(entry.get("transfer"))
    t_id, account = text(t.get("id")), text(entry.get("account_number"))
    if t_id is None or account is None:
        return None
    flow = transfer_flow(t, account)
    amount = signed(dec(t.get("amount")), flow)
    net = signed(dec(t.get("net_amount")), flow)
    contribution = entry.get("contribution")
    detail = _dict(_dict(contribution).get("transfer"))
    tax_year = detail.get("taxYear")
    currency = t.get("currency")
    return {
        "transfer_external_id": t_id,
        "account_external_id": account,
        "transfer_type": text(t.get("transfer_type")),
        "direction": text(t.get("direction")),
        "flow": flow,
        "state": text(t.get("state")),
        "amount": amount,
        "net_amount": net,
        "service_fee": dec(t.get("service_fee")),
        "currency": currency.upper() if isinstance(currency, str) and currency
        else None,
        "created_at": instant(t.get("created_at")),
        "completed_at": instant(t.get("completed_at")),
        "updated_at": instant(t.get("updated_at")),
        "expected_landing_date": text(_dict(t.get("details"))
                                      .get("expected_landing_date")),
        "description": text(t.get("description")),
        "contribution_direction": text(detail.get("direction")),
        "tax_year": tax_year if isinstance(tax_year, int)
        and not isinstance(tax_year, bool) else None,
        "contribution_state": text(detail.get("state")),
        "payload": t,
        "contribution": None if contribution is None
        else silver.canonical_json(contribution),
    }


def instrument_row(inst: dict) -> dict | None:
    inst_id = text(inst.get("id"))
    if inst_id is None:
        return None
    return {
        "instrument_external_id": inst_id,
        "symbol": text(inst.get("symbol")),
        "name": text(inst.get("name")),
        "simple_name": text(inst.get("simple_name")),
        "instrument_type": text(inst.get("type")),
        "country": text(inst.get("country")),
        "state": text(inst.get("state")),
        "list_date": text(inst.get("list_date")),
        "payload": inst,
    }


def statement_listing_row(account: str, doc: dict) -> dict | None:
    """The `document_listing` row of a statement as the statements screen
    lists it (DESIGN.md §E), in the trade confirmations' columns."""
    doc_id = text(doc.get("id"))
    if doc_id is None:
        return None
    return {
        "edoc_id": doc_id,
        "account_external_id": account,
        "edoc_type": text(doc.get("docType")),
        "edoc_category": STATEMENT_KIND,
        "file_type": text(doc.get("fileType")),
        "doc_date": text(doc.get("date")),
        "updated_at": instant(doc.get("updatedAt")),
        "payload": doc,
    }


def listing_row(account: str, doc: dict) -> dict | None:
    edoc_id = text(doc.get("edoc_id"))
    if edoc_id is None:
        return None
    return {
        "edoc_id": edoc_id,
        "account_external_id": account,
        "edoc_type": text(doc.get("edoc_type")),
        "edoc_category": text(doc.get("edoc_category")),
        "file_type": text(doc.get("file_type")),
        "doc_date": text(doc.get("date")),
        "updated_at": instant(doc.get("updated_at")),
        "payload": doc,
    }


# ============================================================
# Writers
# ============================================================

_COLUMNS = {
    "accounts": ("snapshot_at", "account_external_id", "brokerage_account_type",
                 "account_type", "state", "management_type", "nickname",
                 "opened_at", "deactivated", "portfolio_cash", "cash",
                 "buying_power", "positions_read", "payload"),
    "positions": ("snapshot_at", "account_external_id", "instrument_external_id",
                  "symbol", "quantity", "average_buy_price",
                  "clearing_cost_basis", "clearing_average_cost",
                  "clearing_running_quantity", "opened_at", "updated_at",
                  "payload"),
    "account_values": ("snapshot_at", "account_external_id", "valued_at",
                       "value", "value_for_return", "value_for_rate_of_return",
                       "currency", "display_span", "last_bar_at",
                       "last_bar_value"),
    "value_points": ("account_external_id", "at", "value", "value_for_return",
                     "value_for_rate_of_return", "currency", "snapshot_at"),
    "orders": ("order_external_id", "account_external_id",
               "instrument_external_id", "side", "order_type", "trigger",
               "time_in_force", "state", "placed_agent", "quantity",
               "cumulative_quantity", "average_price", "requested_amount",
               "executed_notional", "total_notional", "fees", "currency",
               "created_at", "last_transaction_at", "updated_at",
               "snapshot_at", "payload"),
    "executions": ("execution_external_id", "order_external_id",
                   "account_external_id", "quantity", "price", "notional",
                   "fees", "executed_at", "trade_date", "settlement_date",
                   "snapshot_at", "payload"),
    "dividends": ("dividend_external_id", "account_external_id",
                  "instrument_external_id", "state", "amount", "rate",
                  "position", "withholding", "record_date", "payable_date",
                  "paid_at", "snapshot_at", "payload"),
    "transfers": ("transfer_external_id", "account_external_id",
                  "transfer_type", "direction", "flow", "state", "amount",
                  "net_amount", "service_fee", "currency", "created_at",
                  "completed_at", "updated_at", "expected_landing_date",
                  "description", "contribution_direction", "tax_year",
                  "contribution_state", "snapshot_at", "payload",
                  "contribution"),
    "document_listing": ("edoc_id", "account_external_id", "edoc_type",
                         "edoc_category", "file_type", "doc_date",
                         "updated_at", "snapshot_at", "payload"),
    "gift_feeds": ("snapshot_at", "feed", "account_external_id", "payload"),
}

# The event tables' keys. A row read again replaces silver's only from a
# run as new or newer (_write); the other tables key on the run.
_EVENT_KEYS = {
    "orders": ("order_external_id",),
    "executions": ("execution_external_id",),
    "dividends": ("dividend_external_id",),
    "transfers": ("transfer_external_id", "account_external_id"),
    "document_listing": ("edoc_id",),
    "value_points": ("account_external_id", "at"),
}

# An instrument's figures come from the newest run that read it; its seen
# bounds span every run.
_INSTRUMENT_FIGURES = ("symbol", "name", "simple_name", "instrument_type",
                       "country", "state", "list_date", "payload")
_INSTRUMENT_UPSERT = f"""
INSERT INTO instruments (instrument_external_id, {", ".join(_INSTRUMENT_FIGURES)},
                         first_seen_at, last_seen_at)
VALUES (:instrument_external_id, {", ".join(f":{c}" for c in _INSTRUMENT_FIGURES)},
        :snapshot_at, :snapshot_at)
ON CONFLICT (instrument_external_id) DO UPDATE SET
    {", ".join(f"{c} = CASE WHEN excluded.last_seen_at >= instruments.last_seen_at "
               f"THEN excluded.{c} ELSE instruments.{c} END"
               for c in _INSTRUMENT_FIGURES)},
    first_seen_at = MIN(first_seen_at, excluded.first_seen_at),
    last_seen_at = MAX(last_seen_at, excluded.last_seen_at)"""


def _upsert_newer(conn: sqlite3.Connection, table: str,
                  rows: list[dict]) -> None:
    """Write event `rows` into `table`. A row whose key silver holds takes
    its place only when its run is as new or newer."""
    columns, key = _COLUMNS[table], _EVENT_KEYS[table]
    updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c not in key)
    conn.executemany(
        f"INSERT INTO {table} ({', '.join(columns)}) "
        f"VALUES ({', '.join(f':{c}' for c in columns)}) "
        f"ON CONFLICT ({', '.join(key)}) DO UPDATE SET {updates} "
        f"WHERE excluded.snapshot_at >= {table}.snapshot_at", rows)


def _write(conn: sqlite3.Connection, table: str, snapshot_at: int,
           rows: list[dict | None]) -> int:
    """Write `rows` (None entries dropped) into `table`, each stamped with
    the run and its payload made canonical JSON. Returns how many."""
    out = []
    for row in rows:
        if row is None:
            continue
        row = {**row, "snapshot_at": snapshot_at}
        if "payload" in row:
            row["payload"] = silver.canonical_json(row["payload"])
        out.append(row)
    if table in _EVENT_KEYS:
        _upsert_newer(conn, table, out)
    else:
        silver.upsert_rows(conn, table, _COLUMNS[table], out)
    return len(out)


def _write_feed(conn: sqlite3.Connection, snapshot_at: int, feed: str,
                account: str, body: object) -> None:
    """Keep a gift feed as served (`account` '' for the login's own). A
    feed the run did not write (None) is skipped."""
    if body is not None:
        silver.upsert_rows(conn, "gift_feeds", _COLUMNS["gift_feeds"],
                           [(snapshot_at, feed, account,
                             silver.canonical_json(body))])


def _write_instruments(conn: sqlite3.Connection, snapshot_at: int,
                       rows: list[dict | None]) -> None:
    conn.executemany(_INSTRUMENT_UPSERT, [
        {**r, "snapshot_at": snapshot_at,
         "payload": silver.canonical_json(r["payload"])}
        for r in rows if r is not None])


def _record_documents(conn: sqlite3.Connection, run_dir: Path,
                      snapshot_at: int, account: str, folder: Path,
                      kind: str) -> int:
    """Index the PDFs of `folder`, named `<date>_<id>.pdf`, as documents
    of `kind`. Returns how many are new. A PDF that cannot be read stops
    the load, naming it under the account number masked."""
    new = 0
    for pdf in sorted(folder.glob("*.pdf")):
        try:
            new += documents.record_pdf_document(
                conn, snapshot_at, account, pdf, kind=kind,
                doc_date=parse.iso_date_to_epoch(pdf.stem.partition("_")[0]))
        except OSError as exc:
            raise _broken_run(
                run_dir, f"{bronze.log_id(account)}/{folder.name}/{pdf.name} is "
                         f"unreadable ({type(exc).__name__})") from exc
    return new


# ============================================================
# Per-run loader
# ============================================================

def _broken_run(run_dir: Path, what: str) -> rebuild.LoadStop:
    """The stop for a run whose bronze cannot be read: it names the run
    dir and the way on, since every later run waits behind it."""
    return rebuild.LoadStop(
        f"run {run_dir.name}: {what}. The load stopped at this run and left "
        f"the silver as it was. Move that run dir out of the bronze dir, "
        f"then load again.")


def read_json(run_dir: Path, rel: str, shape: type | tuple[type, ...], *,
              required: bool = False, label: str | None = None):
    """The parsed JSON of `rel` in `run_dir`, which must be a `shape`
    (list, dict or both). A JSON number with a fraction is read as a
    Decimal. A file that is absent is None, unless `required`. One that
    is there but unreadable, or of another shape, stops the load. The stop
    names the file as `label`, by default `rel`."""
    label = label or rel
    try:
        body = json.loads((run_dir / rel).read_text(encoding="utf-8"),
                          parse_float=Decimal)
    except FileNotFoundError as exc:
        if required:
            raise _broken_run(run_dir, f"{label} is missing") from exc
        return None
    except (OSError, ValueError) as exc:
        raise _broken_run(run_dir, f"{label} is unreadable "
                                   f"({type(exc).__name__})") from exc
    if not isinstance(body, shape):
        raise _broken_run(run_dir, f"{label} has the wrong shape")
    return body


def listing_rows(listing: object) -> list[dict]:
    """The rows of a documents listing. The download writes it as a list.
    An earlier download wrote it as an object with its rows under
    `documents`, and a stored run may hold that form, so both are read."""
    if isinstance(listing, dict):
        listing = listing.get("documents")
    return _list(listing)


def load_account(conn: sqlite3.Connection, run_dir: Path, snapshot_at: int,
                 account: str) -> tuple[int, int, int, bool]:
    """One account's files. Returns its (positions, orders, new
    documents), and whether the run read its positions. A stop names a
    file under the account number masked, as every log line does. So does
    the stop for a file that holds another account's rows."""
    stem = bronze.safe_stem(account)

    def read(name: str, shape, *, owned: bool = False):
        label = f"{bronze.log_id(account)}/{name}"
        body = read_json(run_dir, f"{stem}/{name}", shape, label=label)
        rows = _list(body)
        if owned and rh.own_rows(rows, account) != rows:
            raise _broken_run(run_dir, f"{label} holds another account's rows")
        return body

    orders = _list(read("orders.json", list, owned=True))
    n_orders = _write(conn, "orders", snapshot_at,
                      [order_row(account, o) for o in orders])
    _write(conn, "executions", snapshot_at,
           [r for o in orders for r in execution_rows(account, o)])
    positions = read("positions.json", list, owned=True)
    n_positions = _write(conn, "positions", snapshot_at,
                         [position_row(account, p) for p in _list(positions)])
    dividends = _list(read("dividends.json", list, owned=True))
    _write(conn, "dividends", snapshot_at,
           [dividend_row(account, d) for d in dividends])

    perf = read("performance.json", dict)
    if perf is not None:
        points = value_points(perf)
        _write(conn, "account_values", snapshot_at,
               [headline_row(account, perf, points, snapshot_at)])
        _write(conn, "value_points", snapshot_at,
               [{"account_external_id": account, **p} for p in points])

    _write_feed(conn, snapshot_at, "history", account,
                read("gift_history.json", (dict, list)))

    listing = listing_rows(read("documents/listing.json", (list, dict)))
    _write(conn, "document_listing", snapshot_at,
           [listing_row(account, d) for d in listing])
    statements = _list(read("statements/listing.json", list))
    _write(conn, "document_listing", snapshot_at,
           [statement_listing_row(account, d) for d in statements])
    n_docs = 0
    for name, kind in (("documents", TRADE_CONFIRM_KIND),
                       ("statements", STATEMENT_KIND)):
        folder = run_dir / stem / name
        if folder.is_dir():
            n_docs += _record_documents(conn, run_dir, snapshot_at, account,
                                        folder, kind)
    return n_positions, n_orders, n_docs, positions is not None


def load_run(conn: sqlite3.Connection, run: loader.Run) -> tuple[int, ...]:
    """Load one bronze run. The frame owns the transaction and the
    `dump_runs` row. Returns the run's counts, in RUN_COUNTS order."""
    run_dir, snapshot_at = run.dir, run.snapshot_at
    if run.manifest is None:
        raise _broken_run(run_dir, "run.json is missing or unreadable")
    rows = [r for r in (account_row(a) for a in _list(
        read_json(run_dir, "accounts.json", list, required=True)))
        if r is not None]

    n_positions = n_orders = n_docs = 0
    for row in rows:
        p, o, d, read = load_account(conn, run_dir, snapshot_at,
                                     row["account_external_id"])
        row["positions_read"] = int(read)
        n_positions, n_orders, n_docs = n_positions + p, n_orders + o, n_docs + d
    n_accounts = _write(conn, "accounts", snapshot_at, rows)

    transfers = _list(read_json(run_dir, "transfers.json", list))
    n_transfers = _write(conn, "transfers", snapshot_at,
                         [transfer_row(t) for t in transfers])
    _write_instruments(conn, snapshot_at, [
        instrument_row(i) for i in _list(
            read_json(run_dir, "instruments.json", list))])
    _write_feed(conn, snapshot_at, "gifting", "",
                read_json(run_dir, "gifting.json", (dict, list)))
    return n_accounts, n_positions, n_orders, n_transfers, n_docs


# ============================================================
# The statement pass
# ============================================================

# The statement documents, in the order the pass reads them: the first
# document of an account and period is the one kept.
_STATEMENTS_SQL = (
    "SELECT d.sha256, d.account_external_id, d.filename, r.run_dir"
    "  FROM documents d JOIN dump_runs r ON r.snapshot_at = d.snapshot_at"
    f" WHERE d.doc_kind = '{STATEMENT_KIND}'"
    " ORDER BY d.doc_date, d.snapshot_at, d.sha256")
_STATEMENT_TABLES = ("statements", "statement_summary", "statement_holdings",
                     "statement_activity")


def _fig(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _day(value) -> str | None:
    return None if value is None else value.isoformat()


def statement_problems(account: str, parsed: dict) -> list[str]:
    """The parser's checks, and whether the printed account number ends
    as the account's does: a statement of another account is not this
    one's."""
    out = statement_parser.problems(parsed)
    if parsed["account_last4"] != account[-4:]:
        out.append("the printed account number is not the account's")
    return out


def store_statement(conn: sqlite3.Connection, account: str, sha: str,
                    parsed: dict) -> int:
    """Write a statement that passed its checks, and return how many rows.
    The first document of an account and period writes them. Another with
    the same totals is a copy and writes none; one with other totals is
    kept out with a warning."""
    period_end = _day(parsed["period_end"])
    row = (account, period_end, _day(parsed["period_start"]),
           _fig(parsed["total_securities"]), _fig(parsed["cash_balance"]),
           _fig(parsed["total_priced_portfolio"]), sha)
    held = conn.execute(
        "SELECT total_securities, cash_balance, total_priced_portfolio,"
        " source_sha256 FROM statements"
        " WHERE account_external_id = ? AND period_end = ?",
        row[:2]).fetchone()
    if held is not None:
        if tuple(held[:3]) != row[3:6]:
            log.warning("statement %s ending %s: another copy states other "
                        "totals; keeping those of %s", bronze.log_id(account),
                        period_end, held[3][:12])
        return 0
    conn.execute("INSERT INTO statements VALUES (?,?,?,?,?,?,?)", row)
    summary = [(sha, section, label, _fig(first), _fig(second))
               for section in (statement_parser.ACCOUNT_SUMMARY,
                               statement_parser.INCOME,
                               statement_parser.CONTRIBUTIONS)
               for label, (first, second) in parsed[section].items()]
    conn.executemany("INSERT INTO statement_summary VALUES (?,?,?,?,?)",
                     summary)
    holdings = [(sha, n, h["description"], h["symbol"], h["acct_type"],
                 _fig(h["quantity"]), _fig(h["price"]),
                 _fig(h["market_value"]), _fig(h["portfolio_pct"]))
                for n, h in enumerate(parsed["holdings"], 1)]
    conn.executemany("INSERT INTO statement_holdings VALUES "
                     "(?,?,?,?,?,?,?,?,?)", holdings)
    moves = [(sha, section, n, m["description"], m["symbol"], m["acct_type"],
              m["transaction"], _day(m["date"]), _day(m["settle_date"]),
              _fig(m["quantity"]), _fig(m["price"]), _fig(m["debit"]),
              _fig(m["credit"]))
             for section, rows in parsed["movements"].items()
             for n, m in enumerate(rows, 1)]
    conn.executemany("INSERT INTO statement_activity VALUES "
                     "(?,?,?,?,?,?,?,?,?,?,?,?,?)", moves)
    return 1 + len(summary) + len(holdings) + len(moves)


def load_statements(conn: sqlite3.Connection, bronze_dir: Path) -> int:
    """Read every statement the current parser generation has not read
    into the statement tables, and record it read. Returns how many were
    read.

    The PDFs are read first. Then the rows of every one that was read go,
    and the new rows are written, so a moved generation writes its
    statements into empty tables, in the pass's order. A document whose
    file is gone, or whose pdftotext timed out, stays pending: a later
    load reads it, and the rows an earlier parser wrote for it stay until
    then. One that pdftotext cannot read, that prints no period or that
    fails its checks is recorded with no row and a warning: its bytes
    will not read better under the same parser. A missing pdftotext stops
    the load."""
    results: list[tuple[str, str, dict | None]] = []
    for sha, account, filename, run_dir in derivations.pending_derivations(
            conn, STATEMENT_SCOPE, STATEMENT_GENERATION, _STATEMENTS_SQL):
        label = f"statement {bronze.log_id(account)} {filename}"
        path = (bronze_dir / Path(run_dir).name / bronze.safe_stem(account)
                / "statements" / filename)
        if not path.is_file():
            log.warning("%s: not in bronze; not read, and the rows of an "
                        "earlier read stay", label)
            continue
        parsed = None
        try:
            parsed = statement_parser.parse_statement_pdf(path)
        except pdftotext.ToolMissing as exc:
            raise rebuild.LoadStop(
                f"{exc}. No statement can be read; install poppler-utils, "
                f"then load again.") from exc
        except pdftotext.ExtractionError as exc:
            if isinstance(exc.__cause__, subprocess.TimeoutExpired):
                log.warning("%s: %s; the next load reads it", label, exc)
                continue
            problems = [str(exc)]
        else:
            problems = ["no statement read"] if parsed is None \
                else statement_problems(account, parsed)
        if problems:
            log.warning("%s: %s; nothing kept", label, "; ".join(problems))
            parsed = None
        results.append((sha, account, parsed))
    for table in _STATEMENT_TABLES:
        conn.executemany(f"DELETE FROM {table} WHERE source_sha256 = ?",
                         [(sha,) for sha, _, _ in results])
    for sha, account, parsed in results:
        stored = store_statement(conn, account, sha, parsed) if parsed else 0
        derivations.record_derivation(conn, sha, STATEMENT_SCOPE,
                                      STATEMENT_GENERATION, stored)
    return len(results)


def _statement_pass(conn: sqlite3.Connection, load: loader.Load) -> None:
    """The statement pass of a load, in one transaction."""
    with silver.transaction(conn):
        read = load_statements(conn, load.bronze_dir)
    if read:
        log.info("read %d statement(s)", read)


RUN_COUNTS = ("account(s)", "position(s)", "order(s)", "transfer(s)",
              "new document(s)")


def run_columns(run: loader.Run) -> dict:
    """The run's `dump_runs` row, with its run.json."""
    return {**loader.given_run_columns(run),
            "payload": silver.canonical_json(run.manifest)}


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    p.add_argument("--bronze-dir", type=Path, required=True,
                   help="Bronze tree root (holds the <UTC-ts>/ run dirs).")
    p.add_argument("--silver-db", type=Path, default=None,
                   help="Silver SQLite path. Default: "
                        "<bronze-dir>/trumpaccount.db.")
    return p


def _paths(args: argparse.Namespace) -> tuple[Path, Path]:
    return args.silver_db or (args.bronze_dir / "trumpaccount.db"), args.bronze_dir


SPEC = loader.LoaderSpec(
    name="trumpaccount", schema=MIGRATIONS_DIR, load_run=load_run,
    parser=_parser, counts=RUN_COUNTS, defaults=_paths,
    after_runs=_statement_pass, run_columns=run_columns)


def main(argv: list[str] | None = None) -> int:
    return loader.main(SPEC, argv)


if __name__ == "__main__":
    sys.exit(main())
