"""Unit tests for the trumpaccount silver loader — synthetic bronze only.
Covers the projections and the transfer's sign from either side, the
value series, its headline and last bar, the per-run load end to end
through `main`, idempotency and --force, runs loaded out of order, the
incremental check, a run without its orders, the runs that stop the
load (an account list missing, unreadable or of the wrong shape, another
file or a PDF unreadable, a corrupt run.json, another account's rows),
and the statement pass (a statement read into its tables once per parser
generation, kept out when it fails its checks or is another account's,
a second copy of a period, a PDF that is gone, does not extract or times
out, a missing pdftotext)."""
from __future__ import annotations

import json
import logging
import sqlite3
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest
from collectorkit import pdftotext

import load
from statement_text import BUY, CONTRIBUTION, statement
from synth import ACCOUNT, INSTRUMENT, OTHER
BANK = "00000000-0000-4000-8000-0000000000b1"
T0 = 1_767_268_800            # 2026-01-01T12:00:00Z


def _money(amount: str) -> dict:
    return {"amount": amount, "currency_code": "USD",
            "currency_id": "00000000-0000-4000-8000-0000000000c1"}


def _point(at: int, value: str) -> dict:
    return {"timestamp": float(at), "x": 0.5, "y": 0.5, "cursor_data": {
        "label": {"value": "Synthetic"}, "price_chart_data": {
            "dollar_value": _money(value),
            "dollar_value_for_return": _money("0.5"),
            "dollar_value_for_rate_of_return": _money("100")}}}


def _order(n: int, day: str, *, qty="1.00000000", notional="100.00",
           state="filled") -> dict:
    return {
        "id": f"order-{n}", "instrument_id": INSTRUMENT,
        "account": f"https://api.robinhood.com/accounts/{ACCOUNT}/",
        "instrument": f"https://api.robinhood.com/instruments/{INSTRUMENT}/",
        "position": f"https://api.robinhood.com/positions/{ACCOUNT}/{INSTRUMENT}/",
        "side": "buy", "type": "market", "trigger": "immediate",
        "time_in_force": "gtc", "state": state, "placed_agent": "auto_invest",
        "quantity": qty, "cumulative_quantity": qty,
        "average_price": "100.00000000", "fees": "0",
        "dollar_based_amount": _money(notional),
        "executed_notional": _money(notional),
        "total_notional": _money(notional),
        "created_at": f"{day}T14:00:00.000000Z",
        "last_transaction_at": f"{day}T14:30:00Z",
        "updated_at": f"{day}T15:00:00.000000Z",
        "executions": [{"id": f"exec-{n}", "quantity": qty,
                        "price": "100.00000000", "rounded_notional": notional,
                        "fees": "0", "timestamp": f"{day}T14:30:00.000000Z",
                        "trade_execution_date": day,
                        "settlement_date": day}]}


def _transfer(t_id: str, amount: str, *, detail="deposit", direction="pull",
              state="completed", account=ACCOUNT, receiving=BANK) -> dict:
    return {
        "account_number": account,
        "transfer": {
            "id": t_id, "amount": amount, "net_amount": amount,
            "service_fee": "0.00", "currency": "usd", "direction": direction,
            "state": state, "transfer_type": "originated_ach",
            "originating_account_id": ACCOUNT, "receiving_account_id": receiving,
            "description": "Synthetic Child deposit",
            "created_at": "2025-12-25T10:00:00.000000-05:00",
            "completed_at": "2026-01-01T09:00:00.000000-05:00",
            "updated_at": "2026-01-01T09:00:00.000000-05:00",
            "details": {"direction": detail,
                        "expected_landing_date": "2026-01-01"}},
        "contribution": {"transfer": {
            "id": t_id, "direction": "CONTRIBUTION", "taxYear": 2026,
            "state": "COMPLETE", "amount": {"amount": amount,
                                            "currency": "USD"}}}}


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))


