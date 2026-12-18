"""Tests for load.py — the svb builder's discovery and routing, its activity →
transactions pass, and its real-zero (never inferred, never terminal) policy.
The PDF parser is mocked, so no real statements are needed and all data is
synthetic."""
import calendar
import json
import sqlite3
import sys
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
from collectorkit.series import date_to_epoch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import load as B  # noqa: E402
from derived_marks import DERIVED_SHA  # noqa: E402
import pdf_parsers_svbdep as D  # noqa: E402
import pdf_parsers_svbwa as P  # noqa: E402
from test_derived_marks import _full_workbook  # noqa: E402

MIGRATIONS = Path(__file__).parent / "migrations"

# Canned parser output keyed by filename stem, nested so discovery has a
# folder layout to walk. SVM-000000 plays an account held early whose
# later statement loses its holdings table without stating a zero (it must
# carry forward, never zero). SVM-000001 plays an account that states $0 and
# then reports a residual the following month — a zero is not a closure.
_CANNED = {
    "SVM-000000/2021-12-31": {
        "family": P.FAMILY_BROKERAGE,
        "period_end": "2021-12-31",
        "stated_total": 50.0,
        "accounts": [{"account_external_id": "SVM-000000", "holdings": [
            {"description": "AAAA EQUITY", "instrument_key": "AAAA",
             "quantity": 10.0, "price": 5.0, "market_value": 50.0}]}],
    },
    "SVM-000000/2022-06-30": {  # holdings lost, no stated zero → carry forward
        "family": P.FAMILY_BROKERAGE,
        "period_end": "2022-06-30",
        "stated_total": None,
        "accounts": [{"account_external_id": "SVM-000000", "holdings": []}],
    },
    "SVM-000001/2022-12-31": {
        "family": P.FAMILY_BROKERAGE,
        "period_end": "2022-12-31",
        "stated_total": 0.0,
        "accounts": [{"account_external_id": "SVM-000001", "holdings": []}],
    },
    "SVM-000001/2023-01-31": {  # residual AFTER the stated zero
        "family": P.FAMILY_BROKERAGE,
        "period_end": "2023-01-31",
        "stated_total": 200.0,
        "accounts": [{"account_external_id": "SVM-000001", "holdings": [
            {"description": "BBBB FUND", "instrument_key": "BBBB",
             "quantity": 20.0, "price": 10.0, "market_value": 200.0}]}],
    },
    # The OCR families. The text-layer pass reports these as image-only and
    # the loader sends them round again; the canned results below are what the
    # OCR parser hands back.
    "Deposit 0000000000/2022-12-31": {
        "family": D.FAMILY_DEPOSIT,
        "period_end": "2022-12-31",
        "accounts": [{
            "account_external_id": "0000000000",
            "holdings": [{"description": D.CASH_DESC, "instrument_key": None,
                          "quantity": None, "price": None,
                          "market_value": 1500.0}],
            "activity": [
                {"date": "2022-12-05", "section": D.SECTION_LEDGER,
                 "account_type": "", "verb": "DEPOSIT", "description": "A PAYER",
                 "quantity": None, "amount": 2000.0, "ordinal": 0},
                {"date": "2022-12-09", "section": D.SECTION_LEDGER,
                 "account_type": "", "verb": "WITHDRAWAL",
                 "description": "A PAYEE", "quantity": None,
                 "amount": -500.0, "ordinal": 1},
            ],
            "activity_totals": {},
        }],
    },
    "Deposit 0000000001/2022-12-31": {   # a section its own arithmetic refused
        "family": D.FAMILY_DEPOSIT,
        "period_end": "2022-12-31",
        "accounts": [{
            "account_external_id": "0000000001",
            "holdings": [], "activity": [], "activity_totals": {},
            "_error": "balance summary does not close: 1.00 vs stated 2.00",
        }],
    },
    "Mortgage 0000000002/2022-01-14": {
        "family": D.FAMILY_MORTGAGE,
        "period_end": "2022-01-14",
        "accounts": [{
            "account_external_id": "0000000002",
            "holdings": [{"description": D.LOAN_DESC, "instrument_key": None,
                          "quantity": None, "price": None,
                          "market_value": -900000.0,
                          "payment_breakdown": {"interest": {
                              "paid_last_month": 1000.0,
                              "paid_year_to_date": 2000.0}}}],
            "activity": [], "activity_totals": {},
        }],
    },
    "Annual 0000000002/2022": {          # recognized, counted, not parsed
        "family": D.FAMILY_ANNUAL_LOAN,
        "accounts": [],
    },
}

# Which families the text-layer pass sees. It reads a text layer, so it
# reports every OCR family as image-only and the loader re-parses.
_OCR_FAMILIES = {D.FAMILY_DEPOSIT, D.FAMILY_MORTGAGE, D.FAMILY_ANNUAL_LOAN}


def _write_bronze(tmp_path, stems=_CANNED):
    """One PDF per stem, its bytes its own: the parse cache is content-keyed,
    so two statements that shared bytes would share one parse."""
    bronze = tmp_path / "bronze"
    for stem in stems:
        pdf = bronze / f"{stem}.pdf"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(f"%PDF-{stem}".encode())
    return bronze


def _stem(path, bronze):
    return Path(path).relative_to(bronze).with_suffix("").as_posix()


def _patch_parsers(monkeypatch, bronze, canned=None):
    """Stand in for both passes. The text-layer parser reports an OCR family's
    document as image-only, exactly as it does against real bytes, so the
    loader's dispatch to the OCR parser is what the tests exercise."""
    canned = canned if canned is not None else _CANNED

    def text_layer(path, expected_signatures=()):
        parsed = dict(canned[_stem(path, bronze)])
        if parsed["family"] in _OCR_FAMILIES:
            return {"path": str(path), "family": P.FAMILY_IMAGE_ONLY,
                    "accounts": []}
        return parsed

    def ocr(path, expected_signatures=()):
        return dict(canned[_stem(path, bronze)])

    monkeypatch.setattr(B.pdf_parsers_svbwa, "parse_svbwa_statement_pdf",
                        text_layer)
    monkeypatch.setattr(B.pdf_parsers_svbdep, "parse_svbdep_statement_pdf", ocr)


def _build_all(tmp_path, monkeypatch):
    """Build and return one connection per statement family, keyed as the
    parsers report it. Each family gets its own silver DB (and its own gold
    source id), so a test looks at the one it is about."""
    bronze = _write_bronze(tmp_path)
    _patch_parsers(monkeypatch, bronze)
    db = tmp_path / "svb.db"
    # cache_dir=None + max_workers=1: parse the mocked parser in-process, with
    # a cache that lives for the build alone; test_parse_cache_reuse covers
    # the cache across builds.
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    return {family: sqlite3.connect(str(path))
            for family, path in B.silver_paths(db).items()}


def _build(tmp_path, monkeypatch):
    """The brokerage family's silver, which most of these tests are about."""
    return _build_all(tmp_path, monkeypatch)[P.FAMILY_BROKERAGE]


def test_migrations_lockstep_with_fidelity_web():
    """svb.db is read by the shared Fidelity gold adapter (kind:"fidelity"), so
    these migrations MUST stay byte-identical to fidelity-web's silver schema.
    This guard fails if either side drifts (see AGENTS.md / DESIGN.md)."""
    fidelity = MIGRATIONS.parent.parent / "fidelity-web" / "migrations"
    for mig in sorted(MIGRATIONS.glob("*.sql")):
        twin = fidelity / mig.name
        assert twin.is_file(), f"{mig.name} has no fidelity-web counterpart"
        assert mig.read_bytes() == twin.read_bytes(), (
            f"{mig.name} drifted from fidelity-web/migrations — re-sync them")


# ============================================================
# Discovery and routing
# ============================================================

def test_discovery_is_recursive_and_ordered(tmp_path):
    """Discovery walks whatever folders it is given, and inserts replay its
    order under INSERT OR REPLACE, so the order must be fixed."""
    bronze = _write_bronze(tmp_path)
    (bronze / "signature.txt").write_text("EXAMPLE HOLDER - Example Property\n")
    found = B.discover_statements(bronze)
    assert [_stem(p, bronze) for p in found] == [
        "Annual 0000000002/2022",
        "Deposit 0000000000/2022-12-31",
        "Deposit 0000000001/2022-12-31",
        "Mortgage 0000000002/2022-01-14",
        "SVM-000000/2021-12-31",
        "SVM-000000/2022-06-30",
        "SVM-000001/2022-12-31",
        "SVM-000001/2023-01-31",
    ]


def test_discovery_passes_over_macos_sidecars(tmp_path):
    bronze = _write_bronze(tmp_path, ["SVM-000000/2021-12-31"])
    (bronze / "SVM-000000" / "._2021-12-31.pdf").write_bytes(b"\x00\x05")
    assert [p.name for p in B.discover_statements(bronze)] == [
        "2021-12-31.pdf"]


def test_a_parser_that_raises_names_its_file(tmp_path, monkeypatch):
    bronze = _write_bronze(tmp_path, ["SVM-000000/2021-12-31"])

    def broken(path, expected_signatures=()):
        raise ValueError("No /Root object")

    monkeypatch.setattr(B.pdf_parsers_svbwa, "parse_svbwa_statement_pdf",
                        broken)
    with pytest.raises(RuntimeError, match=(
            r"SVM-000000/2021-12-31\.pdf: ValueError: No /Root object")):
        B.build(tmp_path / "svb.db", bronze, signatures=(),
                migrations_dir=MIGRATIONS, cache_dir=None, max_workers=1)
    assert not (tmp_path / "svb.db").exists()


def test_empty_bronze_never_clobbers_existing_silver(tmp_path, monkeypatch):
    """A mis-pointed / empty bronze dir must abort BEFORE touching the
    existing svb.db (regression: --bronze-dir pointed at the data-dir root
    replaced a good silver with an empty rebuild, zeroing the source out of
    gold). A nested dir tree with no PDFs in it is just as empty."""
    conn = _build(tmp_path, monkeypatch)  # good silver from canned bronze
    conn.close()
    db = tmp_path / "svb.db"
    before = db.read_bytes()
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "nested" / "deeper").mkdir(parents=True)
    for bad in (tmp_path / "empty", tmp_path / "does-not-exist"):
        with pytest.raises(SystemExit, match="no statement PDFs"):
            B.build(db, bad, signatures=(), migrations_dir=MIGRATIONS,
                    cache_dir=None, max_workers=1)
        assert db.read_bytes() == before, "existing silver was modified"


def _silver_bytes(db):
    """The bytes of every silver beside `db`, keyed by family."""
    return {family: path.read_bytes()
            for family, path in B.silver_paths(db).items() if path.exists()}


def _refused(canned, families, error="signature-mismatch"):
    """`canned` with every document of `families` refused as `error`."""
    return {stem: ({"_error": error, "family": c["family"]}
                   if c["family"] in families else c)
            for stem, c in canned.items()}


def test_an_archive_with_no_statement_accepted_leaves_the_silver(
        tmp_path, monkeypatch):
    """A mistyped signature refuses every statement, and a --bronze-dir
    that holds other PDFs offers none. Neither is an empty history."""
    _build_all(tmp_path, monkeypatch)
    db = tmp_path / "svb.db"
    before = _silver_bytes(db)
    others = {"other/a": {"family": P.FAMILY_UNKNOWN, "accounts": []}}
    for name, canned in (("refused", _refused(_CANNED, set(B._SILVER_BY_FAMILY))),
                         ("others", others)):
        bronze = _write_bronze(tmp_path / name, canned)
        _patch_parsers(monkeypatch, bronze, canned)
        with pytest.raises(SystemExit, match="reads as a statement"):
            B.build(db, bronze, signatures=("EXAMPLE",),
                    migrations_dir=MIGRATIONS, cache_dir=None, max_workers=1)
        assert _silver_bytes(db) == before, name


