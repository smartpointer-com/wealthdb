"""Smoke + validation tests for the manual collector's load.py.

Runs the real loader against the committed synthetic example CSVs, and
exercises the validation paths with tiny in-test CSVs. No real data —
the example CSVs use obvious placeholders ("Property A", "GmbH X", …).
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
COLLECTOR = HERE.parent
EXAMPLES = COLLECTOR / "examples"
sys.path.insert(0, str(COLLECTOR))

import load as loader  # noqa: E402
from collectorkit import incremental  # noqa: E402


def _fresh_db(tmp_path: Path) -> sqlite3.Connection:
    conn = loader.open_db(tmp_path / "manual.db")
    loader.apply_migrations(conn)
    return conn


def _write(d: Path, name: str, text: str) -> None:
    (d / name).write_text(text, encoding="utf-8")


# ----------------------------------------------------------------------
# Happy path against the committed examples.
# ----------------------------------------------------------------------
def test_load_examples(tmp_path):
    conn = _fresh_db(tmp_path)
    counts = loader.load(conn, EXAMPLES)
    assert counts == {"accounts": 2, "positions": 9, "valuations": 18,
                      "cost_basis": 3, "exits": 1}

    # Every position kind in the examples is an accepted kind.
    kinds = {r[0] for r in conn.execute(
        "SELECT DISTINCT kind FROM positions").fetchall()}
    assert kinds <= loader.POSITION_KINDS
    assert {"real_estate", "convertible_note", "private_equity"} <= kinds

    # The converted note is closed; the equity it became is open and links back
    # (a conversion is recorded purely position-side — closed_at + back-ref).
    cla = conn.execute(
        "SELECT closed_at FROM positions WHERE id='cla-002'").fetchone()
    assert cla[0] is not None
    linked = conn.execute(
        "SELECT json_extract(payload, '$.converted_from_position_id') "
        "FROM positions WHERE id='gmbh-002'").fetchone()[0]
    assert linked == "cla-002"


def test_load_is_idempotent(tmp_path):
    """A second load fully rebuilds from the same CSVs — same row counts,
    no duplicates."""
    conn = _fresh_db(tmp_path)
    loader.load(conn, EXAMPLES)
    loader.load(conn, EXAMPLES)
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 9
    assert conn.execute("SELECT COUNT(*) FROM valuations").fetchone()[0] == 18
    assert conn.execute("SELECT COUNT(*) FROM cost_basis").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM exits").fetchone()[0] == 1
    # load_runs is an append-only audit log.
    assert conn.execute("SELECT COUNT(*) FROM load_runs").fetchone()[0] == 2


def test_as_of_query_drops_converted_note(tmp_path):
    """As of the conversion date the note has dropped out and the new equity
    position is present — the property gold relies on for as-of correctness."""
    conn = _fresh_db(tmp_path)
    loader.load(conn, EXAMPLES)
    # Dates are ISO-8601 TEXT, so lexicographic comparison is chronological.
    live = {r[0] for r in conn.execute(
        "SELECT id FROM positions "
        "WHERE closed_at IS NULL OR closed_at > '2024-12-31'"
    ).fetchall()}
    assert "cla-002" not in live
    assert "gmbh-002" in live


# ----------------------------------------------------------------------
# Validation paths — each must raise LoadError with file:row:column.
# ----------------------------------------------------------------------
def test_dangling_valuation_reference(tmp_path):
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at\n"
           "p-1,convertible_note,X,CHF,2020-01-01\n")
    _write(tmp_path, "valuations.csv",
           "position_id,as_of_date,value,currency\n"
           "nope-9,2024-01-01,100,CHF\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError, match=r"valuations.csv:row 2:position_id"):
        loader.load(conn, tmp_path)


def test_unknown_position_kind(tmp_path):
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at\n"
           "p-1,spaceship,X,CHF,2020-01-01\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError, match=r"positions.csv:row 2:kind"):
        loader.load(conn, tmp_path)


def test_bad_json_payload(tmp_path):
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at,payload\n"
           "p-1,convertible_note,X,CHF,2020-01-01,{not json}\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError, match=r"positions.csv:row 2:payload"):
        loader.load(conn, tmp_path)


def test_vehicle_defaults_from_kind(tmp_path):
    """When the CSV omits `vehicle` (or the whole column), each kind gets its
    default wrapper; an explicit vehicle overrides — notably escrow/loan for
    the kind=other catch-all."""
    _write(tmp_path, "positions.csv",
           "id,kind,vehicle,display_name,currency,acquired_at\n"
           "re,real_estate,,Prop,CHF,2020-01-01\n"        # default -> physical
           "pe,private_equity,,Co,CHF,2020-01-01\n"       # default -> stock
           "esc,other,escrow,Escrow,USD,2020-01-01\n"     # explicit
           "ln,other,loan,Loan,CHF,2020-01-01\n")         # explicit
    conn = _fresh_db(tmp_path)
    loader.load(conn, tmp_path)
    got = dict(conn.execute("SELECT id, vehicle FROM positions").fetchall())
    assert got == {"re": "physical", "pe": "stock", "esc": "escrow", "ln": "loan"}

    # A CSV without the vehicle column defaults it too.
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at\n"
           "sp,spv,Deal,USD,2020-01-01\n")
    conn = _fresh_db(tmp_path)
    loader.load(conn, tmp_path)
    assert conn.execute("SELECT vehicle FROM positions WHERE id='sp'").fetchone()[0] == "spv"


def test_unknown_vehicle(tmp_path):
    _write(tmp_path, "positions.csv",
           "id,kind,vehicle,display_name,currency,acquired_at\n"
           "p-1,real_estate,spaceship,X,CHF,2020-01-01\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError, match=r"positions.csv:row 2:vehicle"):
        loader.load(conn, tmp_path)


def test_converted_from_dangling_reference(tmp_path):
    """A position that back-references a converted_from_position_id which
    isn't in positions.csv fails loudly (the conversion-link integrity check:
    with no transactions, that back-reference records the conversion)."""
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at,payload\n"
           'p-1,private_equity,X,CHF,2022-01-01,"{""converted_from_position_id"": ""nope-9""}"\n')
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError, match=r"converted_from_position_id"):
        loader.load(conn, tmp_path)


def test_valuation_currency_must_match_position(tmp_path):
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at\n"
           "p-1,real_estate,X,CHF,2020-01-01\n")
    _write(tmp_path, "valuations.csv",
           "position_id,as_of_date,value,currency\n"
           "p-1,2020-01-01,100,USD\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError, match=r"currency USD != position"):
        loader.load(conn, tmp_path)


def test_a_second_valuation_on_one_date_is_rejected(tmp_path):
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at\n"
           "p-1,real_estate,X,CHF,2020-01-01\n")
    _write(tmp_path, "valuations.csv",
           "position_id,as_of_date,value,currency\n"
           "p-1,2020-01-01,100,CHF\n"
           "p-1,2020-01-01,120,CHF\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError,
                       match=r"row 3:as_of_date: duplicate valuation for "
                             r"position p-1"):
        loader.load(conn, tmp_path)


def test_cost_basis_series_loads_and_is_validated(tmp_path):
    # cost_basis.csv is optional; when present each row is checked like a
    # valuation: a known position, its currency, one row per date.
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at\n"
           "pf-1,private_fund,Fund X,USD,2020-01-01\n")
    _write(tmp_path, "cost_basis.csv",
           "position_id,as_of_date,amount,currency,notes\n"
           "pf-1,2020-01-01,100,USD,first call\n"
           "pf-1,2021-01-01,250.50,USD,\n")
    conn = _fresh_db(tmp_path)
    assert loader.load(conn, tmp_path)["cost_basis"] == 2
    assert [tuple(r) for r in conn.execute(
        "SELECT as_of_date, amount, currency, notes FROM cost_basis "
        "ORDER BY as_of_date")] == [
        ("2020-01-01", "100", "USD", "first call"),
        ("2021-01-01", "250.50", "USD", None)]


@pytest.mark.parametrize("row, err", [
    ("pf-2,2020-01-01,100,USD", r"references a position not in positions\.csv"),
    ("pf-1,2020-01-01,100,CHF", r"currency CHF != position"),
    ("pf-1,2020-01-01,-5,USD", r"positive magnitude"),
    ("pf-1,2020-01-01,100,USD\npf-1,2020-01-01,200,USD",
     r"row 3:as_of_date: duplicate cost basis for position pf-1"),
])
def test_cost_basis_rejects_bad_rows(tmp_path, row, err):
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at\n"
           "pf-1,private_fund,Fund X,USD,2020-01-01\n")
    _write(tmp_path, "cost_basis.csv",
           "position_id,as_of_date,amount,currency\n" + row + "\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError, match=err):
        loader.load(conn, tmp_path)


def test_an_exit_closes_the_position_on_its_date(tmp_path):
    # exits.csv is optional; a row says what a position was sold for. A
    # blank closed_at takes the exit date; a stated one must agree.
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at,closed_at\n"
           "spv-1,spv,SPV X,USD,2020-01-01,\n"
           "spv-2,spv,SPV Y,USD,2020-01-01,2021-06-30\n")
    _write(tmp_path, "exits.csv",
           "position_id,exit_date,proceeds,currency,notes\n"
           "spv-1,2022-03-01,150.25,USD,sold\n"
           "spv-2,2021-06-30,0,USD,written off\n")
    conn = _fresh_db(tmp_path)
    assert loader.load(conn, tmp_path)["exits"] == 2
    assert [tuple(r) for r in conn.execute(
        "SELECT id, closed_at FROM positions ORDER BY id")] == [
        ("spv-1", "2022-03-01"), ("spv-2", "2021-06-30")]
    assert [tuple(r) for r in conn.execute(
        "SELECT position_id, exit_date, proceeds, currency, notes FROM exits "
        "ORDER BY position_id")] == [
        ("spv-1", "2022-03-01", "150.25", "USD", "sold"),
        ("spv-2", "2021-06-30", "0", "USD", "written off")]


@pytest.mark.parametrize("row, err", [
    ("spv-9,2022-03-01,100,USD", r"references a position not in positions\.csv"),
    ("spv-1,2022-03-01,100,CHF", r"currency CHF != position"),
    ("spv-1,2022-03-01,-5,USD", r"positive magnitude"),
    ("spv-1,2019-12-31,100,USD", r"exit_date 2019-12-31 precedes acquired_at"),
    ("spv-2,2021-07-01,100,USD", r"differs from closed_at 2021-06-30"),
    ("spv-1,2022-03-01,100,USD\nspv-1,2022-03-01,200,USD",
     r"row 3:position_id: duplicate exit for position spv-1"),
])
def test_exits_reject_bad_rows(tmp_path, row, err):
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at,closed_at\n"
           "spv-1,spv,SPV X,USD,2020-01-01,\n"
           "spv-2,spv,SPV Y,USD,2020-01-01,2021-06-30\n")
    _write(tmp_path, "exits.csv",
           "position_id,exit_date,proceeds,currency\n" + row + "\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError, match=err):
        loader.load(conn, tmp_path)


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-inf", "sNaN"])
def test_a_non_finite_amount_is_rejected(tmp_path, value):
    # Decimal parses these; none is an amount, and NaN would otherwise
    # escape as a bare decimal error with no row context.
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at\n"
           "p-1,real_estate,X,CHF,2020-01-01\n")
    _write(tmp_path, "valuations.csv",
           "position_id,as_of_date,value,currency\n"
           f"p-1,2020-01-01,{value},CHF\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError,
                       match=r"valuations.csv:row 2:value: not a finite number"):
        loader.load(conn, tmp_path)


def test_a_row_wider_than_the_header_is_rejected(tmp_path):
    """A cell past the header's last column would be dropped unread."""
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at\n"
           "p-1,real_estate,X,CHF,2020-01-01,stray\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError,
                       match=r"positions.csv:row 2:-: more cells than the header"):
        loader.load(conn, tmp_path)


