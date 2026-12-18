"""
Unit tests for the loader's cash-flow ledger (migration 0003).

Covers the inception-to-date statement parsing, the per-period differencing,
the cap-table cash-flow synthesis (exercises + exit), and the fund ledger:
notices, the pre-coverage residue, a supplied file that itemizes it, and a
login with two funds, each reading only its own documents.
In-memory SQLite + a tmp_path bronze edir. Synthetic data only — no real
holdings or figures.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import captable
import common
import fund_documents
import load
from collectorkit import pdftotext, silver
from conftest import MIGRATIONS_DIR, docs_dir, load_one


# ---- statement inception-to-date parsing -----------------------------------

def test_statement_flows_takes_inception_to_date_not_receivable():
    # Three columns (period / YTD / inception); '—' placeholders mis-align the
    # period columns, so the LAST amount (inception-to-date) is the reliable
    # one. The balance-sheet "receivable" line must be ignored.
    text = (
        "Statement of changes in investor's capital\n"
        "                    Statement period   Year to date   Inception to date\n"
        "Capital contributions receivable                            99,999\n"
        "Capital contributions          —              —            100,000\n"
        "Capital distributions          —          (2,500)           (2,500)\n")
    assert fund_documents._statement_flows_from_text(text) == (100000.0, 2500.0)


def test_statement_flows_absent_lines():
    assert fund_documents._statement_flows_from_text("nothing relevant here") == (None, None)


def test_statement_nav_row_carries_contributed_capital(migrated, tmp_path, monkeypatch):
    # A statement-sourced fund_metrics row states the inception-to-date
    # capital contributed beside the NAV, so it has a book value too.
    docs = docs_dir(tmp_path, [
        _STMT_ROW,
        {"id": "s2", "document_type": "Capital account statement",
         "document_date": "03/31/2099", "fund_id": "42"},
    ])
    monkeypatch.setattr(fund_documents, "_pdf_text", lambda pdf: {
        "s1": "Capital contributions   51,374   51,374   103,861\n"
              "Ending balance   $   121,947   $   121,947   $   121,947\n",
        "s2": "Ending balance   $   89,513   $   89,513   $   89,513\n",
    }[pdf.stem.removeprefix("doc_")])
    assert fund_documents.load_statement_nav(migrated, docs, 42) == 2
    rows = migrated.execute(
        "SELECT net_asset_value, capital_contributed, "
        "json_extract(payload, '$.capital_contributed') FROM fund_metrics "
        "WHERE entity_external_id = 42 ORDER BY snapshot_at").fetchall()
    assert rows == [("121947", "103861.00", "103861.00"), ("89513", None, None)]


# ---- per-period differencing of inception-to-date --------------------------

def test_period_deltas_difference_and_sort():
    # Out of order on input; sorted by date. ITD jumps 100k->150k->200k become
    # per-period calls (the first lumps anything earlier); dist 0->2,500 once.
    stmts = [
        ("12/31/2025", "d4", 200000.0, 2500.0),
        ("09/30/2023", "d1", 100000.0, None),
        ("12/31/2024", "d2", 150000.0, None),
        ("03/31/2025", "d3", 150000.0, 2500.0),
    ]
    assert fund_documents._period_deltas(stmts) == [
        ("d1", "09/30/2023", "capital_call", 100000.0),
        ("d2", "12/31/2024", "capital_call", 50000.0),
        ("d3", "03/31/2025", "distribution", 2500.0),
        ("d4", "12/31/2025", "capital_call", 50000.0),
    ]


def test_period_deltas_skip_flat_and_none():
    stmts = [("01/01/2024", "a", 100.0, None),
             ("04/01/2024", "b", 100.0, None),   # flat -> no jump
             ("07/01/2024", "c", None, None)]     # missing -> nothing
    assert fund_documents._period_deltas(stmts) == [("a", "01/01/2024", "capital_call", 100.0)]


# ---- cap-table cash flows (exercises + exit) -------------------------------

def _captable_edir(tmp_path: Path, canceled: str | None = None) -> Path:
    edir = tmp_path / "entities" / "corp_7"
    (edir / "vesting").mkdir(parents=True)
    (edir / "shares.json").write_text(json.dumps({"rows": [
        {"id": 1, "quantity": 1000, "cost": 500.0, "issue_date": "01/01/2023"},
        {"id": 2, "quantity": 500, "cost": 1000.0, "issue_date": "06/01/2024"},
    ]}))
    if canceled:
        (edir / "vesting" / "grant_1.json").write_text(
            json.dumps({"canceled_date": canceled}))
    return edir


def test_captable_exercises_one_per_cert(migrated, tmp_path):
    n = captable._captable_cash_flows(migrated, 7, _captable_edir(tmp_path),
                                  1_700_000_000, tmp_path)
    assert n == 2  # one exercise per share cert; no exit (live holding)
    rows = migrated.execute(
        "SELECT kind, flow_date, amount, shares, price_per_share "
        "FROM cash_flows ORDER BY flow_date").fetchall()
    assert rows == [
        ("exercise", "01/01/2023", 500.0, 1000.0, 0.5),   # price = cost / qty
        ("exercise", "06/01/2024", 1000.0, 500.0, 2.0),
    ]


def test_captable_exit_zero_proceeds(migrated, tmp_path):
    captable._captable_cash_flows(
        migrated, 7, _captable_edir(tmp_path, canceled="03/03/2099"),
        1_700_000_000, tmp_path)
    # $0 recorded proceeds (Carta purges the payout); total held shares; the
    # gold adapter then omits the $0 withdrawal leg.
    assert migrated.execute(
        "SELECT kind, flow_date, amount, shares FROM cash_flows WHERE kind='exit'"
    ).fetchone() == ("exit", "03/03/2099", 0.0, 1500.0)


def test_captable_convertible_purchase(migrated, tmp_path):
    # A SAFE / convertible note is a cash purchase (no shares), emitted as one
    # `convertible_purchase` event = deposit+buy in gold, at its principal.
    edir = _captable_edir(tmp_path)  # 2 share certs -> 2 exercises
    (edir / "convertibles.json").write_text(json.dumps({"rows": [
        {"id": 9, "cost": 100000.0, "issue_date": "06/30/2026", "quantity": 0},
    ]}))
    n = captable._captable_cash_flows(migrated, 7, edir, 1_700_000_000, tmp_path)
    assert n == 3  # 2 exercises + 1 convertible_purchase
    assert migrated.execute(
        "SELECT kind, flow_date, amount, shares, price_per_share, description "
        "FROM cash_flows WHERE kind='convertible_purchase'").fetchone() == (
        "convertible_purchase", "06/30/2026", 100000.0, None, None,
        "SAFE / convertible purchase")


# ---- side-loaded transactions (the final sale + withdrawals) ----------------

def test_read_transactions_csv(tmp_path):
    p = tmp_path / "7-transactions.csv"
    p.write_text("# date,kind,amount,shares,description\n"
                 "2099-03-03,sell,7000.00,1500,sale of all shares\n"
                 "2099-03-03,withdrawal,6000.00,,to bank\n"
                 "2099-03-03,withdrawal,1000.00,,to second bank\n")
    rows = common._read_transactions_csv(p)
    assert rows == [
        {"flow_date": "2099-03-03", "kind": "sell", "amount": 7000.0,
         "shares": 1500.0, "description": "sale of all shares"},
        {"flow_date": "2099-03-03", "kind": "withdrawal", "amount": 6000.0,
         "shares": None, "description": "to bank"},
        {"flow_date": "2099-03-03", "kind": "withdrawal", "amount": 1000.0,
         "shares": None, "description": "to second bank"},
    ]


def test_captable_side_loaded_exit_replaces_auto_exit(migrated, tmp_path):
    # A pre-existing auto $0 exit from an earlier load must be cleared when the
    # side-loaded legs now apply (INSERT OR REPLACE alone would leave it).
    migrated.execute(
        "INSERT INTO cash_flows(cash_flow_external_id, entity_external_id, "
        "snapshot_at, kind, currency, payload) VALUES "
        "('exit:7', 7, 1, 'exit', 'USD', '{}')")
    edir = _captable_edir(tmp_path, canceled="03/03/2099")
    (tmp_path / "7-transactions.csv").write_text(
        "2099-03-03,sell,7000.00,1500,sale\n"
        "2099-03-03,withdrawal,6000.00,,bank\n"
        "2099-03-03,withdrawal,1000.00,,second bank\n")
    captable._captable_cash_flows(migrated, 7, edir, 1_700_000_000, tmp_path)

    # No 'exit' row survives; the explicit legs are present and net to 0.
    assert migrated.execute("SELECT COUNT(*) FROM cash_flows WHERE kind='exit'").fetchone()[0] == 0
    legs = migrated.execute(
        "SELECT kind, amount, shares FROM cash_flows "
        "WHERE kind IN ('sell','withdrawal') ORDER BY amount DESC").fetchall()
    assert legs == [("sell", 7000.0, 1500.0),
                    ("withdrawal", 6000.0, None),
                    ("withdrawal", 1000.0, None)]


def test_a_shortened_side_load_drops_the_rows_it_no_longer_holds(migrated,
                                                                tmp_path):
    edir = _captable_edir(tmp_path, canceled="03/03/2099")
    path = tmp_path / "7-transactions.csv"
    path.write_text("2099-03-03,sell,7000.00,1500,sale\n"
                    "2099-03-03,withdrawal,6000.00,,bank\n"
                    "2099-03-03,withdrawal,1000.00,,second bank\n")
    captable._captable_cash_flows(migrated, 7, edir, 1_700_000_000, tmp_path)
    path.write_text("2099-03-03,sell,7000.00,1500,sale\n"
                    "2099-03-03,withdrawal,7000.00,,bank\n")
    captable._captable_cash_flows(migrated, 7, edir, 1_700_000_100, tmp_path)
    legs = migrated.execute(
        "SELECT cash_flow_external_id, kind, amount FROM cash_flows "
        "WHERE cash_flow_external_id LIKE 'tx:%' ORDER BY 1").fetchall()
    assert legs == [("tx:7:0", "sell", 7000.0), ("tx:7:1", "withdrawal", 7000.0)]


def test_a_supplied_line_that_cannot_be_read_is_told(tmp_path, caplog):
    p = tmp_path / "7-transactions.csv"
    p.write_text("# date,kind,amount\n"
                 "2099-03-03,sell,7000.00,1500,sale\n"
                 "2099-03-03\n"
                 ",withdrawal,10.00\n")
    with caplog.at_level("WARNING", logger="carta.load"):
        rows = common._read_transactions_csv(p)
    assert [r["kind"] for r in rows] == ["sell"]
    assert [r.getMessage() for r in caplog.records] == [
        "7-transactions.csv: line 3 has no date, kind and amount; skipped",
        "7-transactions.csv: line 4 has no date, kind and amount; skipped"]


# ============================================================
# capital-call / distribution notices
# ============================================================

_CALL_NOTICE = """
Example Fund I L.P.
Capital Call Notice