def test_a_family_whose_statements_were_all_refused_is_not_emptied(
        tmp_path, monkeypatch):
    """A family that left the archive is emptied; one whose documents are
    still there, refused, is not."""
    _build_all(tmp_path, monkeypatch)
    db = tmp_path / "svb.db"
    before = _silver_bytes(db)
    canned = _refused(_CANNED, {D.FAMILY_DEPOSIT})
    bronze = _write_bronze(tmp_path / "again", canned)
    _patch_parsers(monkeypatch, bronze, canned)
    with pytest.raises(SystemExit, match=(
            r"every deposit statement was refused \(signature-mismatch=2\)")):
        B.build(db, bronze, signatures=("EXAMPLE",),
                migrations_dir=MIGRATIONS, cache_dir=None, max_workers=1)
    assert _silver_bytes(db) == before


def test_a_workbook_that_does_not_open_leaves_the_silver(tmp_path,
                                                          monkeypatch):
    _build_all(tmp_path, monkeypatch)
    db = tmp_path / "svb.db"
    before = _silver_bytes(db)
    pytest.importorskip("openpyxl")
    damaged = tmp_path / "derived-marks.xlsx"
    damaged.write_bytes(b"not a workbook")
    with pytest.raises(zipfile.BadZipFile):
        B.build(db, tmp_path / "bronze", signatures=(),
                migrations_dir=MIGRATIONS, cache_dir=None, max_workers=1,
                workbook=damaged)
    assert _silver_bytes(db) == before


def test_a_build_that_fails_part_way_leaves_every_silver(tmp_path,
                                                         monkeypatch):
    """The families are built beside the old files and put in place only
    once every one is committed."""
    _build_all(tmp_path, monkeypatch)
    db = tmp_path / "svb.db"
    before = _silver_bytes(db)

    def fail(*_a, **_k):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(B, "synthesize_masters", fail)
    with pytest.raises(RuntimeError, match="synthetic failure"):
        B.build(db, tmp_path / "bronze", signatures=(),
                migrations_dir=MIGRATIONS, cache_dir=None, max_workers=1)
    assert _silver_bytes(db) == before
    assert not list(tmp_path.glob("*.rebuild*"))


def test_a_silver_newer_than_the_code_stops_the_load(tmp_path, monkeypatch,
                                                     caplog):
    """Any family's silver counts: old code would replace it with a silver
    of an older schema."""
    for conn in _build_all(tmp_path, monkeypatch).values():
        conn.close()
    db = tmp_path / "svb.db"
    deposit = B.silver_paths(db)[D.FAMILY_DEPOSIT]
    conn = sqlite3.connect(deposit)
    conn.execute("INSERT INTO schema_meta (silver_schema_version, applied_at) "
                 "VALUES (9999, 0)")
    conn.commit()
    conn.close()
    before = _silver_bytes(db)
    assert B.main(["--silver-db", str(db),
                   "--bronze-dir", str(tmp_path / "bronze"),
                   "--parse-cache-dir", str(tmp_path / "cache")]) == 1
    assert _silver_bytes(db) == before
    assert not list(tmp_path.glob("*.rebuild*"))
    assert (f"{deposit}: silver is at schema version 9999, newer than the "
            in caplog.text)


def test_every_document_is_counted_by_family(tmp_path, monkeypatch, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="svb"):
        _build(tmp_path, monkeypatch)
    summary = [r.getMessage() for r in caplog.records
               if "svb silver built" in r.message]
    assert len(summary) == 1
    # The census names every family it saw, so a skip cannot pass unnoticed.
    for expected in ("brokerage=4", "deposit=2", "mortgage=1", "annual_loan=1",
                     "unreadable-section=1"):
        assert expected in summary[0], summary[0]


def test_each_family_lands_in_its_own_silver(tmp_path, monkeypatch):
    """Sharing one source id would let each family's next statement read as
    the others' closure, so each gets its own DB and its own gold source."""
    conns = _build_all(tmp_path, monkeypatch)
    seen = {family: {r[0] for r in conn.execute(
        "SELECT DISTINCT account_external_id FROM historical_position_snapshots")}
        for family, conn in conns.items()}
    assert seen[P.FAMILY_BROKERAGE] == {"SVM-000000", "SVM-000001"}
    # The refused deposit section reached silver as nothing at all.
    assert seen[D.FAMILY_DEPOSIT] == {"0000000000"}
    assert seen[D.FAMILY_MORTGAGE] == {"0000000002"}


def test_silver_paths_sit_beside_the_named_one(tmp_path):
    paths = B.silver_paths(tmp_path / "svb.db")
    assert paths[P.FAMILY_BROKERAGE].name == "svb.db"
    assert paths[D.FAMILY_DEPOSIT].name == "svb-deposit.db"
    assert paths[D.FAMILY_MORTGAGE].name == "svb-mortgage.db"


def test_signatures_read_from_sidecar_lines(tmp_path):
    bronze = tmp_path / "bronze"
    bronze.mkdir()
    (bronze / "signature.txt").write_text(
        "# a comment\nEXAMPLE HOLDER - Example Property\n\n"
        "EXAMPLE COMPANY LLC - Example Business\n")
    assert B.read_signatures(bronze, None) == (
        "EXAMPLE HOLDER - Example Property",
        "EXAMPLE COMPANY LLC - Example Business",
    )
    # An explicit override replaces the sidecar rather than adding to it.
    assert B.read_signatures(bronze, ["ONLY THIS"]) == ("ONLY THIS",)
    assert B.read_signatures(tmp_path / "nope", None) == ()


def test_cache_namespace_is_insensitive_to_signature_order():
    a = B._cache_namespace("fp", ("one", "two"))
    assert a == B._cache_namespace("fp", ("two", "one"))
    assert B._cache_namespace("fp", ("one",)) != a
    assert B._cache_namespace("other", ("one", "two")) != a
    # A registration never names a file; only its digest does.
    assert "one" not in a and a.startswith("svb.fp.")


# ============================================================
# Real zeros — never inferred, never terminal
# ============================================================

def test_lost_holdings_table_carries_forward(tmp_path, monkeypatch):
    conn = _build(tmp_path, monkeypatch)
    rows = conn.execute(
        "SELECT as_of_date, market_value FROM historical_position_snapshots "
        "WHERE account_external_id='SVM-000000' ORDER BY as_of_date").fetchall()
    # Only the 2021-12-31 holding row — the 2022-06 statement stated no total,
    # so its empty table is read as "unknown", not as a real zero.
    assert len(rows) == 1
    assert rows[0] == (date_to_epoch("2021-12-31"), 50.0)


def test_stated_zero_is_recorded_as_a_real_row(tmp_path, monkeypatch):
    conn = _build(tmp_path, monkeypatch)
    row = conn.execute(
        "SELECT market_value, description, source_sha256 FROM "
        "historical_position_snapshots WHERE account_external_id='SVM-000001' "
        "AND as_of_date=?", (date_to_epoch("2022-12-31"),)).fetchone()
    assert row[0] == 0.0
    assert row[1] == B._ZERO_DESC
    # It carries the statement's own sha: it is an observation, not a marker.
    assert len(row[2]) == 64


def test_zero_is_not_a_closure(tmp_path, monkeypatch):
    """A $0 month can be followed by a residual (a late dividend landing), so
    nothing is stamped as terminal and the series ends where statements end."""
    conn = _build(tmp_path, monkeypatch)
    rows = conn.execute(
        "SELECT as_of_date, market_value FROM historical_position_snapshots "
        "WHERE account_external_id='SVM-000001' ORDER BY as_of_date").fetchall()
    assert rows == [(date_to_epoch("2022-12-31"), 0.0),
                    (date_to_epoch("2023-01-31"), 200.0)]


def test_every_row_names_where_it_came_from(tmp_path, monkeypatch):
    """A row carries either its statement's sha256 or the marker of the one
    other source allowed to supply a value — the performance workbook. Nothing
    is synthesized from thin air; telling the two apart at row level is covered
    by test_derived_marks_fill_the_archive_gaps."""
    conn = _build(tmp_path, monkeypatch)
    shas = {r[0] for r in conn.execute(
        "SELECT DISTINCT source_sha256 FROM historical_position_snapshots")}
    assert shas, "the fixture builds some rows"
    # These fixtures ship no workbook, so every row here is a statement's.
    assert all(len(s) == 64 for s in shas)


def test_masters_synthesized_neutral(tmp_path, monkeypatch):
    conn = _build(tmp_path, monkeypatch)
    accts = dict(conn.execute(
        "SELECT account_external_id, portfolio_external_id FROM accounts"))
    assert set(accts) == {"SVM-000000", "SVM-000001"}
    assert all(p == B._SYNTHETIC_PORTFOLIO for p in accts.values())
    kinds = [r[0] for r in conn.execute("SELECT kind FROM portfolios")]
    assert kinds and all(k == "other" for k in kinds)  # neutral → taxable default
    # the sleeve's master sits at its latest as_of, so the gold adapter
    # projects it across the account's whole history.
    latest = conn.execute(
        "SELECT snapshot_at FROM accounts WHERE account_external_id='SVM-000001'"
    ).fetchone()[0]
    assert latest == date_to_epoch("2023-01-31")


def test_duplicate_option_descriptions_all_survive(tmp_path, monkeypatch):
    # Two short option legs share a description (strike is off-description) but
    # differ by OCC instrument_key; both must persist, so the negative legs
    # aren't collapsed and the signed total stays correct.
    canned = {"SVM-000099/s": {
        "family": P.FAMILY_BROKERAGE, "period_end": "2021-12-31",
        "stated_total": 890.0, "accounts": [
            {"account_external_id": "SVM-000099", "holdings": [
                {"description": "CALL (XYZ) WIDGET JAN 18 30",
                 "instrument_key": "XYZ300118C100", "quantity": -10.0,
                 "price": 5.0, "market_value": -50.0},
                {"description": "CALL (XYZ) WIDGET JAN 18 30",
                 "instrument_key": "XYZ300118C110", "quantity": -20.0,
                 "price": 3.0, "market_value": -60.0},
                {"description": "WIDGET INC", "instrument_key": "XYZ",
                 "quantity": 100.0, "price": 10.0, "market_value": 1000.0}]}]}}
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)
    db = tmp_path / "svb.db"
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    conn = sqlite3.connect(str(db))
    rows = conn.execute(
        "SELECT market_value FROM historical_position_snapshots "
        "WHERE account_external_id='SVM-000099' ORDER BY market_value").fetchall()
    assert len(rows) == 3, "all three legs must survive (no PK collapse)"
    assert sum(r[0] for r in rows) == 1000.0 - 50.0 - 60.0 == 890.0


def test_a_bond_keeps_its_terms_in_payload(tmp_path, monkeypatch):
    # The terms a bond's sub-lines state ride in the holding's payload, where
    # gold's yield pass reads them. Every value is invented.
    terms = {"interest_rate": 3.0, "maturity_date": "06/30/2027",
             "rating_moodys": "Aaa", "rating_sp": "AAA",
             "coupon_frequency": "SEMI-ANNUAL", "call": "CONTINUOUSLY CALLABLE"}
    canned = {"SVR-000000/s": {
        "family": P.FAMILY_BROKERAGE, "period_end": "2021-03-31",
        "stated_total": 95000.0, "accounts": [
            {"account_external_id": "SVR-000000", "holdings": [
                {"description": "EXAMPLE CORP NOTE", "instrument_key": "11111AAA1",
                 "quantity": 100000.0, "price": 95.0, "market_value": 95000.0,
                 **terms}]}]}}
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)
    db = tmp_path / "svb.db"
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    payload = json.loads(sqlite3.connect(str(db)).execute(
        "SELECT payload FROM historical_position_snapshots").fetchone()[0])
    assert {k: payload[k] for k in terms} == terms


# ============================================================
# Activity → transactions
# ============================================================

def _activity_row(**over):
    row = {"date": "2022-01-08", "section": P.SECTION_ADDITIONS,
           "account_type": "CASH", "verb": "WIRE TRANS TO BANK",
           "description": "WD00 000002 1 ST PTY TRF TO EXAMPLE",
           "quantity": None, "amount": -4000.0, "ordinal": 0}
    row.update(over)
    return row