# ----------------------------------------------------------------------
# A file as a spreadsheet saves it.
# ----------------------------------------------------------------------
_HEADER = "id,kind,display_name,currency,acquired_at\n"


def test_a_file_that_is_not_utf8_names_the_file_and_the_fix(tmp_path):
    # Excel's plain "CSV" on Windows writes Windows-1252.
    (tmp_path / "positions.csv").write_bytes(
        (_HEADER + "p-1,real_estate,Maison Zürich,CHF,2020-01-01\n")
        .encode("cp1252"))
    with pytest.raises(loader.LoadError,
                       match=r'positions.csv: not UTF-8 text; save it as "CSV '
                             r'UTF-8 \(Comma delimited\)"'):
        loader.load(_fresh_db(tmp_path), tmp_path)


def test_a_file_with_semicolons_says_so(tmp_path):
    # Excel's plain "CSV" in a Swiss or German locale.
    _write(tmp_path, "positions.csv", _HEADER.replace(",", ";")
           + "p-1;real_estate;X;CHF;2020-01-01\n")
    with pytest.raises(loader.LoadError,
                       match=r"positions.csv:row header:-: the cells are "
                             r"separated by semicolons"):
        loader.load(_fresh_db(tmp_path), tmp_path)


def test_a_file_that_is_no_csv_names_the_file(tmp_path):
    _write(tmp_path, "positions.csv",
           _HEADER + "p-1,real_estate," + "x" * 200_000 + ",CHF,2020-01-01\n")
    with pytest.raises(loader.LoadError,
                       match=r"positions.csv:line 2: not readable as CSV"):
        loader.load(_fresh_db(tmp_path), tmp_path)