def make_run(root: Path, slug: str, *, orders=None, quantity="1.00000000",
             cash="0.0000", points=None, transfers=None, with_orders=True,
             pdf=True, status="complete", statements=()) -> Path:
    """A synthetic bronze run in download.py's layout. `statements` are
    the (id, PDF bytes) of its monthly statements, each dated
    2026-11-30."""
    run = root / slug
    acct = run / ACCOUNT
    orders = [_order(1, "2026-01-02")] if orders is None else orders
    points = [(T0, "100.00"), (T0 + 300, "101.50")] if points is None else points
    _write(run / "run.json", {"source": "trumpaccount", "status": status,
                              "created_at": slug,
                              "account_numbers": [ACCOUNT], "counts": {}})
    _write(run / "accounts.json", [{
        "account_number": ACCOUNT, "brokerage_account_type": "plan_530a_trump",
        "type": "cash", "state": "active", "management_type": "self_allocated",
        "nickname": "Synthetic Child", "deactivated": False,
        "created_at": "2025-12-20T10:00:00.000000Z",
        "portfolio_cash": cash, "cash": cash, "buying_power": cash}])
    if with_orders:
        _write(acct / "orders.json", orders)
        _write(acct / "positions.json", [{
            "account_number": ACCOUNT, "instrument_id": INSTRUMENT,
            "symbol": "SPYM", "quantity": quantity,
            "average_buy_price": "100.0000", "clearing_cost_basis": "100.00",
            "clearing_average_cost": "100.00",
            "clearing_running_quantity": quantity,
            "created_at": "2026-01-02T14:30:00.000000Z",
            "updated_at": "2026-01-02T14:30:00.000000Z"}])
        listing = [{"edoc_id": "doc-1", "date": "2026-01-02",
                    "edoc_type": "plan_530a_trump_trade_confirm",
                    "edoc_category": "trade_confirm", "file_type": "pdf",
                    "updated_at": "2026-01-03T00:00:00Z"}]
        _write(acct / "documents" / "listing.json", listing)
        if pdf:
            (acct / "documents" / "2026-01-02_doc-1.pdf").write_bytes(
                b"%PDF-1.4 synthetic")
    if statements:
        _write(acct / "statements" / "listing.json", [
            {"id": sid, "accountId": ACCOUNT, "date": "2026-11-30",
             "fileType": "pdf", "docType": "plan_530a_trump_statement",
             "updatedAt": "2026-12-01T09:00:00Z"} for sid, _ in statements])
        for sid, data in statements:
            (acct / "statements" / f"2026-11-30_{sid}.pdf").write_bytes(data)
    _write(acct / "dividends.json", [])
    _write(acct / "performance.json", {
        "display_span": "all",
        "default_display": {"price_chart_data": {
            "dollar_value": _money(points[-1][1]) if points else None}},
        "lines": [{"is_primary": True, "segments": [
            {"points": [_point(at, v) for at, v in points]}]}]})
    _write(acct / "gift_history.json", {"next": None, "results": []})
    _write(run / "transfers.json",
           [_transfer("t1", "100.00")] if transfers is None else transfers)
    _write(run / "instruments.json", [{
        "id": INSTRUMENT, "symbol": "SPYM", "name": "Example S&P 500 ETF",
        "simple_name": "", "type": "etp", "country": "US", "state": "active",
        "list_date": "2000-01-01"}])
    _write(run / "gifting.json", {"nextCursor": ""})
    return run


def _load(bronze: Path, *extra: str) -> int:
    return load.main(["--bronze-dir", str(bronze), *extra])