def _with_activity(tmp_path, monkeypatch, rows, totals=None, account="SVM-000000"):
    canned = {"SVM-000000/a": {
        "family": P.FAMILY_BROKERAGE, "period_end": "2022-01-31",
        "stated_total": 0.0,
        "accounts": [{"account_external_id": account, "holdings": [],
                      "activity": rows, "activity_totals": totals or {}}]}}
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)
    db = tmp_path / "svb.db"
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    return sqlite3.connect(str(db))


def test_transactions_written_with_source_sign(tmp_path, monkeypatch):
    conn = _with_activity(tmp_path, monkeypatch, [
        _activity_row(),
        _activity_row(verb="WIRE TRANS FROM BANK", amount=1000.0,
                      description="WR00 000001", ordinal=1),
    ])
    rows = conn.execute(
        "SELECT kind, amount, json_extract(payload,'$.Action') "
        "FROM transactions ORDER BY amount").fetchall()
    # Both wires book as WIRE; the adapter reads the direction off the sign,
    # so the sign has to survive the parse intact in both directions.
    assert rows[0][0] == rows[1][0] == "WIRE"
    assert rows[0][1] == -4000.0
    assert rows[1][1] == 1000.0
    assert rows[0][2].startswith("WIRE TRANS TO BANK WD00")


def test_transaction_kind_map_covers_every_verb():
    """Every verb the parser can return has a gold-readable kind, and the
    corrections map to ADJUSTMENT rather than the kind they correct."""
    for verb in P._ACTIVITY_VERBS:
        assert verb in B._KIND_BY_VERB, verb
    # Each of these prints in the reverse of its obvious kind's direction;
    # the adapter reads an ADJUSTMENT's Action to book what it corrects.
    assert B._KIND_BY_VERB["ADJ NON-RESIDENT TAX"] == "ADJUSTMENT"
    assert B._KIND_BY_VERB["ADJ FOREIGN TAX PAID"] == "ADJUSTMENT"
    assert B._KIND_BY_VERB["DIVIDEND ADJUSTMENT"] == "ADJUSTMENT"
    assert B._KIND_BY_VERB["DIVIDEND CHARGED"] == "ADJUSTMENT"
    assert B._KIND_BY_VERB["CANCELLED BUY"] == "ADJUSTMENT"
    assert B._KIND_BY_VERB["CANCELLED SELL"] == "ADJUSTMENT"
    # The corporate actions name kinds the adapter reads as one.
    assert B._KIND_BY_VERB["NAME CHANGED"] == "NAME_CHANGE"
    assert B._KIND_BY_VERB["CONVERSION"] == "CONVERSION"
    assert B._KIND_BY_VERB["REVERSE SPLIT"] == "REVERSE_SPLIT"


def test_core_fund_rows_book_as_sweeps(tmp_path, monkeypatch):
    # The core-fund section reuses the blotter's verbs for what is really the
    # cash ↔ money-market sweep, so the section decides the kind.
    conn = _with_activity(tmp_path, monkeypatch, [
        _activity_row(section=P.SECTION_CORE_FUND, verb="YOU SOLD",
                      amount=900.0, quantity=-900.0, ordinal=0),
        _activity_row(section=P.SECTION_CORE_FUND, verb="REINVESTMENT",
                      amount=-100.0, quantity=100.0, ordinal=1),
    ])
    kinds = dict(conn.execute("SELECT kind, amount FROM transactions"))
    assert kinds == {"CASH_SWEEP_OUT": 900.0, "CASH_SWEEP_IN": -100.0}


def test_the_pending_sections_are_skipped(tmp_path, monkeypatch):
    """Both pending sections are projections that settle into a later
    statement, which books them again."""
    conn = _with_activity(tmp_path, monkeypatch, [
        _activity_row(section=P.SECTION_PENDING_DISTRIBUTIONS, verb="",
                      amount=175.0),
        _activity_row(section=P.SECTION_TRADES_PENDING, verb="BOUGHT",
                      amount=-800.0, ordinal=1),
    ])
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


def test_the_trade_blotter_is_booked(tmp_path, monkeypatch):
    """A buy and a sell are what moved the money inside the account. Left
    out, a sale at one custodian and the purchase it funded at another read
    as capital appearing from nowhere."""
    conn = _with_activity(tmp_path, monkeypatch, [
        _activity_row(section=P.SECTION_TRADES, verb="YOU BOUGHT",
                      amount=-4000.0, quantity=100.0),
        _activity_row(section=P.SECTION_TRADES, verb="YOU SOLD",
                      amount=6000.0, quantity=50.0, ordinal=1),
    ])
    rows = conn.execute(
        "SELECT kind, amount, quantity FROM transactions ORDER BY amount"
    ).fetchall()
    assert rows == [("BUY", -4000.0, 100.0), ("SELL", 6000.0, 50.0)]


def test_a_core_fund_sweep_is_not_a_trade(tmp_path, monkeypatch):
    """The same verbs appear in the core-fund section, where they are the
    account's cash <-> money-market sweep rather than a trade. The section is
    what tells them apart, so booking the blotter must not blur the two."""
    conn = _with_activity(tmp_path, monkeypatch, [
        _activity_row(section=P.SECTION_CORE_FUND, verb="YOU BOUGHT",
                      amount=-4000.0),
        _activity_row(section=P.SECTION_TRADES, verb="YOU BOUGHT",
                      amount=-4000.0, ordinal=1),
    ])
    kinds = sorted(k for (k,) in conn.execute("SELECT kind FROM transactions"))
    assert kinds == ["BUY", "CASH_SWEEP_IN"]


def _linking_archive(tmp_path, monkeypatch, *, stated_opening=0.0):
    """One statement of one account: a trade the holdings prove, a round
    trip in a security the account never held at a statement end, a dividend
    of the held security and a core-fund sweep. Dated 2099 so nothing can
    match a real row."""
    canned = {"SVM-000000/2099-01": {
        "family": P.FAMILY_BROKERAGE,
        "period_start": "2099-01-01", "period_end": "2099-01-31",
        "stated_opening": stated_opening, "stated_total": 1000.0,
        "accounts": [{
            "account_external_id": "SVM-000000",
            "holdings": [{"description": "EXAMPLE COMPANY CL A",
                          "instrument_key": "AAAA", "quantity": 10.0,
                          "price": 100.0, "market_value": 1000.0}],
            "activity": [
                _activity_row(date="2099-01-05", section=P.SECTION_TRADES,
                              verb="YOU BOUGHT", quantity=10.0,
                              description="EXAMPLE COMPANY CL A @ 100.00",
                              amount=-1000.0, ordinal=0),
                _activity_row(date="2099-01-06", section=P.SECTION_TRADES,
                              verb="YOU BOUGHT", quantity=5.0,
                              description="OTHER EXAMPLE INC COM",
                              amount=-500.0, ordinal=1),
                _activity_row(date="2099-01-07", section=P.SECTION_TRADES,
                              verb="YOU SOLD", quantity=-5.0,
                              description="OTHER EXAMPLE INC COM",
                              amount=510.0, ordinal=2),
                _activity_row(date="2099-01-20", section=P.SECTION_INCOME,
                              verb="DIVIDEND RECEIVED",
                              description="EXAMPLE COMPANY CL A",
                              amount=10.0, ordinal=3),
                _activity_row(date="2099-01-21", section=P.SECTION_CORE_FUND,
                              verb="REINVESTMENT", quantity=10.0,
                              description="EXAMPLE GOVERNMENT MONEY MARKET",
                              amount=-10.0, ordinal=4),
            ],
            "activity_totals": {}}]}}
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)
    db = tmp_path / "svb.db"
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    return sqlite3.connect(str(db))


def _links_by_verb_and_amount(conn):
    return {(verb, amount): (key, hint) for verb, amount, key, hint in conn.execute(
        "SELECT json_extract(payload,'$.Transaction'), amount, instrument_key, "
        "json_extract(payload,'$.InstrumentHint') FROM transactions")}


def test_a_trade_carries_the_key_its_holdings_prove(tmp_path, monkeypatch):
    got = _links_by_verb_and_amount(_linking_archive(tmp_path, monkeypatch))
    assert got[("YOU BOUGHT", -1000.0)] == ("AAAA", None)


def test_an_unproved_trade_states_what_it_was_looked_up_by(tmp_path, monkeypatch):
    got = _links_by_verb_and_amount(_linking_archive(tmp_path, monkeypatch))
    assert got[("YOU BOUGHT", -500.0)] == (None, "OTHEREXAMPLEINCCOM")
    assert got[("YOU SOLD", 510.0)] == (None, "OTHEREXAMPLEINCCOM")


def test_a_dividend_carries_the_key_of_the_one_holding_it_names(
        tmp_path, monkeypatch):
    # It moves no quantity to prove anything with; the one holding its name
    # fits is the statement's own answer.
    got = _links_by_verb_and_amount(_linking_archive(tmp_path, monkeypatch))
    assert got[("DIVIDEND RECEIVED", 10.0)] == ("AAAA", None)


def test_a_core_fund_sweep_is_neither_linked_nor_hinted(tmp_path, monkeypatch):
    # It moves the account's cash, not an investment.
    got = _links_by_verb_and_amount(_linking_archive(tmp_path, monkeypatch))
    assert got[("REINVESTMENT", -10.0)] == (None, None)


def test_only_a_stated_zero_opens_an_accounts_first_window(tmp_path, monkeypatch):
    got = _links_by_verb_and_amount(
        _linking_archive(tmp_path, monkeypatch, stated_opening=500.0))
    assert got[("YOU BOUGHT", -1000.0)] == (None, "EXAMPLECOMPANYCLA@100.00")


def test_linking_leaves_the_activity_ids_alone(tmp_path, monkeypatch):
    import hashlib

    conn = _linking_archive(tmp_path, monkeypatch)
    sha = hashlib.sha256(
        (tmp_path / "bronze" / "SVM-000000" / "2099-01.pdf").read_bytes()
    ).hexdigest()
    row = _activity_row(date="2099-01-05", section=P.SECTION_TRADES,
                        verb="YOU BOUGHT", quantity=10.0,
                        description="EXAMPLE COMPANY CL A @ 100.00",
                        amount=-1000.0, ordinal=0)
    (key,) = conn.execute("SELECT instrument_key FROM transactions "
                          "WHERE activity_id = ?",
                          (B.activity_id(sha, "SVM-000000", row),)).fetchone()
    assert key == "AAAA"


def test_the_build_reports_its_links_per_pass(tmp_path, monkeypatch, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="svb"):
        _linking_archive(tmp_path, monkeypatch)
    messages = [r.message for r in caplog.records]
    assert ("instrument links by quantity: 1 row(s) linked, 2 not "
            "[no candidate=2]") in messages
    assert "instrument links by name: 1 row(s) linked, 0 not []" in messages


def _built(tmp_path, monkeypatch, canned):
    """Build a canned archive whose statements are distinct documents, and
    return the brokerage silver."""
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)
    db = tmp_path / "svb.db"
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    return sqlite3.connect(str(db))


def _named(date, verb, section, amount, ordinal,
           description="EXAMPLE COMPANY CL A"):
    return _activity_row(date=date, section=section, verb=verb,
                         description=description, amount=amount,
                         ordinal=ordinal)