@pytest.mark.parametrize("value", ["1'250,50", "1250,50", "1,250.50"])
def test_a_number_written_another_way_says_how_to_write_it(tmp_path, value):
    _write(tmp_path, "positions.csv", _HEADER + "p-1,real_estate,X,CHF,2020-01-01\n")
    _write(tmp_path, "valuations.csv", "position_id,as_of_date,value,currency\n"
           f'p-1,2020-01-01,"{value}",CHF\n')
    with pytest.raises(loader.LoadError,
                       match=r"valuations.csv:row 2:value: not a number; "
                             r"write it like 1250.50"):
        loader.load(_fresh_db(tmp_path), tmp_path)


def test_the_row_is_the_one_a_spreadsheet_shows(tmp_path):
    # A blank line is a row of its own; a cell with a line break is not.
    _write(tmp_path, "positions.csv", _HEADER + "\n"
           + 'p-1,real_estate,"Two\nlines",CHF,2020-01-01\n'
           + "p-2,spaceship,X,CHF,2020-01-01\n")
    with pytest.raises(loader.LoadError, match=r"positions.csv:row 4:kind"):
        loader.load(_fresh_db(tmp_path), tmp_path)


def test_a_column_named_twice_is_rejected(tmp_path):
    # The last of the two would win unseen.
    _write(tmp_path, "positions.csv", "id,kind,display_name,currency,"
           "acquired_at,kind\np-1,real_estate,X,CHF,2020-01-01,spv\n")
    with pytest.raises(loader.LoadError,
                       match=r"positions.csv:row header:kind: column named "
                             r"twice"):
        loader.load(_fresh_db(tmp_path), tmp_path)