Initiated by                                          Example Fund I L.P.
Date of notice                                                May 20, 2098
Due date                                                     June 15, 2098

Capital Call details
Contribution                                                    $61,250.00
Amount due to fund                                              $61,250.00

Commitment summary
Commitment                                                     $625,000.00
Called capital (post call)                                     $217,500.00
Remaining uncalled of commitment (post call)                   $407,500.00
"""

_DIST_NOTICE = """
Example Fund I L.P.
Distribution Notice

Date of notice                                             January 15, 2099
Distribution date                                          January 15, 2099

Distribution details
Distribution                                                     $1,234.56
Amount due to investor                                           $1,234.56

Commitment summary
Commitment                                                     $625,000.00
Distributed capital to date (post distribution)                  $1,234.56
"""


def test_a_call_notice_yields_its_due_date_and_amount():
    # The point of reading notices at all: a statement can only place a call
    # in the period it fell in, so every call lands at the period end that
    # follows it. The notice states the day the money was due.
    got = fund_documents.parse_notice_text(_CALL_NOTICE)
    assert got["kind"] == "capital_call"
    assert got["date"] == "06/15/2098"       # due date, not the notice date
    assert got["issued"] == "05/20/2098"     # kept for dating the residue
    assert got["amount"] == 61250.0
    assert got["cumulative"] == 217500.0


def test_a_distribution_notice_reads_its_own_labels():
    got = fund_documents.parse_notice_text(_DIST_NOTICE)
    assert got["kind"] == "distribution"
    assert got["date"] == "01/15/2099"
    assert got["amount"] == 1234.56          # to the cent; the statement rounds
    assert got["cumulative"] == 1234.56


def test_the_amount_label_does_not_read_the_line_below_it():
    # "Distribution" must not match "Distribution date", and the
    # "Amount due to ..." restatement under it is not the figure.
    got = fund_documents.parse_notice_text(_DIST_NOTICE.replace("$1,234.56", "$1.00", 1))
    assert got["amount"] == 1.00


def test_a_document_that_is_neither_notice_is_skipped():
    assert fund_documents.parse_notice_text("Capital Account Statement\nEnding balance $10") is None


def test_the_residue_is_what_the_earliest_notice_says_preceded_it():
    # Called capital post-call, less this call, is everything called before
    # Carta shared anything — stated by the fund, not derived.
    notice = fund_documents.parse_notice_text(_CALL_NOTICE)
    assert fund_documents._residue_from_cumulative(notice) == 156250.0
    assert fund_documents._residue_from_cumulative({"amount": 1.0, "cumulative": None}) is None


# ============================================================
# the fund ledger: notices reconciled against statements
# ============================================================

def _stub_parsers(monkeypatch, statements: dict, notices: dict):
    """Keyed by document id: `statements` yields (contributions, distributions)
    inception-to-date, `notices` yields a parsed notice."""
    monkeypatch.setattr(fund_documents, "_parse_statement_flows",
                        lambda pdf: statements[pdf.stem.removeprefix("doc_")])
    monkeypatch.setattr(fund_documents, "_parse_notice",
                        lambda pdf: notices.get(pdf.stem.removeprefix("doc_")))


def _ledger(conn) -> list[tuple]:
    return conn.execute(
        "SELECT cash_flow_external_id, kind, flow_date, amount FROM cash_flows "
        "ORDER BY kind, cash_flow_external_id").fetchall()


_STMT_ROW = {"id": "s1", "document_type": "Capital account statement",
             "document_date": "12/31/2098", "fund_id": "42"}
_CALL_A = {"id": "n1", "document_type": "Capital call notice", "fund_id": "42"}
_CALL_B = {"id": "n2", "document_type": "Capital call notice", "fund_id": "42"}


def _two_call_notices() -> dict:
    """The `_CALL_NOTICE` fixture above, already parsed, plus a second call
    three months later: 61250 + 93750 noticed, and 156250 the earliest one
    says preceded it."""
    return {
        "n1": {"kind": "capital_call", "date": "06/15/2098",
               "issued": "05/20/2098", "amount": 61250.0, "cumulative": 217500.0},
        "n2": {"kind": "capital_call", "date": "09/16/2098",
               "issued": "08/20/2098", "amount": 93750.0, "cumulative": 311250.0},
    }


def test_fund_notices_win_and_the_remainder_is_one_residue_row(migrated, tmp_path,
                                                               monkeypatch):
    # Per kind, the better source wins: calls come from the notices, which
    # state the day the money was due, while the statements' inception-to-date
    # total is only reconciled against them. What the notices do not account
    # for is ONE residue row — everything called before Carta shared anything
    # — dated at the earliest notice's issue date, the last day it is known to
    # have been called. Distributions have no notices here, so they fall back
    # to statement differencing and keep the period-end date that implies.
    docs = docs_dir(tmp_path, [_STMT_ROW, _CALL_A, _CALL_B])
    _stub_parsers(monkeypatch, {"s1": (281250.0, 46250.0)}, _two_call_notices())

    assert fund_documents._fund_cash_flows(migrated, 42, docs, 1_700_000_000, tmp_path) == 4
    assert _ledger(migrated) == [
        ("call:42:notice:n1", "capital_call", "06/15/2098", 61250.0),
        ("call:42:notice:n2", "capital_call", "09/16/2098", 93750.0),
        # the fund's own figure (called post-call less the call), not the
        # 126250 the statements imply, and dated at the notice's issue date
        ("call:42:pre:n1", "capital_call", "05/20/2098", 156250.0),
        ("dist:42:s1", "distribution", "12/31/2098", 46250.0),
    ]
    desc = migrated.execute(
        "SELECT description FROM cash_flows WHERE cash_flow_external_id = "
        "'call:42:pre:n1'").fetchone()[0]
    assert "not itemized" in desc


def test_fund_falls_back_to_statement_differencing_without_notices(migrated,
                                                                   tmp_path,
                                                                   monkeypatch):
    # No notices at all: the statements are all there is, and each positive
    # jump in the inception-to-date figure becomes one flow at the period end.
    rows = [_STMT_ROW, {"id": "s2", "document_type": "Capital account statement",
                        "document_date": "12/31/2099", "fund_id": "42"}]
    docs = docs_dir(tmp_path, rows)
    _stub_parsers(monkeypatch,
                  {"s1": (281250.0, 0.0), "s2": (358750.0, 46250.0)}, {})

    assert fund_documents._fund_cash_flows(migrated, 42, docs, 1_700_000_000, tmp_path) == 3
    assert _ledger(migrated) == [
        ("call:42:s1", "capital_call", "12/31/2098", 281250.0),
        ("call:42:s2", "capital_call", "12/31/2099", 77500.0),
        ("dist:42:s2", "distribution", "12/31/2099", 46250.0),
    ]


def test_fund_ledger_is_rebuilt_not_accumulated(migrated, tmp_path, monkeypatch):
    # An earlier run whose notice copies were unreadable emitted
    # statement-differenced calls under different ids. Left to accumulate,
    # both shapes survive and the fund's called capital doubles — so the run
    # clears its own two kinds first, and only those.
    migrated.execute(
        "INSERT INTO cash_flows(cash_flow_external_id, entity_external_id, "
        "snapshot_at, kind, currency, payload) VALUES "
        "('call:42:s1', 42, 1, 'capital_call', 'USD', '{}'), "
        "('exercise:42:c1', 42, 1, 'exercise', 'USD', '{}')")
    docs = docs_dir(tmp_path, [_STMT_ROW, _CALL_A, _CALL_B])
    _stub_parsers(monkeypatch, {"s1": (281250.0, 0.0)}, _two_call_notices())

    fund_documents._fund_cash_flows(migrated, 42, docs, 1_700_000_000, tmp_path)
    ids = [r[0] for r in _ledger(migrated)]
    assert "call:42:s1" not in ids                 # the superseded shape is gone
    assert "exercise:42:c1" in ids                 # another kind is untouched
    assert ids.count("call:42:pre:n1") == 1


def test_a_run_without_a_document_index_leaves_the_fund_ledger(migrated,
                                                               tmp_path):
    # `download --no-documents`, or a run whose index could not be read.
    migrated.execute(
        "INSERT INTO cash_flows(cash_flow_external_id, entity_external_id, "
        "snapshot_at, kind, currency, payload) VALUES "
        "('call:42:notice:n1', 42, 1, 'capital_call', 'USD', '{}')")
    docs = tmp_path / "documents"
    docs.mkdir()
    assert fund_documents._fund_cash_flows(migrated, 42, docs, 2, tmp_path) == 0
    assert [r[0] for r in _ledger(migrated)] == ["call:42:notice:n1"]


def test_fund_warns_when_the_two_sources_leave_capital_unaccounted(
        migrated, tmp_path, monkeypatch, caplog):
    # The notice's own running total wins over the differenced figure. Below
    # it is the ordinary case of a notice issued since the last statement, and
    # says nothing; above it means called capital neither source accounts for.
    docs = docs_dir(tmp_path, [_STMT_ROW, _CALL_A, _CALL_B])
    _stub_parsers(monkeypatch, {"s1": (406250.0, 0.0)}, _two_call_notices())

    with caplog.at_level("WARNING"):
        fund_documents._fund_cash_flows(migrated, 42, docs, 1_700_000_000, tmp_path)
    assert "accounted for by neither" in caplog.text
    residue = migrated.execute(
        "SELECT amount FROM cash_flows WHERE cash_flow_external_id = "
        "'call:42:pre:n1'").fetchone()[0]
    assert residue == 156250.0                     # the fund's figure, not 251250


# ============================================================
# a supplied file itemizes the lump before Carta's coverage
# ============================================================

def _supplied(tmp_path: Path, *rows: str) -> None:
    """The fund's supplied `<eid>-transactions.csv` in the bronze root."""
    (tmp_path / "42-transactions.csv").write_text(
        "# calls made before the platform's coverage\n" + "\n".join(rows) + "\n")