# One statement of one account holding one security: rows that name a
# security without moving any of it, and rows that name none.
_NAMED_ROWS = [
    _named("2099-01-15", "DIVIDEND RECEIVED", P.SECTION_INCOME, 10.0, 0),
    _named("2099-01-15", "NON-RESIDENT TAX", P.SECTION_TAXES_FEES, -3.0, 1),
    _named("2099-01-15", "IN LIEU OF FRX SHARE", P.SECTION_MISC, 4.0, 2),
    _named("2099-01-15", "DIVIDEND RECEIVED", P.SECTION_INCOME, 20.0, 3,
           description="OTHER EXAMPLE INC COM"),
    _named("2099-01-15", "FOREIGN TAX PAID", P.SECTION_TAXES_FEES, -2.0, 4,
           description="OTHER EXAMPLE INC COM"),
    _named("2099-01-15", "FEE PAID", P.SECTION_TAXES_FEES, -1.0, 5),
    _named("2099-01-15", "ADVISOR FEE DEDUCTED", P.SECTION_TAXES_FEES, -50.0,
           6, description="Advisor Fee"),
    _named("2099-01-15", "MARGIN INTEREST", P.SECTION_TAXES_FEES, -5.0, 7,
           description="@ 3.250%"),
    _named("2099-01-15", "TRANSFERRED TO", P.SECTION_ADDITIONS, -100.0, 8),
]


def _named_archive(tmp_path, monkeypatch):
    return _built(tmp_path, monkeypatch, {"SVM-000000/2099-01": _statement(
        "01", {"AAAA": 10.0}, _NAMED_ROWS)})


def test_a_withholding_and_a_cash_in_lieu_land_where_the_dividend_does(
        tmp_path, monkeypatch):
    got = _links_by_verb_and_amount(_named_archive(tmp_path, monkeypatch))
    assert got[("DIVIDEND RECEIVED", 10.0)] == ("AAAA", None)
    assert got[("NON-RESIDENT TAX", -3.0)] == ("AAAA", None)
    assert got[("IN LIEU OF FRX SHARE", 4.0)] == ("AAAA", None)


def test_a_named_row_its_statements_cannot_settle_states_its_name(
        tmp_path, monkeypatch):
    got = _links_by_verb_and_amount(_named_archive(tmp_path, monkeypatch))
    assert got[("DIVIDEND RECEIVED", 20.0)] == (None, "OTHEREXAMPLEINCCOM")
    assert got[("FOREIGN TAX PAID", -2.0)] == (None, "OTHEREXAMPLEINCCOM")


def test_a_row_that_names_no_security_is_never_looked_up(
        tmp_path, monkeypatch):
    # An account's own fees, a rate and a counterparty carry neither a key
    # nor a hint, so a hint always means a lookup that failed. A pass-through
    # fee is left out with them although it prints a security's name.
    got = _links_by_verb_and_amount(_named_archive(tmp_path, monkeypatch))
    for verb, amount in [("FEE PAID", -1.0), ("ADVISOR FEE DEDUCTED", -50.0),
                         ("MARGIN INTEREST", -5.0),
                         ("TRANSFERRED TO", -100.0)]:
        assert got[(verb, amount)] == (None, None), verb


def test_the_named_verbs_are_the_parsers_own():
    assert B._NAMED_VERBS <= set(P._ACTIVITY_VERBS)
    assert B._NAMED_VERBS == {
        "DIVIDEND RECEIVED", "DIVIDEND ADJUSTMENT", "INTEREST", "MUNI EXEMPT INT",
        "RETURN OF CAPITAL", "DISTRIBUTION", "LONG CAP GAIN", "SHORT CAP GAIN",
        "NON-RESIDENT TAX", "FOREIGN TAX PAID", "ADJ NON-RESIDENT TAX",
        "ADJ FOREIGN TAX PAID", "IN LIEU OF FRX SHARE"}


@pytest.mark.parametrize("verb, section", [
    ("DIVIDEND ADJUSTMENT", P.SECTION_INCOME),
    ("INTEREST", P.SECTION_INCOME),
    ("RETURN OF CAPITAL", P.SECTION_INCOME),
    ("DISTRIBUTION", P.SECTION_INCOME),
    ("ADJ NON-RESIDENT TAX", P.SECTION_TAXES_FEES),
    ("IN LIEU OF FRX SHARE", P.SECTION_MISC),
])
def test_every_named_verb_is_looked_up(tmp_path, monkeypatch, verb, section):
    got = _links_by_verb_and_amount(_built(tmp_path, monkeypatch, {
        "SVM-000000/2099-01": _statement("01", {"AAAA": 10.0}, [
            _named("2099-01-15", verb, section, 10.0, 0),
            _named("2099-01-16", verb, section, 20.0, 1,
                   description="OTHER EXAMPLE INC COM")])}))
    assert got[(verb, 10.0)] == ("AAAA", None)
    assert got[(verb, 20.0)] == (None, "OTHEREXAMPLEINCCOM")


def test_a_named_verb_that_moves_a_quantity_stays_in_the_proof(
        tmp_path, monkeypatch):
    # A distribution paid in shares moves a quantity, so the arithmetic
    # decides it: here it closes the holding together with the purchase.
    got = _links_by_verb_and_amount(_built(tmp_path, monkeypatch, {
        "SVM-000000/2099-01": _statement("01", {"AAAA": 110.0}, [
            _trade("2099-01-05", "YOU BOUGHT", 100.0, -10000.0, 0),
            _activity_row(date="2099-01-15", section=P.SECTION_MISC,
                          verb="DISTRIBUTION", quantity=10.0,
                          description="EXAMPLE COMPANY CL A", amount=0.5,
                          ordinal=1)])}))
    assert got[("DISTRIBUTION", 0.5)] == ("AAAA", None)
    assert got[("YOU BOUGHT", -10000.0)] == ("AAAA", None)


def test_a_named_row_with_no_name_is_never_looked_up(tmp_path, monkeypatch):
    got = _links_by_verb_and_amount(_built(tmp_path, monkeypatch, {
        "SVM-000000/2099-01": _statement("01", {"AAAA": 10.0}, [
            _named("2099-01-15", "DIVIDEND RECEIVED", P.SECTION_INCOME,
                   10.0, 0, description="")])}))
    assert got[("DIVIDEND RECEIVED", 10.0)] == (None, None)


def test_a_dividend_paid_after_the_sale_finds_its_security(
        tmp_path, monkeypatch):
    # The row's own date is what puts the sale within the pay lag.
    got = _links_by_verb_and_amount(_built(tmp_path, monkeypatch, {
        "SVM-000000/2099-01": _statement("01", {"AAAA": 10.0}, [
            _trade("2099-01-05", "YOU BOUGHT", 10.0, -1000.0, 0)]),
        "SVM-000000/2099-02": _statement("02", {}, [
            _trade("2099-02-10", "YOU SOLD", -10.0, 1000.0, 0)]),
        "SVM-000000/2099-03": _statement("03", {}, [
            _named("2099-03-15", "DIVIDEND RECEIVED", P.SECTION_INCOME,
                   10.0, 0)])}))
    assert got[("DIVIDEND RECEIVED", 10.0)] == ("AAAA", None)


def test_a_trades_date_reaches_the_name_pass(tmp_path, monkeypatch):
    # Renamed from a CUSIP to a ticker in March and bought again there: the
    # purchase's own date is what makes the ticker a recent proven key, so
    # the dividend links to it rather than contradicting the older one.
    got = _links_by_verb_and_amount(_built(tmp_path, monkeypatch, {
        "SVM-000000/2099-01": _statement("01", {"000000AA0": 10.0}, [
            _trade("2099-01-05", "YOU BOUGHT", 10.0, -1000.0, 0)]),
        "SVM-000000/2099-02": _statement("02", {}, [
            _trade("2099-02-10", "YOU SOLD", -10.0, 1000.0, 0)]),
        "SVM-000000/2099-03": _statement("03", {"AAAA": 10.0}, [
            _trade("2099-03-05", "YOU BOUGHT", 10.0, -1001.0, 0),
            _named("2099-03-15", "DIVIDEND RECEIVED", P.SECTION_INCOME,
                   10.0, 1)])}))
    assert got[("DIVIDEND RECEIVED", 10.0)] == ("AAAA", None)


def test_a_deposit_ledgers_interest_is_never_looked_up(tmp_path, monkeypatch):
    # The ledger's credits resolve to the brokerage's INTEREST verb, but name
    # no security.
    canned = {"Deposit 0000000000/2099-01-31": {
        "family": D.FAMILY_DEPOSIT,
        "period_start": "2099-01-01", "period_end": "2099-01-31",
        "accounts": [{
            "account_external_id": "0000000000",
            "holdings": [{"description": D.CASH_DESC, "instrument_key": None,
                          "quantity": None, "price": None,
                          "market_value": 100.0}],
            "activity": [{"date": "2099-01-31", "section": D.SECTION_LEDGER,
                          "account_type": "", "verb": "INTEREST",
                          "description": "INTEREST PAID", "quantity": None,
                          "amount": 1.0, "ordinal": 0}],
            "activity_totals": {}}]}}
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)
    db = tmp_path / "svb.db"
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    conn = sqlite3.connect(str(B.silver_paths(db)[D.FAMILY_DEPOSIT]))
    assert _links_by_verb_and_amount(conn) == {("INTEREST", 1.0): (None, None)}


def _trade(date, verb, quantity, amount, ordinal,
           description="EXAMPLE COMPANY CL A"):
    return _activity_row(date=date, section=P.SECTION_TRADES, verb=verb,
                         quantity=quantity, description=description,
                         amount=amount, ordinal=ordinal)


def _statement(month, holdings, activity):
    """A 2099 statement of SVM-000000 that opens where the last one closed."""
    return {
        "family": P.FAMILY_BROKERAGE,
        "period_start": f"2099-{month}-01",
        "period_end": f"2099-{month}-{calendar.monthrange(2099, int(month))[1]}",
        "stated_opening": 0.0 if month == "01" else None,
        "stated_total": sum(q * 100.0 for q in holdings.values()),
        "accounts": [{
            "account_external_id": "SVM-000000",
            "holdings": [{"description": "EXAMPLE COMPANY CL A",
                          "instrument_key": k, "quantity": q, "price": 100.0,
                          "market_value": q * 100.0}
                         for k, q in holdings.items()],
            "activity": activity, "activity_totals": {}}]}


def _build_statements(tmp_path, monkeypatch, canned):
    return _built(tmp_path, monkeypatch, canned).execute(
        "SELECT date(timestamp,'unixepoch'), kind, quantity, amount, "
        "instrument_key FROM transactions ORDER BY timestamp, amount").fetchall()


def test_a_corrected_booking_leaves_only_the_fill_booked_again(
        tmp_path, monkeypatch):
    # Booked, canceled and booked again on one statement: the account
    # bought once, so silver holds one purchase, which the holdings prove.
    got = _build_statements(tmp_path, monkeypatch, {"SVM-000000/2099-01": _statement(
        "01", {"AAAA": 10.0}, [
            _trade("2099-01-05", "YOU BOUGHT", 10.0, -1000.0, 0),
            _trade("2099-01-05", "CANCELLED BUY", -10.0, 1000.0, 1),
            _trade("2099-01-05", "YOU BOUGHT", 10.0, -1004.0, 2)])})
    assert got == [("2099-01-05", "BUY", 10.0, -1004.0, "AAAA")]


def test_a_booking_canceled_a_statement_later_is_left_out_too(
        tmp_path, monkeypatch, caplog):
    # Sold in February, canceled and sold again on March's statement, whose
    # holdings no longer carry the security.
    import logging

    canned = {
        "SVM-000000/2099-01": _statement("01", {"AAAA": 10.0}, [
            _trade("2099-01-05", "YOU BOUGHT", 10.0, -1000.0, 0)]),
        "SVM-000000/2099-02": _statement("02", {}, [
            _trade("2099-02-10", "YOU SOLD", -10.0, 1200.0, 0)]),
        "SVM-000000/2099-03": _statement("03", {}, [
            _trade("2099-02-10", "CANCELLED SELL", 10.0, -1200.0, 0),
            _trade("2099-02-10", "YOU SOLD", -10.0, 1200.0, 1)]),
    }
    with caplog.at_level(logging.INFO, logger="svb"):
        got = _build_statements(tmp_path, monkeypatch, canned)
    assert got == [("2099-01-05", "BUY", 10.0, -1000.0, "AAAA"),
                   ("2099-02-10", "SELL", -10.0, 1200.0, "AAAA")]
    assert any("canceled trades: 1 booking(s) left out" in r.message
               for r in caplog.records)
    assert any("instrument links by quantity: 2 row(s) linked, 0 not"
               in r.message for r in caplog.records)