def test_blank_trailing_cells_are_tolerated(tmp_path):
    # Spreadsheet exports pad rows with empty cells; nothing is lost.
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at\n"
           "p-1,real_estate,X,CHF,2020-01-01,,\n")
    conn = _fresh_db(tmp_path)
    assert loader.load(conn, tmp_path)["positions"] == 1


@pytest.mark.parametrize("src", ["5", '[""p-1""]', '{""id"": ""p-1""}'])
def test_a_non_string_conversion_link_is_rejected(tmp_path, src):
    # Only a position id can be a conversion source; a list or object must
    # fail with row context rather than crash on an unhashable lookup.
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at,payload\n"
           "p-1,convertible_note,X,CHF,2020-01-01,\n"
           f'p-2,private_equity,Y,CHF,2022-01-01,"{{""converted_from_position_id"": {src}}}"\n')
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError,
                       match=r"positions.csv:row 3:payload: converted_from_position_id"):
        loader.load(conn, tmp_path)


def test_unknown_column_is_rejected(tmp_path):
    """A typo'd column name fails loudly rather than being silently ignored."""
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at,oops\n"
           "p-1,convertible_note,X,CHF,2020-01-01,bad\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError, match=r"unexpected column"):
        loader.load(conn, tmp_path)


def test_resolve_paths_precedence(tmp_path, monkeypatch):
    """bronze: --bronze-dir else default (the wrapper resolves the data dir /
    MANUAL_DATA_DIR and passes --bronze-dir). silver: flag > $MANUAL_SILVER_DB
    > manual.db beside the resolved bronze dir."""
    monkeypatch.delenv(loader.ENV_SILVER_DB, raising=False)

    # default bronze; silver beside it
    b, s = loader.resolve_paths(loader.parse_args([]))
    assert b == loader.DEFAULT_BRONZE_DIR
    assert s == loader.DEFAULT_BRONZE_DIR / loader.SILVER_DB_NAME

    # --bronze-dir sets the bronze dir; silver follows it
    b, s = loader.resolve_paths(
        loader.parse_args(["--bronze-dir", str(tmp_path / "data")]))
    assert b == tmp_path / "data"
    assert s == tmp_path / "data" / loader.SILVER_DB_NAME

    # $MANUAL_SILVER_DB overrides only the silver path
    monkeypatch.setenv(loader.ENV_SILVER_DB, str(tmp_path / "env.db"))
    b, s = loader.resolve_paths(
        loader.parse_args(["--bronze-dir", str(tmp_path / "data")]))
    assert b == tmp_path / "data"
    assert s == tmp_path / "env.db"

    # --silver-db beats $MANUAL_SILVER_DB
    b, s = loader.resolve_paths(loader.parse_args(
        ["--bronze-dir", str(tmp_path / "flag"),
         "--silver-db", str(tmp_path / "flag.db")]))
    assert b == tmp_path / "flag"
    assert s == tmp_path / "flag.db"