def test_supplied_calls_itemize_the_residue_before_the_earliest_notice(
        migrated, tmp_path, monkeypatch):
    # The earliest notice says 156250 was called before it and dates none of
    # it. The holder's own records do: each supplied call lands at its own
    # date, and a residue fully accounted for leaves no row behind.
    docs = docs_dir(tmp_path, [_STMT_ROW, _CALL_A, _CALL_B])
    _stub_parsers(monkeypatch, {"s1": (281250.0, 0.0)}, _two_call_notices())
    _supplied(tmp_path,
              "2097-03-01,capital_call,90000,,first call",
              "2097-11-15,capital_call,66250,,")

    assert fund_documents._fund_cash_flows(migrated, 42, docs, 1_700_000_000, tmp_path) == 4
    assert _ledger(migrated) == [
        ("call:42:notice:n1", "capital_call", "06/15/2098", 61250.0),
        ("call:42:notice:n2", "capital_call", "09/16/2098", 93750.0),
        ("call:42:supplied:0", "capital_call", "2097-03-01", 90000.0),
        ("call:42:supplied:1", "capital_call", "2097-11-15", 66250.0),
    ]
    descs = dict(migrated.execute(
        "SELECT cash_flow_external_id, description FROM cash_flows").fetchall())
    assert descs["call:42:supplied:0"] == "first call"
    assert descs["call:42:supplied:1"] == "fund capital call"