def test_a_cancellation_whose_booking_is_not_in_the_archive_is_kept(
        tmp_path, monkeypatch, caplog):
    import logging

    with caplog.at_level(logging.WARNING, logger="svb"):
        got = _build_statements(tmp_path, monkeypatch, {
            "SVM-000000/2099-01": _statement("01", {}, [
                _trade("2099-01-05", "CANCELLED SELL", 10.0, -1200.0, 0),
                # A booking the other way is not the one canceled.
                _trade("2099-01-06", "YOU BOUGHT", 10.0, -1200.0, 1),
                _trade("2099-01-07", "YOU SOLD", -10.0, 1200.0, 2)])})
    assert [kind for _, kind, *_ in got] == ["ADJUSTMENT", "BUY", "SELL"]
    assert any("cancels no booking" in r.message for r in caplog.records)


def _cash(date, section, verb, description, amount, ordinal):
    return _activity_row(date=date, section=section, verb=verb,
                         description=description, amount=amount,
                         ordinal=ordinal)


def _book(tmp_path, monkeypatch, canned):
    return _built(tmp_path, monkeypatch, canned).execute(
        "SELECT date(timestamp,'unixepoch'), kind, amount, "
        "json_extract(payload,'$.Transaction') FROM transactions "
        "ORDER BY timestamp, kind, amount").fetchall()


def test_a_reversed_dividend_and_its_withholding_count_once(
        tmp_path, monkeypatch, caplog):
    # January books the dividend and its withholding; February's statement
    # reverses both under their original date and books them again. The
    # account was paid once, so silver holds one dividend and one tax.
    import logging

    inc, tax = P.SECTION_INCOME, P.SECTION_TAXES_FEES
    canned = {
        "SVM-000000/2099-01": _statement("01", {}, [
            _cash("2099-01-15", inc, "DIVIDEND RECEIVED", "EXAMPLE ADR", 64.0, 0),
            _cash("2099-01-15", tax, "FOREIGN TAX PAID", "EXAMPLE ADR", -9.6, 1)]),
        "SVM-000000/2099-02": _statement("02", {}, [
            _cash("2099-01-15", inc, "DIVIDEND ADJUSTMENT", "EXAMPLE ADR", -64.0, 0),
            _cash("2099-01-15", inc, "DIVIDEND RECEIVED", "EXAMPLE ADR", 64.0, 1),
            _cash("2099-01-15", tax, "ADJ FOREIGN TAX PAID", "EXAMPLE ADR", 9.6, 2),
            _cash("2099-01-15", tax, "FOREIGN TAX PAID", "EXAMPLE ADR", -9.6, 3)]),
    }
    with caplog.at_level(logging.INFO, logger="svb"):
        got = _book(tmp_path, monkeypatch, canned)
    assert got == [("2099-01-15", "DIVIDEND", 64.0, "DIVIDEND RECEIVED"),
                   ("2099-01-15", "TAX", -9.6, "FOREIGN TAX PAID")]
    assert any("reversed bookings: 2 left out" in r.message for r in caplog.records)


def test_a_reversal_pairs_only_with_the_booking_it_names(tmp_path, monkeypatch,
                                                         caplog):
    # Another security's dividend, or the same amount under another verb, is
    # not the booking reversed; a reversal that finds none is booked as
    # printed and said so.
    import logging

    inc = P.SECTION_INCOME
    with caplog.at_level(logging.INFO, logger="svb"):
        got = _book(tmp_path, monkeypatch, {
            "SVM-000000/2099-01": _statement("01", {}, [
                _cash("2099-01-15", inc, "DIVIDEND RECEIVED", "OTHER ADR", 64.0, 0),
                _cash("2099-01-15", inc, "INTEREST", "EXAMPLE ADR", 64.0, 1),
                _cash("2099-01-16", inc, "DIVIDEND ADJUSTMENT", "EXAMPLE ADR",
                      -64.0, 2)])})
    assert [kind for _, kind, *_ in got] == ["DIVIDEND", "INTEREST", "ADJUSTMENT"]
    assert any("undoing no single booking: 1" in r.message for r in caplog.records)


def test_a_verbless_other_activity_row_reverses_the_booking_of_its_date(
        tmp_path, monkeypatch, caplog):
    # A withholding the broker reclassifies: booked in March, credited back
    # two statements later as a verbless Other Activity row printed under
    # the original date and another name, and booked again later still.
    # One tax.
    import logging

    tax, other = P.SECTION_TAXES_FEES, P.SECTION_OTHER
    canned = {
        "SVM-000000/2099-03": _statement("03", {}, [
            _cash("2099-03-10", tax, "NON-RESIDENT TAX", "EXAMPLE PARTNERS WHT",
                  -37.0, 0)]),
        "SVM-000000/2099-05": _statement("05", {}, [
            _cash("2099-03-10", other, "", "EXAMPLE PARTNERS L P", 37.0, 0)]),
        "SVM-000000/2099-09": _statement("09", {}, [
            _cash("2099-03-10", tax, "NON-RESIDENT TAX", "EXAMPLE PARTNERS L P",
                  -37.0, 0)]),
    }
    with caplog.at_level(logging.WARNING, logger="svb"):
        got = _book(tmp_path, monkeypatch, canned)
    assert got == [("2099-03-10", "TAX", -37.0, "NON-RESIDENT TAX")]
    # Explained, so not reported as a row with no verb.
    assert not any("no recognized transaction verb" in r.message
                   for r in caplog.records)


def test_a_fee_refunded_in_full_leaves_with_its_refund(tmp_path, monkeypatch,
                                                       caplog):
    # The refund prints in its own wording, naming neither the fee's
    # security nor its label, so only the amount finds the fee. A partial
    # refund undoes no fee and is booked as printed.
    import logging

    tax = P.SECTION_TAXES_FEES
    with caplog.at_level(logging.WARNING, logger="svb"):
        got = _book(tmp_path, monkeypatch, {
            "SVM-000000/2099-05": _statement("05", {}, [
                _cash("2099-05-03", tax, "FEE PAID", "FEE CHARGE ADVISOR FEE",
                      -600.0, 0),
                _cash("2099-05-04", tax, "FEE PAID", "FEE CHARGE ADVISOR FEE",
                      -900.0, 1)]),
            "SVM-000000/2099-08": _statement("08", {}, [
                _cash("2099-08-02", tax, "ADJUSTMENT",
                      "FEE REVERSAL-EXAMPLE ADVR FEE", 600.0, 0),
                _cash("2099-08-02", tax, "ADJUSTMENT",
                      "FEE REVERSAL-EXAMPLE ERR-FEE", 300.0, 1)])})
    assert got == [("2099-05-04", "FEE", -900.0, "FEE PAID"),
                   ("2099-08-02", "ADJUSTMENT", 300.0, "ADJUSTMENT")]
    # A fee refund that finds nothing is a partial refund, not an anomaly.
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_the_statements_income_verbs_book_as_income(tmp_path, monkeypatch):
    inc = P.SECTION_INCOME
    got = _book(tmp_path, monkeypatch, {
        "SVM-000000/2099-01": _statement("01", {}, [
            _cash("2099-01-02", inc, "MUNI EXEMPT INT", "EXAMPLE ST GO BDS", 1500.0, 0),
            _cash("2099-01-03", inc, "LONG CAP GAIN", "EXAMPLE GLOBAL FUND", 900.0, 1),
            _cash("2099-01-03", inc, "SHORT CAP GAIN", "EXAMPLE GLOBAL FUND", 90.0, 2)])})
    assert got == [("2099-01-02", "INTEREST", 1500.0, "MUNI EXEMPT INT"),
                   ("2099-01-03", "DISTRIBUTION", 90.0, "SHORT CAP GAIN"),
                   ("2099-01-03", "DISTRIBUTION", 900.0, "LONG CAP GAIN")]


def test_undated_and_verbless_rows_are_not_booked(tmp_path, monkeypatch, caplog):
    import logging

    with caplog.at_level(logging.WARNING, logger="svb"):
        conn = _with_activity(tmp_path, monkeypatch, [
            _activity_row(date=None, verb="", section=P.SECTION_INCOME,
                          description="Corporate Accrued Interest Earned",
                          amount=50.0),
            _activity_row(verb="", section=P.SECTION_INCOME,
                          description="EXAMPLE TREAS BILLS ZERO",
                          amount=7000.0, ordinal=1),
        ])
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0
    # The verbless dated row is reported by statement name rather than guessed at.
    assert any("no recognized transaction verb" in r.message
               for r in caplog.records)


def test_activity_id_is_deterministic_and_ordinal_separated():
    sha = "0" * 64
    a = _activity_row(verb="TRANSFERRED FROM", amount=2000.0, ordinal=3)
    b = _activity_row(verb="TRANSFERRED FROM", amount=2000.0, ordinal=4)
    assert B.activity_id(sha, "SVM-000000", a) == B.activity_id(sha, "SVM-000000", a)
    # Same day, same counterparty, same amount — only the page position differs.
    assert B.activity_id(sha, "SVM-000000", a) != B.activity_id(sha, "SVM-000000", b)
    assert B.activity_id(sha, "SVM-000001", a) != B.activity_id(sha, "SVM-000000", a)
    assert B.activity_id(sha, "SVM-000000", a).startswith("svb-")


def test_same_day_duplicate_transfers_both_survive(tmp_path, monkeypatch):
    conn = _with_activity(tmp_path, monkeypatch, [
        _activity_row(verb="TRANSFERRED FROM", amount=2000.0,
                      description="VS SV M-0000 00-1", ordinal=0),
        _activity_row(verb="TRANSFERRED FROM", amount=2000.0,
                      description="VS SV M-0000 00-1", ordinal=1),
    ])
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 2


def test_reconcile_activity_reports_a_section_that_does_not_add_up():
    parsed = {"accounts": [{
        "account_external_id": "SVM-000000",
        "activity": [_activity_row(amount=-4000.0)],
        "activity_totals": {P.SECTION_ADDITIONS: -4000.0},
    }]}
    assert B.reconcile_activity(parsed) == []
    parsed["accounts"][0]["activity_totals"][P.SECTION_ADDITIONS] = -4500.0
    msgs = B.reconcile_activity(parsed)
    assert len(msgs) == 1
    assert msgs[0].startswith("account …0000 additions_withdrawals")
    assert "SVM-000000" not in msgs[0] and "4500" not in msgs[0]


def test_holdings_that_miss_the_stated_total_are_reported(tmp_path,
                                                         monkeypatch, caplog):
    import logging

    canned = {"SVM-000000/2021-12-31": {
        **_CANNED["SVM-000000/2021-12-31"], "stated_total": 4321.0}}
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)
    with caplog.at_level(logging.WARNING, logger="svb"):
        B.build(tmp_path / "svb.db", bronze, signatures=(),
                migrations_dir=MIGRATIONS, cache_dir=None, max_workers=1)
    lines = [r.getMessage() for r in caplog.records
             if "holdings do not reconcile" in r.getMessage()]
    assert lines == ["holdings do not reconcile in 2021-12-31.pdf — the "
                     "holdings do not sum to the portfolio total the "
                     "statement states"]
    assert B.reconcile_holdings(_CANNED["SVM-000000/2021-12-31"]) == []
    # No holdings: a stated zero or a lost table, which the carry-forward
    # and the zero rule handle.
    assert B.reconcile_holdings(_CANNED["SVM-000001/2022-12-31"]) == []


_ONE_STATEMENT = {
    "family": P.FAMILY_BROKERAGE, "period_start": "2022-01-01",
    "period_end": "2022-01-31", "stated_total": 50.0,
    "accounts": [{"account_external_id": "SVM-000000",
                  "holdings": [{"description": "AAAA EQUITY",
                                "instrument_key": "AAAA", "quantity": 10.0,
                                "price": 5.0, "market_value": 50.0}],
                  "activity": [_activity_row(date="2022-01-08")],
                  "activity_totals": {}}],
}