def _db(bronze: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(bronze / "trumpaccount.db")
    conn.row_factory = sqlite3.Row
    return conn


# --- scalars and projections ----------------------------------------------

def test_dec_keeps_the_served_digits():
    assert load.dec("0.10000000") == "0.10000000"
    assert load.dec(" 12.5 ") == "12.5"
    assert load.dec(3) == "3"
    assert load.dec(Decimal("1234.5678901")) == "1234.5678901"
    assert load.dec(Decimal("1E-5")) == "0.00001"
    for raw in (None, True, "", "abc", "NaN", "Infinity", "1_000", "١٢",
                1.5, {"a": 1}):
        assert load.dec(raw) is None, raw


def test_signed_sets_the_sign_whatever_was_served():
    assert load.signed("100.00", "in") == "100.00"
    assert load.signed("-100.00", "in") == "100.00"
    assert load.signed("100.00", "out") == "-100.00"
    assert load.signed("-100.00", "out") == "-100.00"
    assert load.signed("0.00", "out") == "0.00"
    assert load.signed("-5.00", None) == "-5.00"
    assert load.signed(None, "in") is None


def test_url_id_is_the_last_segment():
    assert load.url_id(
        f"https://api.robinhood.com/instruments/{INSTRUMENT}/") == INSTRUMENT
    assert load.url_id(None) is None


@pytest.mark.parametrize("side, detail, direction, flow", [
    ("originating", "deposit", "pull", "in"),
    ("originating", "withdrawal", "push", "out"),
    ("originating", None, "pull", "in"),
    ("originating", None, "push", "out"),
    ("originating", None, "sideways", None),
    ("receiving", "deposit", "pull", "out"),
    ("receiving", None, "push", "in"),
    ("neither", "deposit", "pull", None),
])
def test_transfer_flow(side, detail, direction, flow):
    transfer = {"details": {"direction": detail}, "direction": direction,
                "originating_account_id": BANK, "receiving_account_id": BANK}
    if side != "neither":
        transfer[f"{side}_account_id"] = ACCOUNT
    assert load.transfer_flow(transfer, ACCOUNT) == flow


@pytest.mark.parametrize("served", ["25.00", "-25.00"])
def test_a_transfer_out_is_signed_negative(served):
    row = load.transfer_row(_transfer("t9", served, detail="withdrawal",
                                      direction="push"))
    assert (row["flow"], row["amount"], row["net_amount"]) == (
        "out", "-25.00", "-25.00")


def test_a_transfer_names_its_contribution_year():
    row = load.transfer_row(_transfer("t1", "100.00"))
    assert (row["amount"], row["flow"], row["currency"]) == ("100.00", "in", "USD")
    assert (row["contribution_direction"], row["tax_year"]) == (
        "CONTRIBUTION", 2026)
    assert json.loads(row["contribution"])["transfer"]["taxYear"] == 2026


def test_a_transfer_without_its_detail_keeps_none():
    entry = _transfer("t1", "100.00")
    entry["contribution"] = None
    row = load.transfer_row(entry)
    assert row["contribution"] is None and row["tax_year"] is None


def test_value_points_are_the_primary_line_once_each():
    perf = {"lines": [
        {"is_primary": False, "segments": [{"points": [_point(T0, "1")]}]},
        {"is_primary": True, "segments": [
            {"points": [_point(T0 + 300, "2"), _point(T0, "1.5")]},
            {"points": [_point(T0 + 300, "2.5"), {"timestamp": None}]}]}]}
    points = load.value_points(perf)
    assert [(p["at"], p["value"]) for p in points] == [
        (T0, "1.5"), (T0 + 300, "2.5")]


def test_value_points_need_one_line_of_the_account():
    line = {"segments": [{"points": [_point(T0, "1")]}]}
    assert [p["at"] for p in load.value_points({"lines": [line]})] == [T0]
    assert load.value_points({"lines": [line, line]}) == []
    flagged = {**line, "is_primary": True}
    assert load.value_points({"lines": [flagged, flagged]}) == []


def test_the_headline_is_dated_at_the_last_point():
    perf = {"default_display": {"price_chart_data": {
        "dollar_value": _money("9.00")}}}
    points = [{"at": T0, "value": "8.00"}, {"at": T0 + 600, "value": "8.50"}]
    row = load.headline_row(ACCOUNT, perf, points, T0 + 590)
    assert (row["valued_at"], row["value"], row["currency"]) == (
        T0 + 600, "9.00", "USD")
    # The last bar is the latest point before the run opened.
    assert (row["last_bar_at"], row["last_bar_value"]) == (T0, "8.00")
    row = load.headline_row(ACCOUNT, perf, points[1:], T0 + 590)
    assert (row["last_bar_at"], row["last_bar_value"]) == (None, None)
    assert load.headline_row(ACCOUNT, perf, [], T0) is None


def test_a_headline_without_its_value_takes_the_last_points():
    points = [{"at": T0, "value": "8.00", "currency": "USD",
               "value_for_return": None, "value_for_rate_of_return": None}]
    assert load.headline_row(ACCOUNT, {}, points, T0 + 1)["value"] == "8.00"


# --- the load end to end --------------------------------------------------

def test_a_run_loads_every_table(tmp_path):
    make_run(tmp_path, "20260102T200000Z")
    assert _load(tmp_path) == 0
    db = _db(tmp_path)
    acct = db.execute("SELECT * FROM accounts").fetchone()
    assert (acct["account_external_id"], acct["portfolio_cash"],
            acct["deactivated"], acct["positions_read"]) == (
        ACCOUNT, "0.0000", 0, 1)
    pos = db.execute("SELECT * FROM positions").fetchone()
    assert (pos["instrument_external_id"], pos["quantity"],
            pos["clearing_cost_basis"], pos["clearing_running_quantity"]) == (
        INSTRUMENT, "1.00000000", "100.00", "1.00000000")
    val = db.execute("SELECT * FROM account_values").fetchone()
    assert (val["valued_at"], val["value"], val["last_bar_at"],
            val["last_bar_value"]) == (T0 + 300, "101.50", T0 + 300, "101.50")
    assert db.execute("SELECT COUNT(*) FROM value_points").fetchone()[0] == 2
    order = db.execute("SELECT * FROM orders").fetchone()
    assert (order["side"], order["executed_notional"], order["currency"],
            order["last_transaction_at"]) == ("buy", "100.00", "USD",
                                              T0 + 24 * 3600 + 9000)
    ex = db.execute("SELECT * FROM executions").fetchone()
    assert (ex["order_external_id"], ex["trade_date"]) == ("order-1",
                                                           "2026-01-02")
    tr = db.execute("SELECT * FROM transfers").fetchone()
    assert (tr["amount"], tr["flow"], tr["tax_year"]) == ("100.00", "in", 2026)
    inst = db.execute("SELECT * FROM instruments").fetchone()
    assert (inst["symbol"], inst["instrument_type"]) == ("SPYM", "etp")
    doc = db.execute("SELECT * FROM documents").fetchone()
    assert (doc["doc_kind"], doc["filename"], doc["account_external_id"]) == (
        "trade_confirm", "2026-01-02_doc-1.pdf", ACCOUNT)
    assert json.loads(doc["payload"]) == {"source_name": "2026-01-02_doc-1.pdf"}
    assert db.execute("SELECT edoc_id FROM document_listing").fetchone()[0] == "doc-1"
    assert sorted(tuple(r) for r in db.execute(
        "SELECT feed, account_external_id FROM gift_feeds")) == [
        ("gifting", ""), ("history", ACCOUNT)]
    run = db.execute("SELECT * FROM dump_runs").fetchone()
    assert json.loads(run["payload"])["status"] == "complete"


def test_a_reload_is_a_no_op_and_force_rebuilds(tmp_path):
    make_run(tmp_path, "20260102T200000Z")
    assert _load(tmp_path) == 0
    assert _load(tmp_path) == 0
    assert _load(tmp_path, "--force") == 0
    db = _db(tmp_path)
    assert db.execute("SELECT COUNT(*) FROM dump_runs").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1


def test_a_later_reading_replaces_an_event_row(tmp_path):
    make_run(tmp_path, "20260102T200000Z",
             orders=[_order(1, "2026-01-02", state="queued")])
    make_run(tmp_path, "20260103T200000Z")
    assert _load(tmp_path) == 0
    order = _db(tmp_path).execute("SELECT state, snapshot_at FROM orders").fetchone()
    assert order["state"] == "filled"
    assert order["snapshot_at"] == T0 + 2 * 86400 + 8 * 3600


def test_an_older_run_loaded_later_replaces_nothing(tmp_path):
    # The older run is loaded after the newer one, as when a run dir moved
    # out after a stop comes back.
    make_run(tmp_path, "20260103T200000Z")
    assert _load(tmp_path) == 0
    make_run(tmp_path, "20260102T200000Z",
             orders=[_order(1, "2026-01-02", state="queued")],
             transfers=[_transfer("t1", "100.00", state="pending")])
    assert _load(tmp_path) == 0
    db = _db(tmp_path)
    assert db.execute("SELECT COUNT(*) FROM dump_runs").fetchone()[0] == 2
    assert db.execute("SELECT state FROM orders").fetchone()[0] == "filled"
    assert db.execute("SELECT state FROM transfers").fetchone()[0] == "completed"
    inst = db.execute("SELECT first_seen_at, last_seen_at FROM instruments").fetchone()
    assert tuple(inst) == (T0 + 86400 + 8 * 3600, T0 + 2 * 86400 + 8 * 3600)


def test_a_transfer_between_two_accounts_is_kept_for_each(tmp_path):
    make_run(tmp_path, "20260102T200000Z", transfers=[
        _transfer("t1", "100.00", detail=None, direction="push",
                  receiving=OTHER),
        _transfer("t1", "100.00", detail=None, direction="push",
                  account=OTHER, receiving=OTHER)])
    assert _load(tmp_path) == 0
    rows = _db(tmp_path).execute(
        "SELECT account_external_id, flow, amount FROM transfers "
        "ORDER BY account_external_id").fetchall()
    assert [tuple(r) for r in rows] == [(ACCOUNT, "out", "-100.00"),
                                        (OTHER, "in", "100.00")]


def test_a_figure_served_as_a_number_keeps_its_digits(tmp_path):
    run = make_run(tmp_path, "20260102T200000Z")
    path = run / ACCOUNT / "performance.json"
    path.write_text(path.read_text().replace(
        '"amount": "101.50"', '"amount": 1234.5678901'))
    assert _load(tmp_path) == 0
    assert _db(tmp_path).execute(
        "SELECT value FROM account_values").fetchone()[0] == "1234.5678901"


def test_a_run_without_its_orders_has_no_positions(tmp_path):
    make_run(tmp_path, "20260102T200000Z", with_orders=False)
    assert _load(tmp_path) == 0
    db = _db(tmp_path)
    for table in ("orders", "positions", "document_listing", "documents"):
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM account_values").fetchone()[0] == 1
    # The account row says its positions were not read, not that none are held.
    assert db.execute("SELECT positions_read FROM accounts").fetchone()[0] == 0


def test_gift_feeds_of_any_shape_load(tmp_path):
    run = make_run(tmp_path, "20260102T200000Z")
    _write(run / ACCOUNT / "gift_history.json", [])
    _write(run / "gifting.json", [])
    assert _load(tmp_path) == 0
    assert _db(tmp_path).execute(
        "SELECT COUNT(*) FROM gift_feeds").fetchone()[0] == 2


def test_runs_loaded_one_by_one_equal_one_forced_load(tmp_path, texts):
    # The later runs move the value, add an order, drop the documents, and
    # hold the statement again, the last one rendered anew.
    from collectorkit import incremental

    again = b"%PDF-1.4 synthetic statement, rendered again"
    texts[again] = statement()
    fixture = tmp_path / "fixture"
    runs = [make_run(fixture, "20260102T200000Z",
                     statements=[("stmt-1", STATEMENT_PDF)]),
            make_run(fixture, "20260103T200000Z", quantity="2.00000000",
                     orders=[_order(1, "2026-01-02"), _order(2, "2026-01-03")],
                     points=[(T0, "100.00"), (T0 + 300, "102.00"),
                             (T0 + 86400, "201.00")],
                     statements=[("stmt-1", STATEMENT_PDF)]),
            make_run(fixture, "20260104T200000Z", pdf=False,
                     statements=[("stmt-1", again)],
                     transfers=[_transfer("t1", "100.00"),
                                _transfer("t2", "100.00", state="pending")])]
    incremental.check(load.main, lambda db, bronze: [
        "--silver-db", str(db), "--bronze-dir", str(bronze)],
        runs, tmp_path / "work")


@pytest.mark.parametrize("damage", ["missing", "unreadable", "wrong shape"])
def test_a_run_with_a_broken_account_list_stops_the_load(tmp_path, caplog,
                                                         damage):
    run = make_run(tmp_path, "20260102T200000Z")
    path = run / "accounts.json"
    if damage == "missing":
        path.unlink()
    elif damage == "unreadable":
        path.write_text("{not json")
    else:
        path.write_text(json.dumps({"results": []}))
    with caplog.at_level(logging.ERROR):
        assert _load(tmp_path) == 1
    assert "20260102T200000Z" in caplog.text and "Move that run dir" in caplog.text
    assert _db(tmp_path).execute("SELECT COUNT(*) FROM dump_runs").fetchone()[0] == 0


@pytest.mark.parametrize("victim", [f"{ACCOUNT}/orders.json",
                                    f"{ACCOUNT}/performance.json",
                                    "transfers.json"])
def test_an_unreadable_file_stops_the_load(tmp_path, caplog, victim):
    run = make_run(tmp_path, "20260102T200000Z")
    (run / victim).write_text("{not json")
    with caplog.at_level(logging.ERROR):
        assert _load(tmp_path) == 1
    # A file of the account is named under the account number masked.
    assert victim.replace(ACCOUNT, "…0001") in caplog.text
    assert ACCOUNT not in caplog.text
    db = _db(tmp_path)
    assert db.execute("SELECT COUNT(*) FROM dump_runs").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0


@pytest.mark.parametrize("victim, row", [
    (f"{ACCOUNT}/orders.json",
     {"account": f"https://api.robinhood.com/accounts/{OTHER}/"}),
    (f"{ACCOUNT}/orders.json", {"account_number": OTHER}),
    (f"{ACCOUNT}/positions.json", {"account_number": OTHER}),
], ids=["order-url", "order-number", "position-number"])
def test_another_accounts_rows_stop_the_load(tmp_path, caplog, victim, row):
    run = make_run(tmp_path, "20260102T200000Z")
    path = run / victim
    rows = json.loads(path.read_text())
    rows[0].update(row)
    path.write_text(json.dumps(rows))
    with caplog.at_level(logging.ERROR):
        assert _load(tmp_path) == 1
    assert "another account's rows" in caplog.text and ACCOUNT not in caplog.text
    assert _db(tmp_path).execute("SELECT COUNT(*) FROM dump_runs").fetchone()[0] == 0


def test_an_unreadable_pdf_stops_the_load(tmp_path, caplog):
    run = make_run(tmp_path, "20260102T200000Z", pdf=False)
    (run / ACCOUNT / "documents" / "2026-01-02_doc-1.pdf").mkdir()
    with caplog.at_level(logging.ERROR):
        assert _load(tmp_path) == 1
    assert "…0001/documents/2026-01-02_doc-1.pdf is unreadable" in caplog.text
    assert ACCOUNT not in caplog.text


def test_a_corrupt_run_manifest_stops_the_load(tmp_path, caplog):
    run = make_run(tmp_path, "20260102T200000Z")
    (run / "run.json").write_text("{not json")
    with caplog.at_level(logging.ERROR):
        assert _load(tmp_path) == 1
    assert "20260102T200000Z: run.json is missing or unreadable" in caplog.text
    assert _db(tmp_path).execute("SELECT COUNT(*) FROM dump_runs").fetchone()[0] == 0


def test_a_listing_object_holds_its_rows_under_documents(tmp_path):
    run = make_run(tmp_path, "20260102T200000Z")
    path = run / ACCOUNT / "documents" / "listing.json"
    path.write_text(json.dumps({"documents": json.loads(path.read_text()),
                                "listed": "2026-01-02"}))
    assert _load(tmp_path) == 0
    assert _db(tmp_path).execute(
        "SELECT edoc_id FROM document_listing").fetchone()[0] == "doc-1"


def test_a_dry_run_is_not_loaded(tmp_path):
    make_run(tmp_path, "20260102T200000Z", status="dry-run")
    assert _load(tmp_path) == 0
    assert _db(tmp_path).execute("SELECT COUNT(*) FROM dump_runs").fetchone()[0] == 0


# --- the statement pass ------------------------------------------------------

STATEMENT_PDF = b"%PDF-1.4 synthetic statement"


@pytest.fixture
def texts(monkeypatch):
    """The text each statement PDF extracts to, by its bytes, in place of
    pdftotext, or the error it raises; the call count per file name is
    kept under 'calls'."""
    by_bytes = {STATEMENT_PDF: statement()}
    calls: dict[str, int] = {}

    def layout_text(path, *, timeout=None):
        calls[Path(path).name] = calls.get(Path(path).name, 0) + 1
        found = by_bytes[Path(path).read_bytes()]
        if isinstance(found, Exception):
            raise found
        return found
    monkeypatch.setattr(pdftotext, "layout_text", layout_text)
    by_bytes["calls"] = calls
    return by_bytes


def _count(db, table: str) -> int:
    return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_a_statement_is_read_into_its_tables(tmp_path, texts):
    make_run(tmp_path, "20261201T200000Z",
             statements=[("stmt-1", STATEMENT_PDF)])
    assert _load(tmp_path) == 0
    db = _db(tmp_path)
    row = db.execute("SELECT * FROM statements").fetchone()
    assert (row["account_external_id"], row["period_start"],
            row["period_end"], row["total_securities"], row["cash_balance"],
            row["total_priced_portfolio"]) == (
        ACCOUNT, "2026-11-01", "2026-11-30", "800.00", "200.00", "1000.00")
    assert sorted(tuple(r) for r in db.execute(
        "SELECT section, label, first, second FROM statement_summary")) == [
        ("account", "Net Account Balance", None, "200.00"),
        ("account", "Portfolio Value", None, "1000.00"),
        ("account", "Total Securities", None, "800.00"),
        ("contributions", "Other", "1000.00", "1000.00"),
        ("income", "Dividends", "0.00", "0.00")]
    assert tuple(db.execute(
        "SELECT symbol, quantity, market_value FROM statement_holdings"
    ).fetchone()) == ("SPYM", "10", "800.00")
    assert [tuple(r) for r in db.execute(
        "SELECT section, line_no, transaction_code, date, debit, credit "
        "FROM statement_activity ORDER BY section, line_no")] == [
        ("activity", 1, "OCON", "2026-11-03", None, "1000.00"),
        ("activity", 2, "BUY", "2026-11-04", "800.00", None),
        ("pending_cash", 1, "CDIV", "2026-11-28", None, "1.00")]
    doc = db.execute("SELECT * FROM documents WHERE doc_kind = 'statement'"
                     ).fetchone()
    assert doc["filename"] == "2026-11-30_stmt-1.pdf"
    assert row["source_sha256"] == doc["sha256"]
    listed = db.execute("SELECT * FROM document_listing "
                        "WHERE edoc_category = 'statement'").fetchone()
    assert (listed["edoc_id"], listed["doc_date"]) == ("stmt-1", "2026-11-30")
    assert db.execute("SELECT row_count FROM document_derivations"
                      ).fetchone()[0] == 10


def test_a_statement_is_read_once_per_parser_generation(tmp_path, texts,
                                                         monkeypatch):
    make_run(tmp_path, "20261201T200000Z",
             statements=[("stmt-1", STATEMENT_PDF)])
    make_run(tmp_path, "20261202T200000Z",
             statements=[("stmt-1", STATEMENT_PDF)])
    assert _load(tmp_path) == 0
    assert _load(tmp_path) == 0
    assert texts["calls"] == {"2026-11-30_stmt-1.pdf": 1}
    monkeypatch.setattr(load, "STATEMENT_GENERATION", "moved")
    assert _load(tmp_path) == 0
    assert texts["calls"] == {"2026-11-30_stmt-1.pdf": 2}
    db = _db(tmp_path)
    assert (_count(db, "statements"), _count(db, "statement_activity")) == (
        1, 3)


@pytest.mark.parametrize("text, problem", [
    (statement(cash="$300.00"), "holdings, securities and cash: does not add "
                                "up"),
    (statement(last4="0009"), "the printed account number is not the "
                              "account's"),
    ("no statement here\n", "no statement read"),
])
def test_a_statement_that_fails_its_checks_keeps_nothing(tmp_path, texts,
                                                         caplog, text,
                                                         problem):
    texts[STATEMENT_PDF] = text
    make_run(tmp_path, "20261201T200000Z",
             statements=[("stmt-1", STATEMENT_PDF)])
    with caplog.at_level(logging.WARNING):
        assert _load(tmp_path) == 0
    assert problem in caplog.text and ACCOUNT not in caplog.text
    db = _db(tmp_path)
    for table in load._STATEMENT_TABLES:
        assert _count(db, table) == 0, table
    assert db.execute("SELECT row_count FROM document_derivations"
                      ).fetchone()[0] == 0


def test_a_second_copy_of_a_period_keeps_the_first(tmp_path, texts, caplog):
    other = b"%PDF-1.4 synthetic statement, rendered again"
    # A month that read whole, with nothing bought.
    texts[other] = statement(closing=("$1,000.00", "$0.00", "$1,000.00"),
                             holdings=(), total_securities="$0.00",
                             cash="$1,000.00", activity=(CONTRIBUTION,),
                             activity_totals=("$0.00", "$1,000.00"))
    make_run(tmp_path, "20261201T200000Z",
             statements=[("stmt-1", STATEMENT_PDF)])
    make_run(tmp_path, "20261202T200000Z", statements=[("stmt-1", other)])
    with caplog.at_level(logging.WARNING):
        assert _load(tmp_path) == 0
    assert "another copy states other totals" in caplog.text
    db = _db(tmp_path)
    assert db.execute("SELECT cash_balance FROM statements").fetchone()[0] \
        == "200.00"
    assert _count(db, "statement_activity") == 3


def test_a_copy_with_the_same_totals_writes_nothing(tmp_path, texts, caplog):
    again = b"%PDF-1.4 synthetic statement, rendered again"
    texts[again] = statement()
    make_run(tmp_path, "20261201T200000Z",
             statements=[("stmt-1", STATEMENT_PDF)])
    make_run(tmp_path, "20261202T200000Z", statements=[("stmt-1", again)])
    with caplog.at_level(logging.WARNING):
        assert _load(tmp_path) == 0
    assert "statement" not in caplog.text
    db = _db(tmp_path)
    assert (_count(db, "statements"), _count(db, "statement_activity")) == (
        1, 3)
    assert [r[0] for r in db.execute(
        "SELECT row_count FROM document_derivations ORDER BY 1")] == [0, 10]


def test_a_pdf_pdftotext_cannot_read_is_recorded_with_no_row(tmp_path, texts,
                                                            caplog):
    texts[STATEMENT_PDF] = pdftotext.ExtractionError("pdftotext exited 1: x")
    make_run(tmp_path, "20261201T200000Z",
             statements=[("stmt-1", STATEMENT_PDF)])
    with caplog.at_level(logging.WARNING):
        assert _load(tmp_path) == 0
        assert _load(tmp_path) == 0
    # One warning, from the one load that read it.
    assert [r.getMessage() for r in caplog.records] == [
        "statement …0001 2026-11-30_stmt-1.pdf: pdftotext exited 1: x; "
        "nothing kept"]
    db = _db(tmp_path)
    assert _count(db, "statements") == 0
    assert db.execute("SELECT row_count FROM document_derivations"
                      ).fetchone()[0] == 0


@pytest.mark.parametrize("failure", ["gone", "timed out"])
def test_a_pdf_not_read_again_keeps_its_rows(tmp_path, texts, monkeypatch,
                                             caplog, failure):
    # A new parser generation reads the statement again. Without its text
    # the rows of the generation before stay, and the next load reads it.
    run = make_run(tmp_path, "20261201T200000Z",
                   statements=[("stmt-1", STATEMENT_PDF)])
    assert _load(tmp_path) == 0
    monkeypatch.setattr(load, "STATEMENT_GENERATION", "moved")
    pdf = run / ACCOUNT / "statements" / "2026-11-30_stmt-1.pdf"
    if failure == "gone":
        pdf.unlink()
    else:
        timeout = pdftotext.ExtractionError("pdftotext timed out after 60s")
        timeout.__cause__ = subprocess.TimeoutExpired("pdftotext", 60)
        texts[STATEMENT_PDF] = timeout
    with caplog.at_level(logging.WARNING):
        assert _load(tmp_path) == 0
    (warning,) = [r.getMessage() for r in caplog.records]
    assert ("not in bronze" if failure == "gone" else "timed out") in warning

    def state() -> tuple:
        db = _db(tmp_path)
        return (*(_count(db, t) for t in load._STATEMENT_TABLES), db.execute(
            "SELECT generation = 'moved' FROM document_derivations"
        ).fetchone()[0])
    assert state() == (1, 5, 1, 3, 0)
    pdf.write_bytes(STATEMENT_PDF)
    texts[STATEMENT_PDF] = statement(activity=(CONTRIBUTION, BUY, ("Shares",)))
    assert _load(tmp_path) == 0
    assert state() == (1, 5, 1, 3, 1)


def test_a_missing_pdftotext_stops_the_load(tmp_path, monkeypatch, caplog):
    def missing(path, *, timeout=None):
        raise pdftotext.ToolMissing("pdftotext (poppler-utils) cannot be run")
    monkeypatch.setattr(pdftotext, "layout_text", missing)
    make_run(tmp_path, "20261201T200000Z",
             statements=[("stmt-1", STATEMENT_PDF)])
    with caplog.at_level(logging.ERROR):
        assert _load(tmp_path) != 0
    assert "install poppler-utils" in caplog.text
    assert _count(_db(tmp_path), "document_derivations") == 0