def test_the_residue_keeps_what_the_supplied_calls_leave(migrated, tmp_path,
                                                         monkeypatch):
    docs = docs_dir(tmp_path, [_STMT_ROW, _CALL_A, _CALL_B])
    _stub_parsers(monkeypatch, {"s1": (281250.0, 0.0)}, _two_call_notices())
    _supplied(tmp_path, "2097-03-01,capital_call,90000,,")

    fund_documents._fund_cash_flows(migrated, 42, docs, 1_700_000_000, tmp_path)
    ledger = {r[0]: r[3] for r in _ledger(migrated)}
    assert ledger["call:42:supplied:0"] == 90000.0
    assert ledger["call:42:pre:n1"] == 66250.0


def test_a_supplied_call_after_the_lump_is_not_part_of_it(migrated, tmp_path,
                                                          monkeypatch, caplog):
    # The lump is everything before the earliest notice; a later call is the
    # notices' to state, and counting it would double what they already do.
    docs = docs_dir(tmp_path, [_STMT_ROW, _CALL_A, _CALL_B])
    _stub_parsers(monkeypatch, {"s1": (281250.0, 0.0)}, _two_call_notices())
    _supplied(tmp_path, "2098-07-01,capital_call,40000,,")

    with caplog.at_level("WARNING"):
        fund_documents._fund_cash_flows(migrated, 42, docs, 1_700_000_000, tmp_path)
    assert "not dated on or before" in caplog.text
    ledger = {r[0]: r[3] for r in _ledger(migrated)}
    assert "call:42:supplied:0" not in ledger
    assert ledger["call:42:pre:n1"] == 156250.0