def test_a_statement_filed_twice_in_other_bytes_books_once(
        tmp_path, monkeypatch, caplog):
    import logging

    canned = {"a/statement": _ONE_STATEMENT, "b/statement copy": _ONE_STATEMENT}
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)
    with caplog.at_level(logging.INFO, logger="svb"):
        B.build(tmp_path / "svb.db", bronze, signatures=(),
                migrations_dir=MIGRATIONS, cache_dir=None, max_workers=1)
    conn = sqlite3.connect(str(tmp_path / "svb.db"))
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
    assert ("statement copy.pdf repeats statement.pdf, the same statement in "
            "other bytes; the copy is left out") in caplog.text
    assert "copy=1" in caplog.text


def test_two_files_that_state_one_period_differently_are_named(
        tmp_path, monkeypatch, caplog):
    # Nothing says which one stands, so both load and the build says so.
    import logging

    other = {**_ONE_STATEMENT, "stated_total": 60.0}
    canned = {"a/statement": _ONE_STATEMENT, "b/corrected": other}
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)
    with caplog.at_level(logging.WARNING, logger="svb"):
        B.build(tmp_path / "svb.db", bronze, signatures=(),
                migrations_dir=MIGRATIONS, cache_dir=None, max_workers=1)
    conn = sqlite3.connect(str(tmp_path / "svb.db"))
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 2
    assert ("statement.pdf and corrected.pdf both state account …0000 for "
            "the period ending 2022-01-31; both are loaded") in caplog.text
    assert "SVM-000000" not in caplog.text


@pytest.mark.parametrize("verb, quantity, amount", [
    ("INTER BROKER DELIVER", -10.0, -1000.0),
    ("INTER BROKER RECEIVE", 10.0, 1000.0),
    ("INTER BROKER DEBIT", None, -500.0),
    ("INTER BROKER CREDIT", None, 500.0),
])
def test_inter_broker_rows_keep_their_sign(tmp_path, monkeypatch, verb,
                                           quantity, amount):
    # Gold reads a transfer's direction off the quantity's sign when shares
    # moved, else off the amount's: neither may flip on the way to silver.
    conn = _with_activity(tmp_path, monkeypatch, [_activity_row(
        section=P.SECTION_MISC, verb=verb, description="EXAMPLE CO",
        quantity=quantity, amount=amount)])
    assert conn.execute("SELECT kind, quantity, amount FROM transactions"
                        ).fetchall() == [("TRANSFER", quantity, amount)]


def test_deposit_balance_becomes_a_cash_row(tmp_path, monkeypatch):
    conn = _build_all(tmp_path, monkeypatch)[D.FAMILY_DEPOSIT]
    row = conn.execute(
        "SELECT description, market_value, instrument_key FROM "
        "historical_position_snapshots WHERE account_external_id='0000000000'"
    ).fetchone()
    assert row == (D.CASH_DESC, 1500.0, None)


def test_deposit_ledger_books_by_the_column_it_landed_in(tmp_path, monkeypatch):
    conn = _build_all(tmp_path, monkeypatch)[D.FAMILY_DEPOSIT]
    rows = conn.execute(
        "SELECT kind, amount FROM transactions "
        "WHERE account_external_id='0000000000' ORDER BY amount").fetchall()
    assert rows == [("WITHDRAWAL", -500.0), ("DEPOSIT", 2000.0)]


def test_mortgage_principal_is_carried_negative(tmp_path, monkeypatch):
    # The fidelity adapter passes market_value through unchanged, so a
    # liability that arrives positive reads as an asset of the same size.
    conn = _build_all(tmp_path, monkeypatch)[D.FAMILY_MORTGAGE]
    row = conn.execute(
        "SELECT description, market_value FROM historical_position_snapshots "
        "WHERE account_external_id='0000000002'").fetchone()
    assert row == (D.LOAN_DESC, -900000.0)


def _loan_and_ledger(tmp_path, monkeypatch, ledger_descriptions,
                     loans=("0000000002",), refused=(),
                     section=D.SECTION_LEDGER):
    """A deposit statement whose activity rows, in ``section``, carry the
    given descriptions, and one mortgage statement per loan number, dated
    2099; the parser refuses the loans in ``refused``. Returns the deposit
    and mortgage silvers."""
    canned = {"Deposit 0000000000/2099-02-28": {
        "family": D.FAMILY_DEPOSIT,
        "period_start": "2099-02-01", "period_end": "2099-02-28",
        "accounts": [{
            "account_external_id": "0000000000",
            "holdings": [{"description": D.CASH_DESC, "instrument_key": None,
                          "quantity": None, "price": None,
                          "market_value": 100.0}],
            "activity": [{"date": "2099-02-14", "section": section,
                          "account_type": "", "verb": "WITHDRAWAL",
                          "description": d, "quantity": None,
                          "amount": -10.0 - i, "ordinal": i}
                         for i, d in enumerate(ledger_descriptions)],
            "activity_totals": {}}]}}
    for loan in (*loans, *refused):
        account = {"account_external_id": loan,
                   "holdings": [{"description": D.LOAN_DESC,
                                 "instrument_key": None, "quantity": None,
                                 "price": None, "market_value": -1000.0}],
                   "activity": [], "activity_totals": {}}
        if loan in refused:
            account.update(holdings=[],
                           _error="unreadable: outstanding principal")
        canned[f"Mortgage {loan}/2099-02-14"] = {
            "family": D.FAMILY_MORTGAGE,
            "period_start": "2099-02-14", "period_end": "2099-02-14",
            "accounts": [account]}
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)
    db = tmp_path / "svb.db"
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    paths = B.silver_paths(db)
    return (sqlite3.connect(str(paths[D.FAMILY_DEPOSIT])),
            sqlite3.connect(str(paths[D.FAMILY_MORTGAGE])))


def _counter_accounts(conn):
    return {d: c for d, c in conn.execute(
        "SELECT json_extract(payload,'$.Description'), "
        "json_extract(payload,'$.counter_account') FROM transactions")}


def test_a_loans_row_is_dated_the_morning_after_its_statement(
        tmp_path, monkeypatch):
    # The statement's balance is the end of its date, after that day's
    # payments; gold's mortgage split reads a loan's row as the balance
    # before the day's installments, so the loan's row is the next day's.
    deposit, mortgage = _loan_and_ledger(tmp_path, monkeypatch, [])
    (loan_day,) = mortgage.execute(
        "SELECT date(as_of_date, 'unixepoch') FROM "
        "historical_position_snapshots").fetchone()
    (cash_day,) = deposit.execute(
        "SELECT date(as_of_date, 'unixepoch') FROM "
        "historical_position_snapshots").fetchone()
    assert (loan_day, cash_day) == ("2099-02-15", "2099-02-28")


def test_a_ledger_row_naming_the_archives_loan_states_it(tmp_path, monkeypatch):
    deposit, _ = _loan_and_ledger(tmp_path, monkeypatch, [
        "IB TFR TO MLXXXXXX0002 #", "PAYMENT TO LOAN : ML XXXXXX0002",
        "ML*0002 PO EXCESS FUNDS", "IB TFR TO MLXXXXXX0007 #",
        "EXAMPLE PAYEE 0002"])
    assert _counter_accounts(deposit) == {
        "IB TFR TO MLXXXXXX0002 #": "0000000002",
        "PAYMENT TO LOAN : ML XXXXXX0002": "0000000002",
        "ML*0002 PO EXCESS FUNDS": "0000000002",
        "IB TFR TO MLXXXXXX0007 #": None,   # no such loan in the archive
        "EXAMPLE PAYEE 0002": None,         # no loan reference at all
    }


def test_four_digits_two_loans_share_name_neither(tmp_path, monkeypatch):
    deposit, _ = _loan_and_ledger(
        tmp_path, monkeypatch, ["IB TFR TO MLXXXXXX0002 #"],
        loans=("0000000002", "1000000002"))
    assert _counter_accounts(deposit) == {"IB TFR TO MLXXXXXX0002 #": None}


def test_a_refused_loan_statement_takes_no_share_of_its_digits(
        tmp_path, monkeypatch):
    # A refused statement never reaches silver, so a misread loan number on
    # it must not make the real loan's four digits ambiguous.
    deposit, mortgage = _loan_and_ledger(
        tmp_path, monkeypatch, ["IB TFR TO MLXXXXXX0002 #"],
        refused=("1000000002",))
    assert mortgage.execute(
        "SELECT DISTINCT account_external_id FROM "
        "historical_position_snapshots").fetchall() == [("0000000002",)]
    assert _counter_accounts(deposit) == {
        "IB TFR TO MLXXXXXX0002 #": "0000000002"}


def test_only_a_standalone_masked_loan_reference_names_a_loan(
        tmp_path, monkeypatch):
    # A prefix glued to ML, a fifth digit, an unmasked number, an amount's
    # decimals, and the deposit account's own digits all name nothing.
    deposit, _ = _loan_and_ledger(tmp_path, monkeypatch, [
        "XML 0002", "AML*0002", "ML*00021", "ML 0002", "ML X 0002.50",
        "ML*0000"])
    assert set(_counter_accounts(deposit).values()) == {None}


def test_a_loan_reference_outside_the_deposit_ledger_names_nothing(
        tmp_path, monkeypatch):
    deposit, _ = _loan_and_ledger(tmp_path, monkeypatch, ["ML*0002"],
                                  section=P.SECTION_ADDITIONS)
    assert _counter_accounts(deposit) == {"ML*0002": None}


def test_a_refused_section_reaches_silver_as_nothing(tmp_path, monkeypatch):
    conn = _build_all(tmp_path, monkeypatch)[D.FAMILY_DEPOSIT]
    for table in ("historical_position_snapshots", "transactions"):
        assert conn.execute(
            f"SELECT COUNT(*) FROM {table} "
            "WHERE account_external_id='0000000001'").fetchone()[0] == 0


def test_unreadable_sections_are_named_for_the_build_to_report():
    parsed = {"accounts": [
        {"account_external_id": "0000000001", "_error": "it did not close"},
        {"account_external_id": "0000000000", "holdings": []},
    ]}
    # Terminal output gets pasted: the account reads as its last four.
    assert B.unreadable_sections(parsed) == ["…0001: it did not close"]


def test_derived_marks_fill_the_archive_gaps(tmp_path, monkeypatch):
    """A month the archive misses for one account but covers for its peers
    reads as that account's closure, so its value drops to zero. The
    workbook's mark for that month is what fills it — marked at row level, so
    it is never mistaken for a statement's."""
    canned = {
        "SVM-000000/2022-01-31": {
            "family": P.FAMILY_BROKERAGE, "period_end": "2022-01-31",
            "stated_total": 10.0, "accounts": [
                {"account_external_id": "SVM-000000", "holdings": [
                    {"description": "AAAA", "instrument_key": "AAAA",
                     "market_value": 10.0}]}]},
        "SVM-000000/2022-03-31": {
            "family": P.FAMILY_BROKERAGE, "period_end": "2022-03-31",
            "stated_total": 30.0, "accounts": [
                {"account_external_id": "SVM-000000", "holdings": [
                    {"description": "AAAA", "instrument_key": "AAAA",
                     "market_value": 30.0}]}]},
    }
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)

    def _period(end, value):
        return B.derived_marks.StatedPeriod(
            "SVM-000000", end[:8] + "01", end, None, value, None, None,
            None, None, None, {})
    reads = []

    def _read(path):
        reads.append(path)
        return [_period("2022-02-28", 20.0),
                # Outside the covered span: must not extend the series.
                _period("2022-04-30", 40.0)]
    monkeypatch.setattr(B.derived_marks, "read_stated_periods", _read)
    workbook = tmp_path / "marks.xlsx"
    workbook.write_bytes(b"read_stated_periods is patched")
    db = tmp_path / "svb.db"
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1, workbook=workbook)
    conn = sqlite3.connect(str(db))
    rows = conn.execute(
        "SELECT as_of_date, market_value, description, source_sha256 FROM "
        "historical_position_snapshots ORDER BY as_of_date").fetchall()
    assert [(r[1], r[3] == DERIVED_SHA) for r in rows] == [
        (10.0, False), (20.0, True), (30.0, False)]
    assert rows[1][2] == B.derived_marks.DERIVED_DESC
    # One read serves both the marks and the stated periods.
    assert reads == [workbook]