def test_failed_load_leaves_silver_untouched(tmp_path):
    """A good load, then a bad one — the bad load rolls back, so the good
    data survives."""
    conn = _fresh_db(tmp_path)
    loader.load(conn, EXAMPLES)
    before = conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
    _write(tmp_path, "positions.csv",
           "id,kind,display_name,currency,acquired_at\n"
           "p-1,spaceship,X,CHF,2020-01-01\n")
    with pytest.raises(loader.LoadError):
        loader.load(conn, tmp_path)
    after = conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
    assert after == before


# ----------------------------------------------------------------------
# Accounts — the tax-sleeve split.
# ----------------------------------------------------------------------
_ACCOUNTS = (
    "id,display_name,account_kind,tax_wrapper,management_style\n"
    "own,Own,other,,\n"
    "trust,Trust,other,trust_non_grantor,discretionary\n"
)
_POSITIONS = (
    "id,account_id,kind,display_name,currency,acquired_at\n"
    "p-own,own,private_equity,Alpha,USD,2020-01-01\n"
    "p-trust,trust,private_equity,Beta,USD,2020-01-01\n"
)
_VALUATIONS = (
    "position_id,as_of_date,value,currency\n"
    "p-own,2020-01-01,100,USD\n"
    "p-trust,2020-01-01,200,USD\n"
)


def _write_book(tmp_path, accounts=_ACCOUNTS, positions=_POSITIONS,
                valuations=_VALUATIONS):
    d = tmp_path / "bronze"
    d.mkdir(exist_ok=True)
    if accounts is not None:
        _write(d, "accounts.csv", accounts)
    _write(d, "positions.csv", positions)
    _write(d, "valuations.csv", valuations)
    return d


def test_accounts_carry_their_declared_sleeve(tmp_path):
    conn = _fresh_db(tmp_path)
    counts = loader.load(conn, _write_book(tmp_path))
    assert counts["accounts"] == 2
    rows = dict(conn.execute(
        "SELECT id, tax_wrapper FROM accounts").fetchall())
    assert rows["trust"] == "trust_non_grantor"
    # An empty cell takes the default account's taxonomy, so a book that
    # declares accounts only to name a trust does not have to restate the
    # ordinary case.
    assert rows["own"] == loader.DEFAULT_TAX_WRAPPER


def test_a_book_with_no_accounts_file_still_loads(tmp_path):
    # positions.csv alone loads every position into the default account.
    positions = ("id,kind,display_name,currency,acquired_at\n"
                 "p1,real_estate,Alpha,CHF,2020-01-01\n")
    valuations = ("position_id,as_of_date,value,currency\n"
                  "p1,2020-01-01,100,CHF\n")
    conn = _fresh_db(tmp_path)
    counts = loader.load(conn, _write_book(
        tmp_path, accounts=None, positions=positions, valuations=valuations))
    assert counts == {"accounts": 1, "positions": 1, "valuations": 1,
                      "cost_basis": 0, "exits": 0}
    assert conn.execute(
        "SELECT account_id FROM positions").fetchone()[0] == loader.DEFAULT_ACCOUNT_ID
    assert conn.execute(
        "SELECT tax_wrapper FROM accounts").fetchone()[0] == loader.DEFAULT_TAX_WRAPPER


def test_a_position_naming_an_undeclared_account_fails(tmp_path):
    conn = _fresh_db(tmp_path)
    positions = _POSITIONS + "p-ghost,nowhere,private_equity,Gamma,USD,2020-01-01\n"
    with pytest.raises(loader.LoadError) as exc:
        loader.load(conn, _write_book(tmp_path, positions=positions))
    assert "account_id" in str(exc.value) and "nowhere" in str(exc.value)