def test_supplied_calls_beyond_the_lump_are_kept_and_the_excess_logged(
        migrated, tmp_path, monkeypatch, caplog):
    # The supplied rows are dated and the lump is not, so they stand; the
    # fund's own figure is what says something is off, and the log says so.
    docs = docs_dir(tmp_path, [_STMT_ROW, _CALL_A, _CALL_B])
    _stub_parsers(monkeypatch, {"s1": (281250.0, 0.0)}, _two_call_notices())
    _supplied(tmp_path, "2097-03-01,capital_call,210000,,")

    with caplog.at_level("WARNING"):
        fund_documents._fund_cash_flows(migrated, 42, docs, 1_700_000_000, tmp_path)
    assert "exceed what the fund reports" in caplog.text
    ledger = {r[0]: r[3] for r in _ledger(migrated)}
    assert ledger["call:42:supplied:0"] == 210000.0
    assert "call:42:pre:n1" not in ledger


def test_supplied_calls_itemize_the_first_statement_without_notices(
        migrated, tmp_path, monkeypatch):
    # Without notices the first statement's inception-to-date figure is the
    # lump; later statements' deltas are per period and stay as they are.
    rows = [_STMT_ROW, {"id": "s2", "document_type": "Capital account statement",
                        "document_date": "12/31/2099", "fund_id": "42"}]
    docs = docs_dir(tmp_path, rows)
    _stub_parsers(monkeypatch,
                  {"s1": (281250.0, 0.0), "s2": (358750.0, 0.0)}, {})
    _supplied(tmp_path, "2097-03-01,capital_call,210000,,")

    fund_documents._fund_cash_flows(migrated, 42, docs, 1_700_000_000, tmp_path)
    assert _ledger(migrated) == [
        ("call:42:s1", "capital_call", "12/31/2098", 71250.0),
        ("call:42:s2", "capital_call", "12/31/2099", 77500.0),
        ("call:42:supplied:0", "capital_call", "2097-03-01", 210000.0),
    ]