def test_a_derived_marks_flag_that_names_no_file_stops_the_load(tmp_path):
    with pytest.raises(SystemExit, match="--derived-marks names no file"):
        B.main(["--silver-db", str(tmp_path / "svb.db"),
                "--bronze-dir", str(tmp_path / "bronze"),
                "--derived-marks", str(tmp_path / "marks.xslx")])


def test_a_workbook_is_optional(tmp_path, monkeypatch):
    # Absent means the archive stands on its statements alone.
    conn = _build(tmp_path, monkeypatch)
    assert conn.execute(
        "SELECT COUNT(*) FROM historical_position_snapshots "
        "WHERE source_sha256=?", (DERIVED_SHA,)).fetchone()[0] == 0


_GAP_ARCHIVE = {
    "SVM-000000/2022-01-31": {
        "family": P.FAMILY_BROKERAGE, "period_end": "2022-01-31",
        "stated_total": 10.0, "accounts": [
            {"account_external_id": "SVM-000000", "holdings": [
                {"description": "AAAA", "instrument_key": "AAAA",
                 "market_value": 10.0}]}]},
    "SVM-000000/2022-03-31": {
        "family": P.FAMILY_BROKERAGE, "period_end": "2022-03-31",
        "stated_total": 30.0, "accounts": [
            {"account_external_id": "SVM-000000", "holdings": [
                {"description": "AAAA", "instrument_key": "AAAA",
                 "market_value": 30.0}]}]},
}


_WORKBOOK_ROWS = {
    "M000000": [
        [datetime(2022, 1, 1), 0.0, 10.0, 0, 10.0, 0, 0, 0],
        [datetime(2022, 2, 1), 10.0, 20.0, 0, 5.0, 5.0, 1.0, "-"],
        [datetime(2022, 3, 1), 20.0, 30.0, 0, 0, 10.0, None, 1.0],
        # Past the archive's last statement: stated, never a mark.
        [datetime(2022, 4, 1), 30.0, 40.0, 0, 0, 10.0, 0, 0],
    ],
    "Summary": [[datetime(2022, 1, 1), 1.0, 1.0, 0, 0, 0, 0, 0]],
}


def _build_with_workbook(tmp_path, monkeypatch, canned):
    bronze = _write_bronze(tmp_path, canned)
    _patch_parsers(monkeypatch, bronze, canned)
    workbook = _full_workbook(tmp_path / "marks.xlsx", _WORKBOOK_ROWS)
    db = tmp_path / "svb.db"
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1, workbook=workbook)
    return db, workbook


def test_every_workbook_row_is_a_stated_period(tmp_path, monkeypatch):
    import hashlib
    db, workbook = _build_with_workbook(tmp_path, monkeypatch, _GAP_ARCHIVE)
    conn = sqlite3.connect(str(db))
    rows = conn.execute(
        "SELECT period_start, period_end, account_external_id, "
        "beginning_value, ending_value, accrual, net_additions, net_gain, "
        "income, fees, currency, source_sha256, payload "
        "FROM stated_periods ORDER BY period_end").fetchall()
    sha = hashlib.sha256(workbook.read_bytes()).hexdigest()
    # Every row, the covered months and the one past the archive alike.
    assert [r[:11] for r in rows] == [
        (date_to_epoch("2022-01-01"), date_to_epoch("2022-01-31"),
         "SVM-000000", 0.0, 10.0, 0.0, 10.0, 0.0, 0.0, 0.0, "USD"),
        (date_to_epoch("2022-02-01"), date_to_epoch("2022-02-28"),
         "SVM-000000", 10.0, 20.0, 0.0, 5.0, 5.0, 1.0, None, "USD"),
        (date_to_epoch("2022-03-01"), date_to_epoch("2022-03-31"),
         "SVM-000000", 20.0, 30.0, 0.0, 0.0, 10.0, None, 1.0, "USD"),
        (date_to_epoch("2022-04-01"), date_to_epoch("2022-04-30"),
         "SVM-000000", 30.0, 40.0, 0.0, 0.0, 10.0, 0.0, 0.0, "USD"),
    ]
    assert {r[11] for r in rows} == {sha}
    assert json.loads(rows[1][12]) == {
        "Date": "2022-02-01", "BMV": 10, "EMV": 20, "Accrual": 0,
        "Net Additions": 5, "Net Gain": 5, "Income": 1, "Fees": "-"}


def test_stated_periods_leave_the_gap_fill_alone(tmp_path, monkeypatch):
    # The same workbook fills the one interior gap, from its ending value,
    # exactly as a workbook of marks alone does; no stated period becomes a
    # transaction.
    db, _ = _build_with_workbook(tmp_path, monkeypatch, _GAP_ARCHIVE)
    conn = sqlite3.connect(str(db))
    rows = conn.execute(
        "SELECT as_of_date, market_value, description, source_sha256 FROM "
        "historical_position_snapshots ORDER BY as_of_date").fetchall()
    assert [(r[0], r[1], r[3] == DERIVED_SHA) for r in rows] == [
        (date_to_epoch("2022-01-31"), 10.0, False),
        (date_to_epoch("2022-02-28"), 20.0, True),
        (date_to_epoch("2022-03-31"), 30.0, False)]
    assert rows[1][2] == B.derived_marks.DERIVED_DESC
    assert conn.execute(
        "SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


def test_stated_periods_reach_the_brokerage_db_only(tmp_path, monkeypatch):
    db, _ = _build_with_workbook(tmp_path, monkeypatch, _CANNED)
    conns = {family: sqlite3.connect(str(path))
             for family, path in B.silver_paths(db).items()}
    count = {family: conn.execute(
                 "SELECT COUNT(*) FROM stated_periods").fetchone()[0]
             for family, conn in conns.items()}
    assert count == {P.FAMILY_BROKERAGE: 4, D.FAMILY_DEPOSIT: 0,
                     D.FAMILY_MORTGAGE: 0}


def test_a_month_stated_twice_keeps_the_later_row(tmp_path, monkeypatch,
                                                  caplog):
    import logging
    bronze = _write_bronze(tmp_path, _GAP_ARCHIVE)
    _patch_parsers(monkeypatch, bronze, _GAP_ARCHIVE)
    workbook = _full_workbook(tmp_path / "marks.xlsx", {"M000000": [
        [datetime(2022, 2, 1), 10.0, 20.0, 0, 5.0, 5.0, 1.0, 0],
        [datetime(2022, 2, 15), 11.0, 21.0, 0, 6.0, 4.0, 2.0, 1.0],
    ]})
    db = tmp_path / "svb.db"
    with caplog.at_level(logging.WARNING, logger="svb"):
        B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
                cache_dir=None, max_workers=1, workbook=workbook)
    conn = sqlite3.connect(str(db))
    assert conn.execute(
        "SELECT period_start, period_end, beginning_value, ending_value, "
        "net_additions, net_gain, income, fees FROM stated_periods"
    ).fetchall() == [
        (date_to_epoch("2022-02-15"), date_to_epoch("2022-02-28"),
         11.0, 21.0, 6.0, 4.0, 2.0, 1.0)]
    # The account is named by its last four, never by its id.
    assert ("stated period …0000 2022-02-28 appears twice; the later "
            "row stands") in caplog.text
    assert "SVM-000000" not in caplog.text


def test_no_workbook_states_no_period(tmp_path, monkeypatch):
    conn = _build(tmp_path, monkeypatch)
    assert conn.execute(
        "SELECT COUNT(*) FROM stated_periods").fetchone()[0] == 0


def test_the_build_counts_its_stated_periods(tmp_path, monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="svb")
    _build_with_workbook(tmp_path, monkeypatch, _GAP_ARCHIVE)
    assert "stated periods: 4 row(s) from marks.xlsx" in caplog.text
    assert "1 derived mark(s), 4 stated period(s)" in caplog.text


def test_dump_run_marker_is_written(tmp_path, monkeypatch):
    # The fidelity gold adapter keys its change-trigger on dump_runs, so a
    # historical-only silver needs this marker for `wealthdb load` to see it.
    conn = _build(tmp_path, monkeypatch)
    run = conn.execute(
        "SELECT snapshot_at, run_dir, mode, silver_schema_version "
        "FROM dump_runs").fetchall()
    applied = conn.execute(
        "SELECT MAX(silver_schema_version) FROM schema_meta").fetchone()[0]
    assert run == [(date_to_epoch("2023-01-31"), "svb-sleeves-build",
                    "historical", applied)]


def test_statements_state_no_cost_basis(tmp_path, monkeypatch):
    # The shared schema has the basis columns; these statements print no
    # basis, so every row leaves them NULL rather than 0.
    conn = _build(tmp_path, monkeypatch)
    rows, basis, gain = conn.execute(
        "SELECT COUNT(*), COUNT(cost_basis), COUNT(unrealized_gain_loss) "
        "FROM historical_position_snapshots").fetchone()
    assert rows > 0 and (basis, gain) == (0, 0)
    assert conn.execute("SELECT COUNT(*) FROM closed_lots").fetchone()[0] == 0


# ============================================================
# Rebuild determinism and the parse cache
# ============================================================

def _snapshot_rows(db):
    conn = sqlite3.connect(str(db))
    try:
        return (
            conn.execute(
                "SELECT as_of_date, account_external_id, description, instrument_key,"
                " quantity, price, market_value, source_sha256, payload "
                "FROM historical_position_snapshots ORDER BY 1,2,3,8").fetchall(),
            conn.execute(
                "SELECT activity_id, timestamp, account_external_id, kind, amount, "
                "payload FROM transactions ORDER BY activity_id").fetchall(),
        )
    finally:
        conn.close()


def test_force_is_accepted_noop_rebuild(tmp_path, monkeypatch):
    # svb always rebuilds the silver from bronze, so --force (accepted for
    # fleet uniformity) is a documented no-op: it parses cleanly and yields
    # the identical silver as a plain load of the same bronze. Mock the parse
    # layer in-process — main() otherwise fans out to a process pool the
    # per-file monkeypatch wouldn't reach.
    bronze = _write_bronze(tmp_path)
    monkeypatch.setattr(
        B, "parse_statements",
        lambda pdfs, shas, **kw: [dict(_CANNED[_stem(p, bronze)]) for p in pdfs])
    db = tmp_path / "svb.db"
    argv = ["--silver-db", str(db), "--bronze-dir", str(bronze)]
    assert B.main(argv) == 0
    plain = _snapshot_rows(db)
    assert B.main(argv + ["--force"]) == 0
    assert _snapshot_rows(db) == plain


# Two statements, each its own cache entry.
_DISTINCT_STEMS = ("SVM-000000/2021-12-31", "SVM-000001/2023-01-31")


def _distinct_bronze(tmp_path, monkeypatch):
    bronze = _write_bronze(tmp_path, _DISTINCT_STEMS)
    calls = []

    def fake(path, expected_signatures=()):
        stem = _stem(path, bronze)
        calls.append(stem)
        return dict(_CANNED[stem])

    monkeypatch.setattr(B.pdf_parsers_svbwa, "parse_svbwa_statement_pdf", fake)
    return bronze, calls


def _sidecars(cache_dir):
    """The parse cache's entry files, by name."""
    return sorted(f.name for f in (cache_dir / "parse-cache").glob("*.json"))


def test_parse_cache_dir_is_the_collectors_cache_root(tmp_path, monkeypatch):
    # The default is the kit's cache root, which WEALTHDB_CACHE_DIR names;
    # collectorkit's own tests hold the rest of its rule.
    monkeypatch.setenv("WEALTHDB_CACHE_DIR", str(tmp_path / "root"))
    seen = {}
    monkeypatch.setattr(B, "build", lambda *a, **kw: seen.update(kw))
    assert B.main(["--silver-db", str(tmp_path / "svb.db"),
                   "--bronze-dir", str(tmp_path / "bronze")]) == 0
    assert seen["cache_dir"] == tmp_path / "root"