@pytest.mark.parametrize("col,bad", [
    ("account_kind", "brokerage_account"),
    ("tax_wrapper", "trust"),
    ("management_style", "managed"),
])
def test_a_value_gold_would_reject_fails_at_load(tmp_path, col, bad):
    # Near-misses of the canonical vocabularies. Catching them here is the
    # point: the CSV row number is in hand, and gold is not.
    hdr = "id,display_name,account_kind,tax_wrapper,management_style\n"
    vals = {"account_kind": "other", "tax_wrapper": "", "management_style": ""}
    vals[col] = bad
    accounts = hdr + (f"own,Own,{vals['account_kind']},"
                      f"{vals['tax_wrapper']},{vals['management_style']}\n")
    conn = _fresh_db(tmp_path)
    with pytest.raises(loader.LoadError) as exc:
        loader.load(conn, _write_book(tmp_path, accounts=accounts,
                                      positions=_POSITIONS.replace(
                                          "p-trust,trust", "p-trust,own")))
    assert col in str(exc.value)


def test_a_failed_force_leaves_silver_untouched(tmp_path):
    """--force builds the silver beside the old one, so a bad row in the
    book keeps the last good load's silver, byte for byte."""
    book = _write_book(tmp_path)
    db = tmp_path / "manual.db"
    argv = ["--bronze-dir", str(book), "--silver-db", str(db)]
    assert loader.main(argv) == 0
    before = db.read_bytes()
    _write(book, "positions.csv", "id,kind,display_name,currency,acquired_at\n"
                                  "p-own,spaceship,X,USD,2020-01-01\n")
    with pytest.raises(loader.LoadError):
        loader.main([*argv, "--force"])
    assert db.read_bytes() == before
    assert not db.with_name(db.name + ".rebuild").exists()


@pytest.mark.parametrize("positions", [
    None, "id,kind,display_name,currency,acquired_at\n"])
def test_a_force_without_positions_leaves_silver_untouched(
        tmp_path, caplog, positions):
    """A missing positions.csv, or one with a header alone, gives --force
    nothing to rebuild from: the last good silver stays, and the load
    says so."""
    book = _write_book(tmp_path)
    db = tmp_path / "manual.db"
    argv = ["--bronze-dir", str(book), "--silver-db", str(db)]
    assert loader.main(argv) == 0
    before = db.read_bytes()
    (book / "positions.csv").unlink()
    if positions is not None:
        _write(book, "positions.csv", positions)
    assert loader.main(argv) == 0               # warns, changes nothing
    assert db.read_bytes() == before
    assert loader.main([*argv, "--force"]) == 1
    assert "nothing to rebuild from" in caplog.text
    assert db.read_bytes() == before


def test_a_silver_newer_than_the_code_stops_the_load(tmp_path, caplog):
    book = _write_book(tmp_path)
    db = tmp_path / "manual.db"
    argv = ["--bronze-dir", str(book), "--silver-db", str(db)]
    assert loader.main(argv) == 0
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO schema_meta VALUES (9999, 0)")
    conn.commit()
    conn.close()
    before = db.read_bytes()
    assert loader.main(argv) == 1
    assert "newer than" in caplog.text
    assert db.read_bytes() == before


# ----------------------------------------------------------------------
# A load depends on the CSVs alone.
# ----------------------------------------------------------------------
def test_books_loaded_in_turn_build_what_force_builds(tmp_path):
    # Each load rebuilds silver from the CSVs it finds, so loading two
    # states of a book in turn ends where one `load --force` of the last
    # state does. load_runs is the log of the loads, one row each, so it
    # is left out of the comparison.
    book = _write_book(tmp_path)
    argv = ["--bronze-dir", str(book)]
    one_by_one, at_once = tmp_path / "one-by-one.db", tmp_path / "at-once.db"
    assert loader.main([*argv, "--silver-db", str(one_by_one)]) == 0
    _write(book, "valuations.csv",
           _VALUATIONS + "p-own,2020-06-30,110,USD\n")
    _write(book, "exits.csv", "position_id,exit_date,proceeds,currency\n"
                              "p-trust,2020-12-31,250,USD\n")
    assert loader.main([*argv, "--silver-db", str(one_by_one)]) == 0
    assert loader.main([*argv, "--silver-db", str(at_once), "--force"]) == 0

    a = incremental.silver_rows(one_by_one)
    b = incremental.silver_rows(at_once)
    assert len(a.pop("load_runs")) == 2 and len(b.pop("load_runs")) == 1
    assert a["exits"] and a == b