def test_a_fund_ignores_a_supplied_row_it_cannot_pair(migrated, tmp_path,
                                                      monkeypatch, caplog):
    # A fund's ledger holds calls and distributions; a company's kinds in its
    # file would reach gold as unpaired legs.
    docs = docs_dir(tmp_path, [_STMT_ROW, _CALL_A, _CALL_B])
    _stub_parsers(monkeypatch, {"s1": (281250.0, 0.0)}, _two_call_notices())
    _supplied(tmp_path, "2097-03-01,deposit,90000,,")

    with caplog.at_level("WARNING"):
        fund_documents._fund_cash_flows(migrated, 42, docs, 1_700_000_000, tmp_path)
    assert "not a capital_call or distribution with an amount" in caplog.text
    assert not [r for r in _ledger(migrated) if ":supplied:" in r[0]]


# ============================================================
# a login with two funds
# ============================================================

def _statement(contributed: str, ending: str) -> str:
    return (f"Capital contributions        —        —        {contributed}\n"
            f"Ending balance   $   {ending}   $   {ending}   $   {ending}\n")


def _two_fund_run(root: Path) -> Path:
    """One bronze run of a login that is a partner in funds 42 and 43. The
    index holds both funds' documents, each naming its fund, and one
    statement of a fund the run has no entity for."""
    run = root / "20990201T000000Z"
    for eid in (42, 43):
        edir = run / "entities" / f"fund_{eid}"
        edir.mkdir(parents=True)
        (edir / "meta.json").write_text(json.dumps(
            {"corporation_id": eid, "is_fund_investment": True}))
    rows = [
        {"id": "s1", "document_type": "Capital account statements",
         "document_date": "12/31/2098", "fund_id": "42"},
        {"id": "n1", "document_type": "Capital calls", "fund_id": "42"},
        {"id": "t1", "document_type": "Capital account statements",
         "document_date": "12/31/2098", "fund_id": "43"},
        {"id": "d1", "document_type": "Distributions", "fund_id": "43"},
        {"id": "u1", "document_type": "Capital account statements",
         "document_date": "12/31/2098", "fund_id": "44"},
    ]
    docs_dir(run, rows)
    (run / "run.json").write_text(json.dumps(
        {"status": "complete", "individual_id": "ind-1"}))
    return run


def test_each_fund_reads_only_its_own_documents(tmp_path, monkeypatch, caplog):
    # Both funds state a statement at the same date. Each fund's NAV row and
    # ledger come from the documents whose index row names it; a statement
    # of a fund with no entity in the run is read by neither, and logged.
    texts = {"s1": _statement("217,500", "224,931"), "n1": _CALL_NOTICE,
             "t1": _statement("95,380", "101,742"), "d1": _DIST_NOTICE,
             "u1": _statement("70,113", "73,309")}
    monkeypatch.setattr(fund_documents, "_pdf_text",
                        lambda pdf: texts[pdf.stem.removeprefix("doc_")])
    conn = silver.open_db(tmp_path / "carta.db")
    silver.apply_migrations(conn, MIGRATIONS_DIR)

    with caplog.at_level("WARNING"):
        assert load_one(conn, _two_fund_run(tmp_path))

    assert [tuple(r) for r in conn.execute(
        "SELECT entity_external_id, net_asset_value, capital_contributed "
        "FROM fund_metrics WHERE snapshot_at = ? ORDER BY 1",
        (common._date_ts("12/31/2098"),))] == [
            (42, "224931", "217500.00"), (43, "101742", "95380.00")]
    assert [tuple(r) for r in _ledger(conn)] == [
        ("call:42:notice:n1", "capital_call", "06/15/2098", 61250.0),
        ("call:42:pre:n1", "capital_call", "05/20/2098", 156250.0),
        ("call:43:t1", "capital_call", "12/31/2098", 95380.0),
        ("dist:43:notice:d1", "distribution", "01/15/2099", 1234.56),
    ]
    assert [m for m in caplog.messages if "belongs to no fund entity" in m] == [
        "document u1 (Capital account statements) belongs to no fund entity "
        "of this run; not read"]
    conn.close()