def test_a_parse_cache_dir_inside_a_secrets_dir_is_not_written(
        tmp_path, monkeypatch):
    # The build runs without a cache: every statement is parsed and no
    # sidecar is written.
    bronze, calls = _distinct_bronze(tmp_path, monkeypatch)
    secrets = tmp_path / "secrets"
    monkeypatch.setattr(B.extract, "_SECRETS_DIRS", (secrets,))
    build = B.build                 # in process, where the parser stub reaches
    monkeypatch.setattr(B, "build",
                        lambda *a, **kw: build(*a, **kw, max_workers=1))
    assert B.main(["--silver-db", str(tmp_path / "svb.db"),
                   "--bronze-dir", str(bronze),
                   "--parse-cache-dir", str(secrets / "svb")]) == 0
    assert sorted(calls) == sorted(_DISTINCT_STEMS)
    assert not secrets.exists()


def test_parse_cache_reuse(tmp_path, monkeypatch):
    """A warm run replays every parse from the cache (no parser call) and
    re-emits the same rows, transactions included."""
    bronze, calls = _distinct_bronze(tmp_path, monkeypatch)
    cache_dir = tmp_path / "cache"

    cold = tmp_path / "cold.db"
    B.build(cold, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=cache_dir, max_workers=1)
    assert sorted(calls) == sorted(_DISTINCT_STEMS)  # cold: each parsed once
    assert len(_sidecars(cache_dir)) == len(_DISTINCT_STEMS)

    calls.clear()
    warm = tmp_path / "warm.db"
    B.build(warm, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=cache_dir, max_workers=1)
    assert calls == [], "warm run must not re-parse any statement"
    assert _snapshot_rows(cold) == _snapshot_rows(warm)


def test_parser_logic_change_invalidates_cache(tmp_path, monkeypatch):
    """The cache key folds in _parser_logic_fingerprint (both parsers' import
    closure plus both extraction stacks' versions), so any change to it —
    a parser edit or an extraction-stack upgrade — forces a re-parse even though
    the statement bytes are unchanged. What actually moves the fingerprint is
    covered by collectorkit's test_srcfp."""
    bronze, calls = _distinct_bronze(tmp_path, monkeypatch)
    cache_dir = tmp_path / "cache"
    B.build(tmp_path / "a.db", bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=cache_dir, max_workers=1)
    calls.clear()

    # A different fingerprint (parser edit or library upgrade) misses every
    # prior entry.
    monkeypatch.setattr(B, "_parser_logic_fingerprint", lambda: "different-fingerprint")
    B.build(tmp_path / "b.db", bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=cache_dir, max_workers=1)
    assert sorted(calls) == sorted(_DISTINCT_STEMS), "changed fingerprint must re-parse"


def test_parse_cache_keeps_only_the_current_namespace(tmp_path, monkeypatch):
    """Entries under an older fingerprint are swept after the run instead of
    piling up with every parser edit."""
    bronze, _calls = _distinct_bronze(tmp_path, monkeypatch)
    cache_dir = tmp_path / "cache"
    B.build(tmp_path / "a.db", bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=cache_dir, max_workers=1)
    assert len(_sidecars(cache_dir)) == len(_DISTINCT_STEMS)

    monkeypatch.setattr(B, "_parser_logic_fingerprint", lambda: "different-fingerprint")
    B.build(tmp_path / "b.db", bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=cache_dir, max_workers=1)
    names = _sidecars(cache_dir)
    assert len(names) == len(_DISTINCT_STEMS)
    assert all(".svb.different-fingerprint." in n for n in names)


# A parse-cache.json in the single-file layout beside the parse cache: a
# load replays its entries and moves them into the cache, so no statement
# it holds is parsed or OCRed again.

_SIGNATURES = ("EXAMPLE REGISTRATION B", "EXAMPLE REGISTRATION A")


def _legacy_cache(cache_dir, bronze, signatures=_SIGNATURES,
                  fingerprint=None):
    """parse-cache.json as that cache wrote it: one JSON object, schema 1,
    an entry per statement keyed `<sha256>:<parser fingerprint>:<the sorted
    signatures joined by NUL>`, the parser's dict as the value."""
    import hashlib

    fingerprint = fingerprint or B._parser_logic_fingerprint()
    entries = {}
    for pdf in B.discover_statements(bronze):
        sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
        key = f"{sha}:{fingerprint}:" + "\x00".join(sorted(signatures))
        entries[key] = dict(_CANNED[_stem(pdf, bronze)])
    path = cache_dir / "parse-cache.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps({"schema": 1, "entries": entries},
                                separators=(",", ":")).encode("utf-8"))
    return path


def _reference_rows(tmp_path, bronze):
    """The silver the parser itself builds from `bronze`, cache off."""
    db = tmp_path / "reference.db"
    B.build(db, bronze, signatures=_SIGNATURES, migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    return _snapshot_rows(db)


def test_a_legacy_cache_file_is_replayed_and_moved(tmp_path, monkeypatch):
    bronze, calls = _distinct_bronze(tmp_path, monkeypatch)
    reference = _reference_rows(tmp_path, bronze)
    calls.clear()
    cache_dir = tmp_path / "cache"
    legacy = _legacy_cache(cache_dir, bronze)

    db = tmp_path / "svb.db"
    # The signatures in another order than the file's keys hold them.
    B.build(db, bronze, signatures=tuple(reversed(_SIGNATURES)),
            migrations_dir=MIGRATIONS, cache_dir=cache_dir, max_workers=1)
    assert calls == [], "a statement the legacy cache holds is parsed again"
    assert _snapshot_rows(db) == reference
    assert not legacy.exists()
    assert len(_sidecars(cache_dir)) == len(_DISTINCT_STEMS)

    # The next load reads the moved entries.
    B.build(db, bronze, signatures=_SIGNATURES, migrations_dir=MIGRATIONS,
            cache_dir=cache_dir, max_workers=1)
    assert calls == []
    assert _snapshot_rows(db) == reference


def test_a_legacy_cache_file_stays_until_every_entry_moved(tmp_path,
                                                           monkeypatch):
    bronze, calls = _distinct_bronze(tmp_path, monkeypatch)
    cache_dir = tmp_path / "cache"
    legacy = _legacy_cache(cache_dir, bronze)
    held = legacy.read_bytes()
    # The parse cache's directory cannot be made: its entries stay in
    # memory for the run, and the file stays for the next load.
    (cache_dir / "parse-cache").write_text("in the way")

    B.build(tmp_path / "a.db", bronze, signatures=_SIGNATURES,
            migrations_dir=MIGRATIONS, cache_dir=cache_dir, max_workers=1)
    assert calls == []
    assert legacy.read_bytes() == held

    (cache_dir / "parse-cache").unlink()
    B.build(tmp_path / "b.db", bronze, signatures=_SIGNATURES,
            migrations_dir=MIGRATIONS, cache_dir=cache_dir, max_workers=1)
    assert calls == []
    assert not legacy.exists()
    assert len(_sidecars(cache_dir)) == len(_DISTINCT_STEMS)


def test_a_legacy_entry_of_an_older_parser_is_not_replayed(tmp_path,
                                                           monkeypatch):
    """The fingerprint in a legacy key still decides: an entry of an older
    parser misses, as it did in the single-file cache, and is swept."""
    bronze, calls = _distinct_bronze(tmp_path, monkeypatch)
    cache_dir = tmp_path / "cache"
    legacy = _legacy_cache(cache_dir, bronze, fingerprint="0" * 32)
    B.build(tmp_path / "svb.db", bronze, signatures=_SIGNATURES,
            migrations_dir=MIGRATIONS, cache_dir=cache_dir, max_workers=1)
    assert sorted(calls) == sorted(_DISTINCT_STEMS)
    assert not legacy.exists()
    assert not any(f".svb.{'0' * 32}." in n for n in _sidecars(cache_dir))


@pytest.mark.parametrize("content", [
    b"{not json",
    b"[]",
    json.dumps({"schema": 2, "entries": {}}).encode(),
])
def test_a_legacy_cache_file_in_another_layout_is_removed(
        tmp_path, monkeypatch, content):
    bronze, calls = _distinct_bronze(tmp_path, monkeypatch)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / "parse-cache.json").write_bytes(content)
    B.build(tmp_path / "svb.db", bronze, signatures=(),
            migrations_dir=MIGRATIONS, cache_dir=cache_dir, max_workers=1)
    assert sorted(calls) == sorted(_DISTINCT_STEMS)
    assert not (cache_dir / "parse-cache.json").exists()


def test_a_legacy_cache_file_that_cannot_go_stops_no_load(tmp_path,
                                                          monkeypatch):
    bronze, calls = _distinct_bronze(tmp_path, monkeypatch)
    reference = _reference_rows(tmp_path, bronze)
    calls.clear()
    cache_dir = tmp_path / "cache"
    legacy = _legacy_cache(cache_dir, bronze)
    unlink = Path.unlink

    def refuse(self, *args, **kwargs):
        if self == legacy:
            raise PermissionError("read-only")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse)
    db = tmp_path / "svb.db"
    B.build(db, bronze, signatures=_SIGNATURES, migrations_dir=MIGRATIONS,
            cache_dir=cache_dir, max_workers=1)
    assert calls == []
    assert _snapshot_rows(db) == reference
    assert legacy.exists()


def test_a_legacy_key_names_its_namespace():
    """A signature may hold a colon: the key splits at its first two."""
    signatures = ("A: ONE", "B")
    key = "ab" * 32 + ":fp:" + "\x00".join(sorted(signatures))
    assert B._legacy_entry(key) == (
        "ab" * 32, B._cache_namespace("fp", signatures))
    assert B._legacy_entry("ab" * 32 + ":fp:") == (
        "ab" * 32, B._cache_namespace("fp", ()))


def test_parse_worker_is_picklable():
    """The pool target must be module-level so it pickles under spawn."""
    import pickle

    assert pickle.loads(pickle.dumps(B._parse_statement)) is B._parse_statement


def _rows(path, table):
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


_BROKERAGE_ONLY = [s for s, c in _CANNED.items()
                   if c["family"] == P.FAMILY_BROKERAGE]


def test_a_family_the_archive_lacks_gets_no_silver(tmp_path, monkeypatch):
    """An archive holding one family alone must not get a DB for the others:
    each would be an empty source, indistinguishable from a family whose
    statements had all been withdrawn."""
    bronze = _write_bronze(tmp_path, stems=_BROKERAGE_ONLY)
    _patch_parsers(monkeypatch, bronze)
    db = tmp_path / "svb-second.db"
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    paths = B.silver_paths(db)
    assert paths[P.FAMILY_BROKERAGE].exists()
    assert not paths[D.FAMILY_DEPOSIT].exists()
    assert not paths[D.FAMILY_MORTGAGE].exists()


def test_a_family_that_drops_out_is_emptied_not_left_stale(tmp_path, monkeypatch):
    """A silver that already exists is rebuilt even when its family leaves
    bronze, so its gold source zeroes rather than standing at the last load's
    values — and a path the config already names never goes missing."""
    bronze = _write_bronze(tmp_path)  # every family
    _patch_parsers(monkeypatch, bronze)
    db = tmp_path / "svb.db"
    B.build(db, bronze, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    deposit = B.silver_paths(db)[D.FAMILY_DEPOSIT]
    assert _rows(deposit, "historical_position_snapshots")

    later = _write_bronze(tmp_path / "again", stems=_BROKERAGE_ONLY)
    _patch_parsers(monkeypatch, later)
    B.build(db, later, signatures=(), migrations_dir=MIGRATIONS,
            cache_dir=None, max_workers=1)
    assert deposit.exists()
    assert _rows(deposit, "historical_position_snapshots") == 0