def test_each_document_is_extracted_once(tmp_path, monkeypatch):
    # A statement feeds both its NAV row and the fund ledger, and a later
    # run holds the same bytes again: pdftotext reads each document once,
    # in the first load.
    texts = {"s1": _statement("217,500", "224,931"), "n1": _CALL_NOTICE}
    calls = []

    def layout_text(pdf, timeout=None):
        calls.append(Path(pdf).name)
        return texts[Path(pdf).stem.removeprefix("doc_")]

    monkeypatch.setattr(pdftotext, "layout_text", layout_text)
    bronze, db = tmp_path / "bronze", tmp_path / "carta.db"
    argv = ["--bronze-dir", str(bronze), "--silver-db", str(db)]
    for name in ("20990201T000000Z", "20990301T000000Z"):
        run = bronze / name
        edir = run / "entities" / "fund_42"
        edir.mkdir(parents=True)
        (edir / "meta.json").write_text(json.dumps(
            {"corporation_id": 42, "is_fund_investment": True}))
        docs_dir(run, [
            {"id": "s1", "document_type": "Capital account statements",
             "document_date": "12/31/2098", "fund_id": "42"},
            {"id": "n1", "document_type": "Capital calls", "fund_id": "42"}])
        (run / "run.json").write_text(json.dumps(
            {"status": "complete", "individual_id": "ind-1"}))
        assert load.main(argv) == 0
    assert calls == ["doc_s1.pdf", "doc_n1.pdf"]


def test_a_statement_that_cannot_be_extracted_is_skipped(tmp_path,
                                                         monkeypatch, caplog):
    # Fund 42's statement gives neither a NAV row nor statement-differenced
    # flows; fund 43 loads as before.
    texts = {"n1": _CALL_NOTICE, "t1": _statement("95,380", "101,742"),
             "d1": _DIST_NOTICE, "u1": _statement("70,113", "73,309")}

    def layout_text(pdf, timeout=None):
        doc = Path(pdf).stem.removeprefix("doc_")
        if doc not in texts:
            raise pdftotext.ExtractionError("pdftotext exited 1: damaged")
        return texts[doc]

    monkeypatch.setattr(pdftotext, "layout_text", layout_text)
    conn = silver.open_db(tmp_path / "carta.db")
    silver.apply_migrations(conn, MIGRATIONS_DIR)
    with caplog.at_level("WARNING"):
        assert load_one(conn, _two_fund_run(tmp_path))

    assert [tuple(r) for r in conn.execute(
        "SELECT entity_external_id FROM fund_metrics WHERE snapshot_at = ?",
        (common._date_ts("12/31/2098"),))] == [(43,)]
    assert not [r for r in _ledger(conn) if r[0] == "call:42:s1"]
    assert ("call:43:t1", "capital_call", "12/31/2098", 95380.0) in [
        tuple(r) for r in _ledger(conn)]
    assert any("pdftotext failed on doc_s1.pdf" in m for m in caplog.messages)
    conn.close()


def test_a_file_that_is_not_a_pdf_reads_as_not_downloaded(tmp_path,
                                                          monkeypatch, caplog):
    # Fund 42's statement and notice files hold document_url's JSON envelope.
    # Neither is indexed or parsed, and the run says so once. A row whose
    # blob was never fetched has no file, so the count leaves it out. Fund
    # 43 loads as before.
    run = _two_fund_run(tmp_path)
    for doc_id in ("s1", "n1"):
        (run / "documents" / f"doc_{doc_id}.pdf").write_text(
            '{"url": "https://cdn.example/' + doc_id + '"}')
    index = run / "documents" / "index.json"
    rows = json.loads(index.read_text())["results"]
    rows.append({"id": "m1", "document_type": "Distributions", "fund_id": "43",
                 "document_name": "document m1"})
    index.write_text(json.dumps({"results": rows}))
    texts = {"t1": _statement("95,380", "101,742"), "d1": _DIST_NOTICE,
             "u1": _statement("70,113", "73,309")}
    monkeypatch.setattr(fund_documents, "_pdf_text",
                        lambda pdf: texts[pdf.stem.removeprefix("doc_")])
    conn = silver.open_db(tmp_path / "carta.db")
    silver.apply_migrations(conn, MIGRATIONS_DIR)

    with caplog.at_level("INFO"):
        assert load_one(conn, run)

    assert sorted(r[0] for r in conn.execute(
        "SELECT doc_id FROM documents")) == ["d1", "t1", "u1"]
    assert [tuple(r) for r in conn.execute(
        "SELECT entity_external_id FROM fund_metrics WHERE snapshot_at = ?",
        (common._date_ts("12/31/2098"),))] == [(43,)]
    assert [tuple(r) for r in _ledger(conn)] == [
        ("call:43:t1", "capital_call", "12/31/2098", 95380.0),
        ("dist:43:notice:d1", "distribution", "01/15/2099", 1234.56),
    ]
    assert [m for m in caplog.messages if "PDF" in m] == [
        f"{run.name}: 2 document file(s) hold no PDF; read as not downloaded"]
    conn.close()


def test_document_pdf_is_the_file_only_when_it_is_a_pdf(tmp_path):
    (tmp_path / "doc_1.pdf").write_bytes(b"%PDF-1.7\n")
    (tmp_path / "doc_2.pdf").write_text('{"url": "https://cdn.example/2"}')
    assert fund_documents._document_pdf(tmp_path, {"id": 1}) == tmp_path / "doc_1.pdf"
    assert fund_documents._document_pdf(tmp_path, {"id": 2}) is None
    assert fund_documents._document_pdf(tmp_path, {"id": 3}) is None


def test_a_row_with_only_a_uuid_names_its_blob_by_the_uuid(migrated, tmp_path):
    # download names the blob of a row without an `id` by its `uuid`; the
    # loader finds it under the same name and indexes it under that id.
    docs = tmp_path / "documents"
    docs.mkdir()
    row = {"uuid": "u-0001", "document_name": "document u-0001",
           "document_type": "Annual and quarterly report"}
    (docs / "index.json").write_text(json.dumps({"results": [row]}))
    (docs / "doc_u-0001.pdf").write_bytes(b"%PDF-1.7 synthetic\n")
    assert fund_documents._document_pdf(docs, row) == docs / "doc_u-0001.pdf"
    assert fund_documents.load_documents(migrated, 0, "20990101T000000Z", docs) == 1
    assert migrated.execute(
        "SELECT doc_id, uuid, file_size, bronze_path FROM documents").fetchall() == [
            ("u-0001", "u-0001", 19, "20990101T000000Z/documents/doc_u-0001.pdf")]


# ============================================================
# flow_at: the flow date as unix seconds (migration 0007)
# ============================================================

# Each shape a flow date takes, and the near misses of each.
_FLOW_DATES = [
    "06/15/2098", "2099-06-30", "02/29/2096", "2096-02-29", "2000-02-29",
    "0000-01-01", "9999-12-31", "12/31/1969", "01/01/1970",
    "02/29/2098", "2100-02-29", "02/30/2098", "13/01/2098", "00/10/2098",
    "2098-00-10", "2098-01-00", "2098-1-05", "6/15/2098", " 2098-01-05",
    "2098-01-05 ", "2098/01/05", "06-15-2098", "2098-01-05T00:00:00",
    "June 15, 2098", "", "٢٠٩٨-01-05", None]


def test_flow_at_is_the_day_at_utc_midnight():
    assert common._flow_at("06/15/2098") == common._date_ts("06/15/2098")
    assert common._flow_at("2099-06-30") == common._date_ts("2099-06-30")
    assert common._flow_at("01/01/1970") == 0
    assert common._flow_at("0000-01-01") == -62167219200
    for raw in ("02/30/2098", "2098-1-05", " 2098-01-05", "June 15, 2098", None):
        assert common._flow_at(raw) is None, raw


def test_migration_0007_backfills_flow_at_by_the_loaders_rule(tmp_path):
    older = tmp_path / "migrations"
    older.mkdir()
    for f in MIGRATIONS_DIR.glob("000[1-6]_*.sql"):
        shutil.copy(f, older)
    c = sqlite3.connect(":memory:")
    silver.apply_migrations(c, older)
    c.executemany(
        "INSERT INTO cash_flows (cash_flow_external_id, entity_external_id, "
        "snapshot_at, kind, flow_date, payload) VALUES (?, 7, 0, 'exit', ?, '{}')",
        [(f"cf{i}", raw) for i, raw in enumerate(_FLOW_DATES)])
    c.commit()
    silver.apply_migrations(c, MIGRATIONS_DIR)
    got = dict(c.execute("SELECT flow_date, flow_at FROM cash_flows "
                         "WHERE flow_date IS NOT NULL"))
    assert got == {raw: common._flow_at(raw) for raw in _FLOW_DATES
                   if raw is not None}
    assert sum(v is not None for v in got.values()) == 9


def test_the_loader_writes_flow_at(migrated):
    common._insert_cash_flow(migrated, "exit:7", 7, 0, "exit", "2099-06-30",
                           0.0, 10.0, 0.0, "acquisition / exit")
    assert migrated.execute("SELECT flow_at FROM cash_flows").fetchone() == (
        common._date_ts("2099-06-30"),)
