"""
Unit tests for load.py.

In-memory SQLite plus a tmp_path bronze-tree fixture. Exercises
the migration loop, the content-dedup contract on accounts, the
sha256-keyed documents table, the synthetic-activity_id contract
on transactions, and the per-run idempotency of load_run.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import load  # noqa: E402
import more_detail  # noqa: E402
from collectorkit import bronze  # noqa: E402
from collectorkit.words import Extracted, Page, params_key  # noqa: E402

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
_HEAD_VERSION = int(max(MIGRATIONS_DIR.glob("[0-9]*.sql")).name[:4])


# ============================================================
# Fixtures
# ============================================================

@pytest.fixture
def conn():
    """Fresh in-memory SQLite per test."""
    c = sqlite3.connect(":memory:")
    c.execute("PRAGMA foreign_keys = ON")
    yield c
    c.close()


@pytest.fixture
def migrated(conn):
    """In-memory DB with all migrations applied."""
    load.silver.apply_migrations(conn, MIGRATIONS_DIR)
    return conn


def _write_pdf(path: Path, content: bytes) -> str:
    """Write a stub PDF, return its sha256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    sha, _ = bronze.sha256_file(path)
    return sha


def _make_bronze_run(root: Path, run_ts: str, accounts: list[dict]) -> Path:
    """Build a bronze tree matching what download.walk() emits.

    `accounts` is a list of {"suffix", "label", "documents"}. Each
    document is {"date", "type", "document", "filename", "format"}.
    Each PDF body is constructed deterministically from the
    filename so different filenames produce different sha256s
    (otherwise the documents-table dedup absorbs everything
    after the first row).
    """
    run_dir = root / run_ts
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "run_ts": run_ts,
        "mode": "statements",
        "dry_run": False,
        "statements": [],
        "transactions": [],
    }
    for acct in accounts:
        stmts = []
        for doc in acct["documents"]:
            pdf_path = run_dir / "statements" / acct["suffix"] / doc["filename"]
            # Per-filename content keeps sha256s distinct.
            content = (
                f"%PDF-1.4 stub for {doc['filename']}\n".encode()
            )
            sha = _write_pdf(pdf_path, content)
            stmts.append({
                "date": doc["date"],
                "type": doc["type"],
                "document": doc.get("document", ""),
                "filename": doc["filename"],
                "format": doc.get("format", "pdf"),
                "size": pdf_path.stat().st_size,
                "sha256": sha,
            })
        manifest["statements"].append({
            "suffix": acct["suffix"],
            "label": acct["label"],
            "documents": stmts,
        })
    (run_dir / "run.json").write_text(json.dumps(manifest))
    return run_dir


# ============================================================
# Snapshot-at + date parsing
# ============================================================

class TestParseSnapshotAt:
    @pytest.mark.parametrize("name,expected_iso", [
        ("20260101T000000Z", "2026-01-01T00:00:00+00:00"),
        ("20991231T235959Z", "2099-12-31T23:59:59+00:00"),
    ])
    def test_round_trip(self, name, expected_iso):
        from datetime import datetime
        got = load.parse_snapshot_at(name)
        want = int(datetime.fromisoformat(expected_iso).timestamp())
        assert got == want

    @pytest.mark.parametrize("bad", [
        "20260101T000000", "manual", "", "2026-01-01T00:00:00Z"
    ])
    def test_bad_input_raises(self, bad):
        with pytest.raises(ValueError):
            load.parse_snapshot_at(bad)


class TestParseDocDate:
    @pytest.mark.parametrize("input_,expected_iso", [
        ("02/28/2026", "2026-02-28T00:00:00+00:00"),
        ("1/5/2024",   "2024-01-05T00:00:00+00:00"),
        # A row booked against an earlier day posts on the first date.
        ("03/02/2026 as of 02/27/2026", "2026-03-02T00:00:00+00:00"),
    ])
    def test_parse(self, input_, expected_iso):
        from datetime import datetime
        got = load.parse_doc_date(input_)
        want = int(datetime.fromisoformat(expected_iso).timestamp())
        assert got == want

    @pytest.mark.parametrize("bad", ["", "not a date", "2026-02-28",
                                     "03/02/2026 as of", "03/02/2026 x"])
    def test_unparseable_returns_none(self, bad):
        assert load.parse_doc_date(bad) is None


# ============================================================
# Schema migration
# ============================================================

class TestMigrations:
    def test_fresh_db_starts_at_version_zero(self, conn):
        assert load.silver.current_schema_version(conn) == 0

    def test_apply_migrations_reaches_head(self, conn):
        load.silver.apply_migrations(conn, MIGRATIONS_DIR)
        # Head version = max migration file present; bumps when
        # a new migration lands.
        assert load.silver.current_schema_version(conn) >= 2

    def test_apply_is_idempotent(self, conn):
        load.silver.apply_migrations(conn, MIGRATIONS_DIR)
        load.silver.apply_migrations(conn, MIGRATIONS_DIR)
        v = load.silver.current_schema_version(conn)
        count = conn.execute(
            "SELECT COUNT(*) FROM schema_meta WHERE silver_schema_version = ?",
            (v,),
        ).fetchone()[0]
        # Each migration writes its row once; re-applying must
        # NOT insert duplicates.
        assert count == 1

    def test_expected_tables_created(self, migrated):
        rows = migrated.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        names = {r[0] for r in rows}
        assert {"schema_meta", "dump_runs", "accounts",
                "documents", "transactions",
                "historical_position_snapshots",
                "historical_cash_balances"} <= names

    def test_0004_backfills_logical_doc_key_and_collapses_churn(self, conn, tmp_path):
        # Apply only 0001..0003 so pre-0004 sha256-churn rows can be seeded.
        early = tmp_path / "m"
        early.mkdir()
        for name in ("0001_initial.sql", "0002_historical_snapshots.sql",
                     "0003_account_registration.sql"):
            (early / name).write_text((MIGRATIONS_DIR / name).read_text())
        load.silver.apply_migrations(conn, early)

        # Two PDFs = one logical statement re-downloaded (sha256 churn): same
        # account / doc_date / filename, different sha256. 'aaa' and 'bbb' are the
        # same logical transaction parsed from each copy (identical content,
        # distinct activity_id); 'ccc' is a genuinely-distinct transaction.
        conn.executescript(
            """
            INSERT INTO documents(sha256, snapshot_at, account_external_id, doc_date,
                                  doc_kind, file_format, filename, size_bytes, payload)
            VALUES
              ('shaA', 1000, 'NNN', 1709251200, 'brokerage', 'PDF', 'Stmt_2024-03.PDF', 10, '{}'),
              ('shaB', 1000, 'NNN', 1709251200, 'brokerage', 'PDF', 'Stmt_2024-03.PDF', 11, '{}');
            INSERT INTO transactions(activity_id, timestamp, account_external_id, kind,
                                     instrument_key, source, source_sha256, payload)
            VALUES
              ('aaa', 1709251200, 'NNN', 'Withdrawal', NULL, 'statement_pdf', 'shaA', '{"amount":-1000}'),
              ('bbb', 1709251200, 'NNN', 'Withdrawal', NULL, 'statement_pdf', 'shaB', '{"amount":-1000}'),
              ('ccc', 1709251200, 'NNN', 'Deposit',    NULL, 'statement_pdf', 'shaA', '{"amount":250}');
            """
        )
        assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 3

        # Apply the pending migration (0004 only).
        load.silver.apply_migrations(conn, MIGRATIONS_DIR)

        rows = dict(conn.execute(
            "SELECT activity_id, logical_doc_key FROM transactions"
        ).fetchall())
        # Churn copies collapse to MIN(activity_id) = 'aaa'; the distinct row survives.
        assert set(rows) == {"aaa", "ccc"}, rows
        # logical_doc_key backfilled from the documents join (sha256-independent).
        assert rows["aaa"] == "NNN|1709251200|Stmt_2024-03.PDF"
        assert rows["ccc"] == "NNN|1709251200|Stmt_2024-03.PDF"
        assert load.silver.current_schema_version(conn) == _HEAD_VERSION

    def test_0009_collapses_tx_history_copies_across_exports(self, conn,
                                                            tmp_path):
        early = tmp_path / "m"
        early.mkdir()
        for path in sorted(MIGRATIONS_DIR.glob("000[1-8]_*.sql")):
            (early / path.name).write_text(path.read_text())
        load.silver.apply_migrations(conn, early)
        load.silver.stamp_generation(conn, load.WALK_SCOPE, "g")
        # Export 1 holds a pair of genuine twins ('t1', 't2'); export 2
        # repeats both under other ids ('u1', 'u2') and adds 'u3'. A
        # statement row with the same payload is another source: kept.
        rows = [
            ("t1", "E1", "tx_history_json", '{"Amount":"-$50.00"}'),
            ("t2", "E1", "tx_history_json", '{"Amount":"-$50.00"}'),
            ("u3", "E2", "tx_history_json", '{"Amount":"-$10.00"}'),
            ("u2", "E2", "tx_history_json", '{"Amount":"-$50.00"}'),
            ("u1", "E2", "tx_history_json", '{"Amount":"-$50.00"}'),
            ("s1", "S1", "statement_pdf", '{"Amount":"-$50.00"}'),
        ]
        conn.executemany(
            "INSERT INTO transactions (activity_id, timestamp,"
            " account_external_id, kind, instrument_key, source,"
            " source_sha256, logical_doc_key, payload)"
            " VALUES (?, 1715472000, 'NNN', 'Buy', NULL, ?, 'sha', ?, ?)",
            [(aid, src, ldk, payload) for aid, ldk, src, payload in rows])
        load.silver.apply_migrations(conn, MIGRATIONS_DIR)
        kept = {r[0] for r in conn.execute(
            "SELECT activity_id FROM transactions")}
        assert kept == {"t1", "t2", "u3", "s1"}
        # The ids move, so the next load re-derives the archive.
        assert load.silver.stale_generation(
            conn, load.WALK_SCOPE, "g")
        assert load.silver.current_schema_version(conn) == _HEAD_VERSION

    def test_0010_makes_the_next_load_reread_the_archive(self, conn,
                                                         tmp_path):
        early = tmp_path / "m"
        early.mkdir()
        for path in sorted(MIGRATIONS_DIR.glob("000[1-9]_*.sql")):
            (early / path.name).write_text(path.read_text())
        load.silver.apply_migrations(conn, early)
        load.silver.stamp_generation(conn, load.WALK_SCOPE, "g")
        load.silver.apply_migrations(conn, MIGRATIONS_DIR)
        assert load.silver.stale_generation(
            conn, load.WALK_SCOPE, "g")
        assert load.silver.current_schema_version(conn) == _HEAD_VERSION


# ============================================================
# discover_bronze_runs
# ============================================================

class TestDiscoverBronzeRuns:
    def test_filters_non_ts_dirs(self, tmp_path):
        (tmp_path / "20260520T120000Z").mkdir()
        (tmp_path / "20260521T130000Z").mkdir()
        (tmp_path / "manual").mkdir()
        (tmp_path / "junk.txt").write_text("hello")
        runs = load.discover_bronze_runs(tmp_path)
        assert [p.name for p in runs] == [
            "20260520T120000Z", "20260521T130000Z",
        ]


# ============================================================
# Account upsert + content dedup
# ============================================================

class TestAccountUpsert:
    def test_first_upsert_inserts(self, migrated):
        snapshot_at = load.parse_snapshot_at("20260101T000000Z")
        inserted = load._upsert_account(
            migrated, snapshot_at, "000",
            {"suffix": "000", "label": "Synthetic", "nickname": "Synthetic"},
        )
        assert inserted is True
        row = migrated.execute(
            "SELECT account_external_id, nickname FROM accounts "
            "WHERE account_external_id = '000'"
        ).fetchone()
        assert row == ("000", "Synthetic")

    def test_same_payload_deduped(self, migrated):
        sa1 = load.parse_snapshot_at("20260101T000000Z")
        sa2 = load.parse_snapshot_at("20260102T000000Z")
        p = {"suffix": "000", "label": "Synthetic", "nickname": "Synthetic"}
        assert load._upsert_account(migrated, sa1, "000", p) is True
        assert load._upsert_account(migrated, sa2, "000", p) is False
        rows = migrated.execute(
            "SELECT snapshot_at FROM accounts WHERE account_external_id = '000'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0][0] == sa1

    def test_changed_payload_inserts_new_row(self, migrated):
        sa1 = load.parse_snapshot_at("20260101T000000Z")
        sa2 = load.parse_snapshot_at("20260102T000000Z")
        p1 = {"suffix": "000", "label": "Old", "nickname": "Old"}
        p2 = {"suffix": "000", "label": "New", "nickname": "New"}
        load._upsert_account(migrated, sa1, "000", p1)
        load._upsert_account(migrated, sa2, "000", p2)
        rows = migrated.execute(
            "SELECT snapshot_at, nickname FROM accounts "
            "WHERE account_external_id = '000' ORDER BY snapshot_at"
        ).fetchall()
        assert rows == [(sa1, "Old"), (sa2, "New")]


class TestAccountNickname:
    @pytest.mark.parametrize("label,expected", [
        # Dropdown-style label with U+2026 suffix marker. The
        # download.py inventory rendering doubles the nickname
        # (visible name + sr-only echo); the echo is collapsed.
        ("Demo Account Demo Account …000 Account ending in 0 0 0",
         "Demo Account"),
        # No ellipsis: pass-through.
        ("Just A Label", "Just A Label"),
        # Empty label.
        ("", None),
        (None, None),
    ])
    def test_nickname_extraction(self, label, expected):
        assert load._account_nickname(label) == expected


# ============================================================
# Dump-run idempotency
# ============================================================

class TestDumpRunIdempotency:
    def test_already_loaded_initially_false(self, migrated):
        sa = load.parse_snapshot_at("20260520T120000Z")
        assert load.already_loaded(migrated, sa) is False

    def test_already_loaded_after_insert(self, migrated, tmp_path):
        sa = load.parse_snapshot_at("20260520T120000Z")
        load._insert_dump_run(migrated, sa, tmp_path)
        assert load.already_loaded(migrated, sa) is True
        other = load.parse_snapshot_at("20260521T130000Z")
        assert load.already_loaded(migrated, other) is False

    def test_reparse_reinsert_replaces_instead_of_colliding(
            self, migrated, tmp_path):
        """--reparse revisits already-loaded runs, so the same
        snapshot_at is recorded twice; the second insert must
        re-stamp the row, not abort the run on the PK."""
        sa = load.parse_snapshot_at("20260520T120000Z")
        load._insert_dump_run(migrated, sa, tmp_path / "a")
        load._insert_dump_run(migrated, sa, tmp_path / "a")
        rows = migrated.execute(
            "SELECT COUNT(*) FROM dump_runs WHERE snapshot_at = ?", (sa,),
        ).fetchone()
        assert rows[0] == 1


# ============================================================
# Synthetic activity_id stability
# ============================================================

class TestSynthesizeActivityId:
    BASE_TX = {"date": "2026-02-02", "amount": -100.0,
               "description": "Sale", "symbol": "ABC"}

    def test_same_inputs_same_id(self):
        a = load._synthesize_activity_id("000", self.BASE_TX, 0)
        b = load._synthesize_activity_id("000", self.BASE_TX, 0)
        assert a == b
        assert len(a) == 32

    def test_different_index_differs(self):
        a = load._synthesize_activity_id("000", self.BASE_TX, 0)
        b = load._synthesize_activity_id("000", self.BASE_TX, 1)
        assert a != b

    def test_is_deterministic(self):
        """activity_id is a pure function of its inputs: the same
        logical row yields the same id on every download, so a
        re-fetched PDF cannot duplicate transactions. Guards against a
        clock/counter/uuid sneaking into the id."""
        a = load._synthesize_activity_id("000", self.BASE_TX, 0)
        b = load._synthesize_activity_id("000", self.BASE_TX, 0)
        assert a == b

    def test_different_account_differs(self):
        a = load._synthesize_activity_id("000", self.BASE_TX, 0)
        b = load._synthesize_activity_id("999", self.BASE_TX, 0)
        assert a != b


# ============================================================
# End-to-end load_run (no real PDF parse — uses stub PDFs that
# pdf_parsers will return zero transactions for)
# ============================================================

class TestLoadRun:
    def test_loads_documents_and_dedup_works(self, migrated, tmp_path):
        run = _make_bronze_run(tmp_path, "20260520T120000Z", [
            {"suffix": "000", "label": "Demo …000",
             "documents": [
                 {"date": "02/28/2026", "type": "Statements",
                  "document": "Brokerage Statement",
                  "filename": "Brokerage-Statement_2026-02-28_000.PDF"},
                 {"date": "03/31/2026", "type": "Tax Forms",
                  "document": "1099 Composite",
                  "filename": "1099-Composite_2026-03-31_000.PDF"},
             ]},
        ])
        stats = load.load_run(migrated, run)
        migrated.commit()
        assert stats["documents_new"] == 2
        assert stats["documents_dup"] == 0

        # Same content under a different run → all dedup'd.
        run2 = _make_bronze_run(tmp_path, "20260521T130000Z", [
            {"suffix": "000", "label": "Demo …000",
             "documents": [
                 {"date": "02/28/2026", "type": "Statements",
                  "document": "Brokerage Statement",
                  "filename": "Brokerage-Statement_2026-02-28_000.PDF"},
             ]},
        ])
        stats2 = load.load_run(migrated, run2)
        migrated.commit()
        assert stats2["documents_new"] == 0
        assert stats2["documents_dup"] == 1

    def test_doc_kind_mapping(self, migrated, tmp_path):
        run = _make_bronze_run(tmp_path, "20260520T120000Z", [
            {"suffix": "000", "label": "Demo …000",
             "documents": [
                 {"date": "02/28/2026", "type": "Statements",
                  "document": "X", "filename": "s.pdf"},
                 {"date": "02/28/2026", "type": "Tax Forms",
                  "document": "X", "filename": "t.pdf"},
                 {"date": "02/28/2026", "type": "Letters",
                  "document": "X", "filename": "l.pdf"},
                 {"date": "02/28/2026", "type": "Reports & Plans",
                  "document": "X", "filename": "r.pdf"},
             ]},
        ])
        load.load_run(migrated, run)
        kinds = {r[0] for r in migrated.execute(
            "SELECT DISTINCT doc_kind FROM documents"
        ).fetchall()}
        assert kinds == {"statement", "tax_form", "letter", "report_or_plan"}

    def test_dump_run_recorded(self, migrated, tmp_path):
        run = _make_bronze_run(tmp_path, "20260520T120000Z", [])
        load.load_run(migrated, run)
        migrated.commit()
        sa = load.parse_snapshot_at("20260520T120000Z")
        assert load.already_loaded(migrated, sa) is True


def _set_manifest_status(run_dir: Path, status: str | None) -> None:
    """Rewrite run.json's `status` field (drop it when None) to
    exercise the load-time non-complete guard."""
    manifest = json.loads((run_dir / "run.json").read_text())
    if status is None:
        manifest.pop("status", None)
    else:
        manifest["status"] = status
    (run_dir / "run.json").write_text(json.dumps(manifest))


class TestStatusGuard:
    """download.walk() writes run.json incrementally with
    status="in-progress", flipping to "complete"/"dry-run" only at
    the end. load must skip non-complete dumps so a crashed walk or a
    --dry-run shell never leaks partial rows into silver."""

    def _docs_run(self, tmp_path, ts):
        return _make_bronze_run(tmp_path, ts, [
            {"suffix": "000", "label": "Demo …000",
             "documents": [
                 {"date": "02/28/2026", "type": "Statements",
                  "document": "Brokerage Statement",
                  "filename": "Brokerage-Statement_2026-02-28_000.PDF"},
             ]},
        ])

    def test_in_progress_dump_skipped(self, migrated, tmp_path):
        run = self._docs_run(tmp_path, "20260520T120000Z")
        _set_manifest_status(run, "in-progress")
        stats = load.load_run(migrated, run)
        migrated.commit()
        assert stats["documents_new"] == 0
        sa = load.parse_snapshot_at("20260520T120000Z")
        assert load.already_loaded(migrated, sa) is False

    def test_dry_run_status_dump_skipped(self, migrated, tmp_path):
        run = self._docs_run(tmp_path, "20260520T120000Z")
        _set_manifest_status(run, "dry-run")
        stats = load.load_run(migrated, run)
        migrated.commit()
        assert stats["documents_new"] == 0
        sa = load.parse_snapshot_at("20260520T120000Z")
        assert load.already_loaded(migrated, sa) is False

    def test_complete_status_dump_loads(self, migrated, tmp_path):
        run = self._docs_run(tmp_path, "20260520T120000Z")
        _set_manifest_status(run, "complete")
        stats = load.load_run(migrated, run)
        migrated.commit()
        assert stats["documents_new"] == 1
        sa = load.parse_snapshot_at("20260520T120000Z")
        assert load.already_loaded(migrated, sa) is True

    def test_statusless_dump_still_loads(self, migrated, tmp_path):
        # Backward compat: pre-`status` manifests carry no status key
        # and must remain loadable.
        run = self._docs_run(tmp_path, "20260520T120000Z")
        _set_manifest_status(run, None)
        stats = load.load_run(migrated, run)
        migrated.commit()
        assert stats["documents_new"] == 1


# ============================================================
# Money parser
# ============================================================

def test_parse_money_reads_the_money_dialect():
    # The dialect's cases are pinned in test_numparse.py.
    assert load._parse_money("-$1,234.56") == -1234.56


# ============================================================
# Tx-history JSON ingest
# ============================================================

def _make_tx_history_bronze(root: Path, run_ts: str, suffix: str,
                            transactions: list[dict],
                            more_details: list[dict] | None = None,
                            ) -> Path:
    """Build a bronze run with a tx-history JSON export (and
    optional more-details.json sidecar) for `suffix`.
    """
    import json as _json
    run_dir = root / run_ts
    run_dir.mkdir(parents=True, exist_ok=True)
    tx_dir = run_dir / "transactions" / suffix
    tx_dir.mkdir(parents=True, exist_ok=True)
    # JSON export
    json_path = tx_dir / f"Demo_XXX{suffix}_Transactions.json"
    payload = {
        "FromDate": "01/01/2024",
        "ToDate": "12/31/2024",
        "TotalTransactionsAmount": "$0.00",
        "TotalFeesAndCommAmount": "$0.00",
        "BrokerageTransactions": transactions,
    }
    json_path.write_text(_json.dumps(payload), encoding="utf-8")
    sha, _size = bronze.sha256_file(json_path)
    if more_details is not None:
        (tx_dir / "more-details.json").write_text(
            _json.dumps(more_details), encoding="utf-8",
        )
    manifest = {
        "run_ts": run_ts,
        "mode": "transactions",
        "dry_run": False,
        "statements": [],
        "transactions": [{
            "suffix": suffix,
            "label": f"Demo …{suffix}",
            "exports": [{
                "format": "json",
                "filename": json_path.name,
                "size": json_path.stat().st_size,
                "sha256": sha,
            }],
        }],
    }
    (run_dir / "run.json").write_text(_json.dumps(manifest))
    return run_dir


class TestTxHistoryIngest:
    def test_loads_json_into_transactions(self, migrated, tmp_path):
        txs = [
            {"Date": "05/12/2024", "Action": "Buy", "Symbol": "ABC",
             "Description": "ACME CORP", "Quantity": "10",
             "Price": "$10.00", "Fees & Comm": "$0.01",
             "Amount": "-$100.01", "AcctgRuleCd": "2"},
            {"Date": "05/13/2024", "Action": "Cash Dividend",
             "Symbol": "ABC", "Description": "ACME CORP DIV",
             "Quantity": "", "Price": "", "Fees & Comm": "",
             "Amount": "$0.50", "AcctgRuleCd": "10"},
        ]
        run = _make_tx_history_bronze(tmp_path, "20260520T120000Z",
                                      "000", txs)
        stats = load.load_run(migrated, run)
        migrated.commit()
        assert stats["transactions_inserted"] == 2
        rows = migrated.execute(
            "SELECT kind, instrument_key, source FROM transactions "
            "ORDER BY timestamp"
        ).fetchall()
        assert rows == [
            ("Buy", "ABC", "tx_history_json"),
            ("Cash Dividend", "ABC", "tx_history_json"),
        ]

    def test_a_row_booked_as_of_an_earlier_day_loads_on_its_post_date(
            self, migrated, tmp_path):
        from datetime import datetime, timezone
        txs = [{"Date": "05/14/2024 as of 05/10/2024",
                "Action": "Qualified Dividend", "Symbol": "ABC",
                "Description": "ACME CORP", "Quantity": "", "Price": "",
                "Fees & Comm": "", "Amount": "$1.25"}]
        run = _make_tx_history_bronze(tmp_path, "20260520T120000Z",
                                      "000", txs)
        stats = load.load_run(migrated, run)
        migrated.commit()
        assert stats["transactions_inserted"] == 1
        ts, payload = migrated.execute(
            "SELECT timestamp, payload FROM transactions").fetchone()
        assert ts == int(datetime(2024, 5, 14,
                                  tzinfo=timezone.utc).timestamp())
        assert "as of 05/10/2024" in payload

    _TX = {"Date": "05/12/2024", "Action": "Buy", "Symbol": "ABC",
           "Description": "ACME CORP", "Quantity": "10",
           "Price": "$10.00", "Fees & Comm": "$0.01",
           "Amount": "-$100.01"}

    @staticmethod
    def _dialog(settle="05/14/2024"):
        return "\n".join([
            "Trade Transaction Details", "Print", "Transactions",
            "Trade Details", "Trade Date", "05/12/2024",
            "Settle Date", settle, "ACME CORP", "Action", "Buy",
            "Quantity", "10", "Principal", "$100.00", "Total", "$100.01"])

    def _sidecar(self, raw_text, fields=None):
        return [{"row_key": load._tx_history_row_key(self._TX),
                 "row_cells": ["05/12/2024", "-$100.01", "ACME CORP",
                               "ABC", "Buy"],
                 "fields": fields or {}, "raw_text": raw_text}]

    def _more(self, conn):
        rows = conn.execute("SELECT payload FROM transactions").fetchall()
        assert len(rows) == 1
        return json.loads(rows[0][0]).get("_more")

    def test_the_dialog_text_is_parsed_into_the_payload(
            self, migrated, tmp_path):
        run = _make_tx_history_bronze(
            tmp_path, "20260520T120000Z", "000", transactions=[self._TX],
            more_details=self._sidecar(self._dialog(),
                                       {"Settle Date": "ignored"}))
        load.load_run(migrated, run)
        migrated.commit()
        more = self._more(migrated)
        assert more["settle_date"] == "05/14/2024"
        assert more["principal"] == "$100.00"
        assert more["security_lines"] == ["ACME CORP"]
        assert "Settle Date" not in more

    def test_a_dialog_with_no_data_stores_nothing(self, migrated, tmp_path):
        run = _make_tx_history_bronze(
            tmp_path, "20260520T120000Z", "000", transactions=[self._TX],
            more_details=self._sidecar("Wire Transaction Details\nLoading"))
        load.load_run(migrated, run)
        migrated.commit()
        assert self._more(migrated) is None

    @pytest.mark.parametrize("first", [None, "Deposit Details\nSome text"])
    def test_a_later_run_fills_a_row_without_detail(
            self, migrated, tmp_path, first):
        """No sidecar, or one whose dialog holds no data, then a run whose
        sidecar holds the detail."""
        load.load_run(migrated, _make_tx_history_bronze(
            tmp_path, "20260520T120000Z", "000", [self._TX],
            more_details=None if first is None else self._sidecar(first)))
        load.load_run(migrated, _make_tx_history_bronze(
            tmp_path, "20260521T120000Z", "000", [self._TX],
            more_details=self._sidecar(self._dialog())))
        migrated.commit()
        assert self._more(migrated)["settle_date"] == "05/14/2024"

    def test_a_stored_empty_detail_is_filled(self, migrated, tmp_path):
        load.load_run(migrated, _make_tx_history_bronze(
            tmp_path, "20260520T120000Z", "000", [self._TX]))
        payload = json.loads(migrated.execute(
            "SELECT payload FROM transactions").fetchone()[0])
        migrated.execute("UPDATE transactions SET payload = ?",
                         (load.canonical_json({**payload, "_more": {}}),))
        load.load_run(migrated, _make_tx_history_bronze(
            tmp_path, "20260521T120000Z", "000", [self._TX],
            more_details=self._sidecar(self._dialog())))
        migrated.commit()
        stored = migrated.execute(
            "SELECT payload FROM transactions").fetchone()[0]
        assert stored == load.canonical_json(
            {**payload, "_more": more_detail.parse(self._dialog())})

    def test_a_row_with_detail_keeps_it(self, migrated, tmp_path):
        load.load_run(migrated, _make_tx_history_bronze(
            tmp_path, "20260520T120000Z", "000", [self._TX],
            more_details=self._sidecar(self._dialog())))
        load.load_run(migrated, _make_tx_history_bronze(
            tmp_path, "20260521T120000Z", "000", [self._TX],
            more_details=self._sidecar(self._dialog(settle="05/15/2024"))))
        migrated.commit()
        assert self._more(migrated)["settle_date"] == "05/14/2024"

    def test_overlapping_exports_share_ids(self, migrated, tmp_path):
        """A transaction in two exports of overlapping windows is one row,
        wherever each file places it; genuine same-day twins stay two."""
        def tx(date, amount, desc="ACME CORP", action="Buy"):
            return {"Date": date, "Action": action, "Symbol": "ABC",
                    "Description": desc, "Amount": amount}
        twins = [tx("05/12/2024", "-$50.00", "FEE"),
                 tx("05/12/2024", "-$50.00", "FEE")]
        later = tx("05/13/2024", "$0.50", "ACME CORP DIV", "Cash Dividend")
        first = _make_tx_history_bronze(tmp_path, "20260520T120000Z", "000",
                                        [*twins, later])
        second = _make_tx_history_bronze(
            tmp_path, "20260521T120000Z", "000",
            [tx("05/10/2024", "-$10.00"), *twins, later])
        load.load_run(migrated, first)
        load.load_run(migrated, second)
        migrated.commit()
        rows = migrated.execute(
            "SELECT timestamp, json_extract(payload, '$.Amount')"
            " FROM transactions ORDER BY timestamp").fetchall()
        assert [amount for _, amount in rows] == [
            "-$10.00", "-$50.00", "-$50.00", "$0.50"]

    def test_reparse_parse_failure_preserves_prior_rows(self, migrated, tmp_path):
        """An export that no longer reads during --reparse keeps the rows
        an earlier parse wrote: they are deleted only for a parse that
        replaces them."""
        txs = [{"Date": "05/12/2024", "Action": "Buy", "Symbol": "ABC",
                "Description": "ACME CORP", "Amount": "-$100.01"}]
        run = _make_tx_history_bronze(tmp_path, "20260520T120000Z", "000", txs)
        load.load_run(migrated, run)
        migrated.commit()
        export = next((run / "transactions" / "000").glob("*.json"))
        export.write_text("{ not json", encoding="utf-8")
        stats = load.load_run(migrated, run, reparse=True)
        migrated.commit()
        assert stats["transactions_reparsed"] == 0
        assert migrated.execute(
            "SELECT COUNT(*) FROM transactions").fetchone()[0] == 1


class TestPositionsAndCashLoad:
    """End-to-end loader tests for migration 0002 (positions +
    cash). Monkeypatches pp.parse_statement_pdf to return a known
    result, so the test exercises the dispatcher + insert helpers + DB
    schema without reading a real PDF.
    """

    PARSED_STATEMENT = {
        "path": "<patched>",
        "period_start": "2026-02-01",
        "period_end": "2026-02-28",
        "transactions": [
            {"date": "2026-02-05", "category": "Deposit",
             "action": "FundsReceived", "symbol": None,
             "description": "WIRE", "quantity": None, "price": None,
             "charges": None, "amount": 1000.0,
             "realized_gain_loss": None, "term": None,
             "raw_lines": ["02/05 Deposit FundsReceived WIRE 1,000.00"]},
        ],
        "positions": [
            {"instrument_key": "SYN1", "description": "Synthetic One",
             "quantity": 100.0, "market_price": 50.0,
             "market_value": 5000.0, "cost_basis": 4000.0,
             "unrealized_gain_loss": 1000.0,
             "accrued_interest": None, "est_yield": "N/A",
             "est_annual_income": None, "pct_of_acct": "1%",
             "section": "Equities",
             "raw_lines": ["SYN1 Synthetic One 100 50 5000 4000 1000 N/A N/A 1%"]},
            {"instrument_key": "SYN2", "description": "Synthetic Two",
             "quantity": 200.0, "market_price": 10.0,
             "market_value": 2000.0,
             # Missing cost basis — should land as NULL, NOT 0.0
             "cost_basis": None, "unrealized_gain_loss": None,
             "accrued_interest": None, "est_yield": None,
             "est_annual_income": None, "pct_of_acct": "<1%",
             "section": "Exchange Traded Funds",
             "raw_lines": ["SYN2 Synthetic Two 200 10 2000"]},
        ],
        "cash_summary": {
            "opening_balance": 100.0, "closing_balance": 250.0,
            "deposits": 1000.0, "withdrawals": -800.0,
            "purchases": -50.0, "sales_redemptions": 0.0,
            "dividends_interest": 0.0, "expenses": 0.0,
            "other_activity": 0.0,
            "total_credits": 1000.0, "total_debits": 850.0,
            "currency_iso": "USD",
            "raw_line": "$100.00 $1,000.00 ($800.00) ($50.00) $0.00 $0.00 $0.00 $250.00",
        },
        "account_registration": "Schwab One International® Account",
    }

    def _run(self, monkeypatch, migrated, tmp_path, *, run_ts="20260520T120000Z",
             filename="Brokerage-Statement_2026-02-28_000.PDF"):
        monkeypatch.setattr(
            load.pp, "parse_statement_pdf",
            lambda path, statement_year=None: dict(self.PARSED_STATEMENT),
        )
        run = _make_bronze_run(tmp_path, run_ts, [
            {"suffix": "NNN", "label": "Demo …NNN",
             "documents": [
                 {"date": "02/28/2026", "type": "Statements",
                  "document": "Brokerage Statement",
                  "filename": filename},
             ]},
        ])
        # workers=1 keeps the parse on the main process so the
        # monkeypatch above is honored. ProcessPoolExecutor
        # workers run in subprocesses that don't inherit the
        # monkeypatch.
        return load.load_run(migrated, run, workers=1)

    def test_positions_inserted_with_natural_pk(self, monkeypatch, migrated, tmp_path):
        stats = self._run(monkeypatch, migrated, tmp_path)
        migrated.commit()
        assert stats["positions_inserted"] == 2
        rows = migrated.execute(
            "SELECT instrument_key, quantity, market_value, cost_basis"
            " FROM historical_position_snapshots ORDER BY instrument_key"
        ).fetchall()
        assert rows == [
            ("SYN1", 100.0, 5000.0, 4000.0),
            ("SYN2", 200.0, 2000.0, None),  # cost_basis stayed NULL
        ]

    def test_cash_balance_inserted(self, monkeypatch, migrated, tmp_path):
        stats = self._run(monkeypatch, migrated, tmp_path)
        migrated.commit()
        assert stats["cash_balances_inserted"] == 1
        row = migrated.execute(
            "SELECT opening_balance, closing_balance, total_credits, total_debits,"
            " currency_iso FROM historical_cash_balances"
        ).fetchone()
        assert row == (100.0, 250.0, 1000.0, 850.0, "USD")

    def test_null_preservation_in_payload(self, monkeypatch, migrated, tmp_path):
        # Missing cost_basis arrives as None, not 0.0 — both at the
        # column level and (verify) by asserting the inserter didn't
        # coerce.
        self._run(monkeypatch, migrated, tmp_path)
        migrated.commit()
        row = migrated.execute(
            "SELECT cost_basis, unrealized_gain_loss FROM"
            " historical_position_snapshots WHERE instrument_key = 'SYN2'"
        ).fetchone()
        assert row == (None, None)

    def test_idempotent_reload_replaces_not_duplicates(
            self, monkeypatch, migrated, tmp_path):
        """Loading the same bronze run twice produces identical row
        counts (INSERT OR REPLACE keeps a single row per natural
        PK)."""
        self._run(monkeypatch, migrated, tmp_path)
        migrated.commit()
        n1 = migrated.execute(
            "SELECT COUNT(*) FROM historical_position_snapshots"
        ).fetchone()[0]
        # Second load with same run_ts triggers already_loaded path
        # — use a fresh run_ts so load_run actually re-iterates.
        self._run(monkeypatch, migrated, tmp_path,
                  run_ts="20260521T130000Z")
        migrated.commit()
        n2 = migrated.execute(
            "SELECT COUNT(*) FROM historical_position_snapshots"
        ).fetchone()[0]
        assert n1 == n2 == 2

    def test_sha256_churn_dedupes_logical_doc(
            self, monkeypatch, migrated, tmp_path):
        """Two PDFs with identical (account, doc_date, doc_kind,
        filename) but different sha256s (re-downloaded copy) must
        count as one logical statement: positions parsed once,
        the second occurrence increments statements_logical_deduped.
        """
        monkeypatch.setattr(
            load.pp, "parse_statement_pdf",
            lambda path, statement_year=None: dict(self.PARSED_STATEMENT),
        )
        # Build a bronze run where the same logical doc appears
        # under TWO different bytes-on-disk (Schwab regen), by
        # emitting two doc entries pointing at the
        # same filename — _make_bronze_run rewrites the file
        # content per filename, but the second write doesn't
        # change the filename. To force two distinct sha256s,
        # they go to separate run dirs.
        run1 = _make_bronze_run(tmp_path, "20260520T120000Z", [
            {"suffix": "NNN", "label": "L",
             "documents": [{"date": "02/28/2026", "type": "Statements",
                            "document": "Brokerage Statement",
                            "filename": "Brokerage-Statement_2026-02-28_NNN.PDF"}]},
        ])
        # Tweak the PDF bytes so its sha256 differs.
        p = run1 / "statements" / "NNN" / "Brokerage-Statement_2026-02-28_NNN.PDF"
        original_sha = bronze.sha256_file(p)[0]
        p.write_bytes(p.read_bytes() + b"%CHURNED-BYTES%")
        new_sha = bronze.sha256_file(p)[0]
        assert original_sha != new_sha
        # Update manifest to record the new sha256.
        manifest = json.loads((run1 / "run.json").read_text())
        manifest["statements"][0]["documents"][0]["sha256"] = new_sha
        (run1 / "run.json").write_text(json.dumps(manifest))

        stats1 = load.load_run(migrated, run1, workers=1)
        migrated.commit()
        # Same logical doc, different sha256, second run — the
        # dispatcher should detect existing positions (and now
        # transactions, since the gate is logical-doc-key-based)
        # and skip the parse entirely.
        run2 = _make_bronze_run(tmp_path, "20260521T130000Z", [
            {"suffix": "NNN", "label": "L",
             "documents": [{"date": "02/28/2026", "type": "Statements",
                            "document": "Brokerage Statement",
                            "filename": "Brokerage-Statement_2026-02-28_NNN.PDF"}]},
        ])
        load.load_run(migrated, run2, workers=1)
        migrated.commit()
        # Positions inserted once across both runs.
        n_pos = migrated.execute(
            "SELECT COUNT(*) FROM historical_position_snapshots"
        ).fetchone()[0]
        assert n_pos == 2  # the two SYN rows
        # First-run stats: 2 positions inserted; second run sees
        # already-populated table and inserts 0 (logical-dedup
        # gate catches it).
        assert stats1["positions_inserted"] == 2


class TestAccountRegistrationLoad:
    """Loader tests for migration 0003 — the
    `accounts.account_registration` column populated from the
    parsed statement header, with a tax-form filename fallback
    for accounts whose statements didn't surface a label."""

    PARSED_WITH_REG = {
        "path": "<patched>",
        "period_start": "2026-02-01",
        "period_end": "2026-02-28",
        "transactions": [],
        "positions": [],
        "cash_summary": None,
        "account_registration": "Contributory IRA",
    }

    PARSED_NO_REG = dict(PARSED_WITH_REG, account_registration=None)

    def test_registration_populated_from_statement(
            self, monkeypatch, migrated, tmp_path):
        monkeypatch.setattr(
            load.pp, "parse_statement_pdf",
            lambda path, statement_year=None: dict(self.PARSED_WITH_REG),
        )
        run = _make_bronze_run(tmp_path, "20260520T120000Z", [
            {"suffix": "NNN", "label": "Demo …NNN",
             "documents": [{"date": "02/28/2026", "type": "Statements",
                            "document": "Brokerage Statement",
                            "filename": "Brokerage-Statement_2026-02-28_NNN.PDF"}]},
        ])
        stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert stats["account_registration_updated"] == 1
        row = migrated.execute(
            "SELECT account_registration FROM accounts "
            "WHERE account_external_id = 'NNN'"
        ).fetchone()
        assert row == ("Contributory IRA",)

    def test_label_change_keeps_statement_registration(
            self, monkeypatch, migrated, tmp_path):
        # A renamed account gets a new accounts row; the label its
        # statements printed carries over, and the 5498 fallback does not
        # overwrite it with the generic one.
        parsed = iter([dict(self.PARSED_WITH_REG,
                            account_registration="Roth Contributory IRA"),
                       dict(self.PARSED_NO_REG)])
        monkeypatch.setattr(load.pp, "parse_statement_pdf",
                            lambda path, statement_year=None: next(parsed))
        for run_ts, label, month in (("20260520T120000Z", "Old", "02"),
                                     ("20260620T120000Z", "New", "03")):
            run = _make_bronze_run(tmp_path, run_ts, [
                {"suffix": "MMM", "label": f"{label} …MMM",
                 "documents": [
                     {"date": f"{month}/28/2026", "type": "Statements",
                      "document": "Brokerage Statement",
                      "filename": f"Brokerage-Statement_2026-{month}-28_MMM.PDF"},
                     {"date": "05/01/2001", "type": "Tax Forms",
                      "document": "5498",
                      "filename": "5498---2000_2001-05-01_MMM.PDF"},
                 ]},
            ])
            load.load_run(migrated, run, workers=1)
            migrated.commit()
        rows = migrated.execute(
            "SELECT account_registration FROM accounts "
            "WHERE account_external_id = 'MMM' ORDER BY snapshot_at"
        ).fetchall()
        assert rows == [("Roth Contributory IRA",)] * 2

    def test_tax_form_fallback_5498_esa(
            self, monkeypatch, migrated, tmp_path):
        # Statement parser returns None — fallback should pick
        # up "Education Savings" from a 5498-ESA filename.
        monkeypatch.setattr(
            load.pp, "parse_statement_pdf",
            lambda path, statement_year=None: dict(self.PARSED_NO_REG),
        )
        run = _make_bronze_run(tmp_path, "20260520T120000Z", [
            {"suffix": "MMM", "label": "Demo …MMM",
             "documents": [
                 {"date": "02/28/2026", "type": "Statements",
                  "document": "Brokerage Statement",
                  "filename": "Brokerage-Statement_2026-02-28_MMM.PDF"},
                 {"date": "05/01/2001", "type": "Tax Forms",
                  "document": "5498-ESA",
                  "filename": "5498-ESA---2000_2001-05-01_MMM.PDF"},
             ]},
        ])
        load.load_run(migrated, run, workers=1)
        migrated.commit()
        row = migrated.execute(
            "SELECT account_registration FROM accounts "
            "WHERE account_external_id = 'MMM'"
        ).fetchone()
        assert row == ("Education Savings",)

    def test_tax_form_fallback_5498_ira(
            self, monkeypatch, migrated, tmp_path):
        # Same as above but the tax form is a plain 5498 (IRA,
        # not ESA) — fallback maps to "Contributory IRA".
        monkeypatch.setattr(
            load.pp, "parse_statement_pdf",
            lambda path, statement_year=None: dict(self.PARSED_NO_REG),
        )
        run = _make_bronze_run(tmp_path, "20260520T120000Z", [
            {"suffix": "MMM", "label": "Demo …MMM",
             "documents": [
                 {"date": "02/28/2026", "type": "Statements",
                  "document": "Brokerage Statement",
                  "filename": "Brokerage-Statement_2026-02-28_MMM.PDF"},
                 {"date": "05/01/2001", "type": "Tax Forms",
                  "document": "5498",
                  "filename": "5498---2000_2001-05-01_MMM.PDF"},
             ]},
        ])
        load.load_run(migrated, run, workers=1)
        migrated.commit()
        row = migrated.execute(
            "SELECT account_registration FROM accounts "
            "WHERE account_external_id = 'MMM'"
        ).fetchone()
        assert row == ("Contributory IRA",)

    def test_no_signal_leaves_column_null(
            self, monkeypatch, migrated, tmp_path):
        # Neither statement nor a 5498-style tax form — column
        # stays NULL and the gold adapter falls back to its
        # default at render time.
        monkeypatch.setattr(
            load.pp, "parse_statement_pdf",
            lambda path, statement_year=None: dict(self.PARSED_NO_REG),
        )
        run = _make_bronze_run(tmp_path, "20260520T120000Z", [
            {"suffix": "MMM", "label": "Demo …MMM",
             "documents": [
                 {"date": "02/28/2026", "type": "Statements",
                  "document": "Brokerage Statement",
                  "filename": "Brokerage-Statement_2026-02-28_MMM.PDF"},
                 {"date": "03/01/2001", "type": "Tax Forms",
                  "document": "1042-S",
                  "filename": "1042S---2000_2001-03-01_MMM.PDF"},
             ]},
        ])
        load.load_run(migrated, run, workers=1)
        migrated.commit()
        row = migrated.execute(
            "SELECT account_registration FROM accounts "
            "WHERE account_external_id = 'MMM'"
        ).fetchone()
        assert row == (None,)

    def test_tax_form_fallback_in_a_run_without_statements(
            self, migrated, tmp_path):
        # The fallback runs when the run brings no statement to parse.
        run = _make_bronze_run(tmp_path, "20260520T120000Z", [
            {"suffix": "MMM", "label": "Demo …MMM",
             "documents": [
                 {"date": "05/01/2001", "type": "Tax Forms",
                  "document": "5498",
                  "filename": "5498---2000_2001-05-01_MMM.PDF"},
             ]},
        ])
        stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert stats["account_registration_updated"] == 1
        row = migrated.execute(
            "SELECT account_registration FROM accounts "
            "WHERE account_external_id = 'MMM'"
        ).fetchone()
        assert row == ("Contributory IRA",)


class TestAccountNumberFullLoad:
    """Loader tests for `accounts.payload.account_number_full` —
    the api↔web bridge key harvested from statement-PDF page-1
    headers (INTEROP.md §1). Stored verbatim (dash kept), set only
    when every statement for an account agrees, carried forward
    through the accounts content-dedup, backfilled from bronze for
    accounts loaded before the parser existed, and — when first
    set by an incremental load — re-verified against the full
    bronze evidence so the end state never depends on load
    order."""

    PARSED_BASE = {
        "path": "<patched>",
        "period_start": "2026-02-01",
        "period_end": "2026-02-28",
        "transactions": [],
        "positions": [],
        "cash_summary": None,
        "account_registration": None,
        "account_number": "1234-5678",
    }

    @staticmethod
    def _patch_parser(monkeypatch, by_filename=None, number="1234-5678"):
        """Monkeypatch parse_statement_pdf; `by_filename` maps a
        filename substring to the account_number to return."""
        def _fake(path, statement_year=None):
            num = number
            if by_filename is not None:
                num = next((v for k, v in by_filename.items() if k in path),
                           None)
            return dict(TestAccountNumberFullLoad.PARSED_BASE,
                        account_number=num)
        monkeypatch.setattr(load.pp, "parse_statement_pdf", _fake)

    @staticmethod
    def _bronze(tmp_path, run_ts, filenames, label="Demo …NNN"):
        return _make_bronze_run(tmp_path, run_ts, [
            {"suffix": "NNN", "label": label,
             "documents": [
                 {"date": "02/28/2026", "type": "Statements",
                  "document": "Brokerage Statement", "filename": f}
                 for f in filenames
             ]},
        ])

    @staticmethod
    def _payloads(conn, suffix="NNN"):
        return [json.loads(r[0]) for r in conn.execute(
            "SELECT payload FROM accounts WHERE account_external_id = ?"
            " ORDER BY snapshot_at", (suffix,),
        ).fetchall()]

    def test_payload_populated_from_statement(
            self, monkeypatch, migrated, tmp_path):
        self._patch_parser(monkeypatch)
        run = self._bronze(tmp_path, "20260520T120000Z",
                           ["Brokerage-Statement_2026-02-28_NNN.PDF"])
        stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert stats["account_number_updated"] == 1
        payloads = self._payloads(migrated)
        assert len(payloads) == 1
        # Verbatim as printed — dash kept; gold normalizes at join.
        assert payloads[0]["account_number_full"] == "1234-5678"

    def test_dedup_carries_number_across_runs(
            self, monkeypatch, migrated, tmp_path):
        # Run 2 rebuilds the manifest payload without the number;
        # _upsert_account must carry it forward so the content-dedup
        # still collapses the two runs into one row.
        self._patch_parser(monkeypatch)
        run1 = self._bronze(tmp_path, "20260520T120000Z",
                            ["Brokerage-Statement_2026-02-28_NNN.PDF"])
        load.load_run(migrated, run1, workers=1)
        migrated.commit()
        run2 = self._bronze(tmp_path, "20260601T120000Z",
                            ["Brokerage-Statement_2026-02-28_NNN.PDF"])
        stats2 = load.load_run(migrated, run2, workers=1)
        migrated.commit()
        assert stats2["accounts_inserted"] == 0
        assert stats2["accounts_deduped"] == 1
        payloads = self._payloads(migrated)
        assert len(payloads) == 1
        assert payloads[0]["account_number_full"] == "1234-5678"

    def test_label_change_keeps_number_on_new_row(
            self, monkeypatch, migrated, tmp_path):
        self._patch_parser(monkeypatch)
        run1 = self._bronze(tmp_path, "20260520T120000Z",
                            ["Brokerage-Statement_2026-02-28_NNN.PDF"])
        load.load_run(migrated, run1, workers=1)
        migrated.commit()
        run2 = self._bronze(tmp_path, "20260601T120000Z",
                            ["Brokerage-Statement_2026-02-28_NNN.PDF"],
                            label="Renamed …NNN")
        load.load_run(migrated, run2, workers=1)
        migrated.commit()
        payloads = self._payloads(migrated)
        assert len(payloads) == 2
        assert all(p["account_number_full"] == "1234-5678"
                   for p in payloads)

    def test_conflicting_numbers_leave_key_absent(
            self, monkeypatch, migrated, tmp_path, caplog):
        import logging as _logging
        self._patch_parser(monkeypatch, by_filename={
            "2026-01-31": "1111-1111",
            "2026-02-28": "2222-2222",
        })
        run = self._bronze(tmp_path, "20260520T120000Z", [
            "Brokerage-Statement_2026-01-31_NNN.PDF",
            "Brokerage-Statement_2026-02-28_NNN.PDF",
        ])
        with caplog.at_level(_logging.WARNING, logger="schwab-web.load"):
            load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert any("conflicting full account numbers" in r.message
                   for r in caplog.records)
        payloads = self._payloads(migrated)
        assert len(payloads) == 1
        assert "account_number_full" not in payloads[0]

    def test_conflict_with_stored_value_clears_key(
            self, monkeypatch, migrated, tmp_path, caplog):
        import logging as _logging
        self._patch_parser(monkeypatch, by_filename={
            "2026-02-28": "1111-1111",
            "2026-03-31": "2222-2222",
        })
        run1 = self._bronze(tmp_path, "20260520T120000Z",
                            ["Brokerage-Statement_2026-02-28_NNN.PDF"])
        load.load_run(migrated, run1, workers=1)
        migrated.commit()
        assert self._payloads(migrated)[0]["account_number_full"] == "1111-1111"
        run2 = self._bronze(tmp_path, "20260601T120000Z",
                            ["Brokerage-Statement_2026-03-31_NNN.PDF"])
        with caplog.at_level(_logging.WARNING, logger="schwab-web.load"):
            load.load_run(migrated, run2, workers=1)
        migrated.commit()
        assert any("conflicting full account numbers" in r.message
                   for r in caplog.records)
        assert all("account_number_full" not in p
                   for p in self._payloads(migrated))

    def test_reapply_same_number_is_noop(
            self, monkeypatch, migrated, tmp_path):
        self._patch_parser(monkeypatch)
        run1 = self._bronze(tmp_path, "20260520T120000Z",
                            ["Brokerage-Statement_2026-02-28_NNN.PDF"])
        load.load_run(migrated, run1, workers=1)
        migrated.commit()
        run2 = self._bronze(tmp_path, "20260601T120000Z",
                            ["Brokerage-Statement_2026-03-31_NNN.PDF"])
        stats2 = load.load_run(migrated, run2, workers=1)
        migrated.commit()
        assert stats2["account_number_updated"] == 0
        assert self._payloads(migrated)[0]["account_number_full"] == "1234-5678"

    def test_backfill_populates_already_loaded_silver(
            self, monkeypatch, tmp_path):
        """A silver fully loaded before the parser existed gains the
        key on a plain re-run of load: the dump-run gate skips the
        bronze run (no statement re-parse), and the backfill re-reads
        just the headers from bronze."""
        args = _generation_args(tmp_path)
        self._bronze(args.bronze_dir, "20260520T120000Z",
                     ["Brokerage-Statement_2026-02-28_NNN.PDF"])

        # Initial load with a parser that surfaces no number.
        self._patch_parser(monkeypatch, number=None)
        self._patch_header_parser(monkeypatch, {})
        assert load.run_load(args) == 0

        # Re-run: statements must not re-parse (the run is already
        # loaded); the header-only backfill fills the key in.
        def _boom(path, statement_year=None):
            raise AssertionError("statement re-parsed on plain reload")
        monkeypatch.setattr(load.pp, "parse_statement_pdf", _boom)
        monkeypatch.setattr(load.pp, "parse_statement_account_number",
                            lambda path: "1234-5678")
        assert load.run_load(args) == 0

        payloads = self._payloads_at(args.silver_db)
        assert len(payloads) == 1
        assert payloads[0]["account_number_full"] == "1234-5678"

    def test_backfill_conflict_leaves_key_absent(
            self, monkeypatch, migrated, tmp_path, caplog):
        import logging as _logging
        self._patch_parser(monkeypatch, number=None)
        run = self._bronze(tmp_path, "20260520T120000Z", [
            "Brokerage-Statement_2026-01-31_NNN.PDF",
            "Brokerage-Statement_2026-02-28_NNN.PDF",
        ])
        load.load_run(migrated, run, workers=1)
        migrated.commit()

        def _by_path(path):
            return ("1111-1111" if "2026-01-31" in str(path)
                    else "2222-2222")
        monkeypatch.setattr(load.pp, "parse_statement_account_number",
                            _by_path)
        with caplog.at_level(_logging.WARNING, logger="schwab-web.load"):
            n = load._reconcile_account_numbers(migrated, [run])
        migrated.commit()
        assert n == 0
        assert any("conflicting full account numbers" in r.message
                   for r in caplog.records)
        assert all("account_number_full" not in p
                   for p in self._payloads(migrated))

    def test_backfill_noop_when_key_present(
            self, monkeypatch, migrated, tmp_path):
        self._patch_parser(monkeypatch)
        run = self._bronze(tmp_path, "20260520T120000Z",
                           ["Brokerage-Statement_2026-02-28_NNN.PDF"])
        load.load_run(migrated, run, workers=1)
        migrated.commit()

        def _boom(path):
            raise AssertionError("backfill re-read a covered account")
        monkeypatch.setattr(load.pp, "parse_statement_account_number",
                            _boom)
        assert load._reconcile_account_numbers(migrated, [run]) == 0

    @staticmethod
    def _patch_header_parser(monkeypatch, by_filename):
        """Monkeypatch the header-only reader the reconcile pass
        uses, mapping a filename substring to the number."""
        monkeypatch.setattr(
            load.pp, "parse_statement_account_number",
            lambda path: next(
                (v for k, v in by_filename.items() if k in str(path)),
                None),
        )

    def _payloads_at(self, db):
        conn = sqlite3.connect(str(db))
        try:
            return self._payloads(conn)
        finally:
            conn.close()

    def test_repin_after_clear_reverified_against_bronze(
            self, monkeypatch, tmp_path, caplog):
        """A conflict clears the key, and a later run agreeing with
        only one side of that conflict must not re-pin it: the
        reconcile pass re-checks the freshly set key against every
        statement in bronze — where the disagreeing header still
        lives — and clears it again."""
        import logging as _logging

        by = {
            "2026-01-31": "1111-1111",
            "2026-02-28": "2222-2222",
            "2026-03-31": "2222-2222",
        }
        self._patch_parser(monkeypatch, by_filename=by)
        self._patch_header_parser(monkeypatch, by)
        args = _generation_args(tmp_path)

        self._bronze(args.bronze_dir, "20260520T120000Z",
                     ["Brokerage-Statement_2026-01-31_NNN.PDF"])
        assert load.run_load(args) == 0
        assert (self._payloads_at(args.silver_db)[0]["account_number_full"]
                == "1111-1111")

        self._bronze(args.bronze_dir, "20260601T120000Z",
                     ["Brokerage-Statement_2026-02-28_NNN.PDF"])
        assert load.run_load(args) == 0
        assert all("account_number_full" not in p
                   for p in self._payloads_at(args.silver_db))

        self._bronze(args.bronze_dir, "20260610T120000Z",
                     ["Brokerage-Statement_2026-03-31_NNN.PDF"])
        with caplog.at_level(_logging.WARNING, logger="schwab-web.load"):
            assert load.run_load(args) == 0
        assert any("conflicting full account numbers" in r.message
                   for r in caplog.records)
        assert all("account_number_full" not in p
                   for p in self._payloads_at(args.silver_db))

    def test_incremental_pin_converges_with_force_rebuild(
            self, monkeypatch, tmp_path):
        """An incremental load over a silver whose runs predate the
        account-number parser must not pin the key from its one new
        statement: the reconcile pass replays the old bronze
        headers, finds the conflict, and leaves the key absent —
        the same end state a from-scratch rebuild of the identical
        bronze reaches."""
        args = _generation_args(tmp_path)

        # Parser-less era: statements load, no number surfaces.
        self._patch_parser(monkeypatch, number=None)
        self._patch_header_parser(monkeypatch, {})
        self._bronze(args.bronze_dir, "20260520T120000Z",
                     ["Brokerage-Statement_2026-01-31_NNN.PDF"])
        assert load.run_load(args) == 0

        # Parser era: the new statement disagrees with the old one,
        # which only the reconcile pass ever re-reads (its run is
        # dump_runs-skipped).
        by = {"2026-01-31": "1111-1111", "2026-02-28": "2222-2222"}
        self._patch_parser(monkeypatch, by_filename=by)
        self._patch_header_parser(monkeypatch, by)
        self._bronze(args.bronze_dir, "20260601T120000Z",
                     ["Brokerage-Statement_2026-02-28_NNN.PDF"])
        assert load.run_load(args) == 0
        incremental = self._payloads_at(args.silver_db)
        assert incremental
        assert all("account_number_full" not in p for p in incremental)

        # From-scratch rebuild of the same bronze tree.
        rebuild_args = _generation_args(tmp_path)
        rebuild_args.silver_db = tmp_path / "rebuild.db"
        assert load.run_load(rebuild_args) == 0
        rebuilt = self._payloads_at(rebuild_args.silver_db)
        assert rebuilt
        assert all("account_number_full" not in p for p in rebuilt)


class TestTxHistoryRowKey:
    def test_stable_for_identical_inputs(self):
        tx = {"Date": "01/02/2024", "Amount": "$1.00",
              "Description": "X", "Symbol": "ABC", "Action": "Buy"}
        assert load._tx_history_row_key(tx) == load._tx_history_row_key(tx)

    def test_differs_for_different_inputs(self):
        a = {"Date": "01/02/2024", "Amount": "$1.00",
             "Description": "X", "Symbol": "ABC", "Action": "Buy"}
        b = dict(a, Amount="$2.00")
        assert load._tx_history_row_key(a) != load._tx_history_row_key(b)


# ============================================================
# SHA-256-churn idempotency for transactions (the duplication bug)
# ============================================================

class TestSha256ChurnTransactionIdempotency:
    """Core regression tests for the sha256-churn duplication bug.

    Schwab regenerates PDFs on every download (INTEROP.md §3). Before
    migration 0004, each re-download produced a fresh set of activity_ids
    (sha256 was baked into the hash) and the per-sha256 insert gate let
    them all in, causing multiplicative duplication.

    Invariants verified here:
      1. Loading the same logical statement under N distinct sha256s
         produces exactly ONE set of transactions.
      2. Genuinely-distinct same-day same-amount transactions (different
         ordinal position within the statement) are preserved as
         separate rows.
      3. The logical_doc_key column is populated on inserted rows.
    """

    # Minimal parsed statement with two transactions on the same day.
    PARSED_TWO_TX = {
        "path": "<patched>",
        "period_start": "2026-01-01",
        "period_end": "2026-01-31",
        "transactions": [
            {"date": "2026-01-15", "category": "CashDividend",
             "action": "DividendReinvestment", "symbol": "SYN",
             "description": "SYNTH CORP DIV", "quantity": None,
             "price": None, "charges": None, "amount": 42.00,
             "realized_gain_loss": None, "term": None,
             "raw_lines": ["01/15 CashDividend SYNTH CORP DIV 42.00"]},
            {"date": "2026-01-15", "category": "CashDividend",
             "action": "DividendReinvestment", "symbol": "SYN",
             "description": "SYNTH CORP DIV", "quantity": None,
             "price": None, "charges": None, "amount": 42.00,
             "realized_gain_loss": None, "term": None,
             "raw_lines": ["01/15 CashDividend SYNTH CORP DIV 42.00"]},
        ],
        "positions": [],
        "cash_summary": None,
        "account_registration": None,
    }

    def _run_with_patched_parser(self, monkeypatch, migrated, tmp_path,
                                 run_ts: str, filename: str,
                                 pdf_bytes_extra: bytes = b"") -> dict:
        """Build a bronze run with a (possibly byte-tweaked) PDF and
        load it. Returns stats. `pdf_bytes_extra` forces a different
        sha256 while the logical document (account + date + filename)
        stays the same."""
        monkeypatch.setattr(
            load.pp, "parse_statement_pdf",
            lambda path, statement_year=None: dict(self.PARSED_TWO_TX),
        )
        run = _make_bronze_run(tmp_path, run_ts, [
            {"suffix": "NNN", "label": "Synthetic …NNN",
             "documents": [
                 {"date": "01/31/2026", "type": "Statements",
                  "document": "Brokerage Statement",
                  "filename": filename},
             ]},
        ])
        if pdf_bytes_extra:
            p = run / "statements" / "NNN" / filename
            p.write_bytes(p.read_bytes() + pdf_bytes_extra)
            new_sha = bronze.sha256_file(p)[0]
            manifest = json.loads((run / "run.json").read_text())
            manifest["statements"][0]["documents"][0]["sha256"] = new_sha
            (run / "run.json").write_text(json.dumps(manifest))
        return load.load_run(migrated, run, workers=1)

    def test_two_downloads_yield_one_set_of_transactions(
            self, monkeypatch, migrated, tmp_path):
        """Loading the same statement under two distinct sha256s must
        produce exactly the same two transaction rows — not four."""
        filename = "Brokerage-Statement_2026-01-31_NNN.PDF"
        # First download (original sha256).
        self._run_with_patched_parser(
            monkeypatch, migrated, tmp_path,
            "20260201T080000Z", filename,
        )
        migrated.commit()

        # Second download — tweak bytes to produce a different sha256,
        # but same logical document (same account + date + filename).
        self._run_with_patched_parser(
            monkeypatch, migrated, tmp_path,
            "20260202T090000Z", filename,
            pdf_bytes_extra=b"%SCHWAB-REGEN-STAMP-2%",
        )
        migrated.commit()

        rows = migrated.execute(
            "SELECT COUNT(*) FROM transactions "
            "WHERE account_external_id = 'NNN'"
        ).fetchone()[0]
        # Exactly 2 rows (one per transaction in the statement),
        # NOT 4 (which would happen if sha256-churn caused duplication).
        assert rows == 2, (
            f"expected 2 transactions after two sha256-churned loads, "
            f"got {rows}"
        )

    def test_four_downloads_yield_one_set_of_transactions(
            self, monkeypatch, migrated, tmp_path):
        """Four downloads (4 distinct sha256s, same logical content)
        must still yield exactly 2 rows — matching the worst
        case of 4 sha256s per statement (INTEROP.md §3)."""
        filename = "Brokerage-Statement_2026-01-31_NNN.PDF"
        for i, extra in enumerate([b"", b"V2", b"V3", b"V4"], start=1):
            run_ts = f"2026020{i}T08000{i}Z"
            self._run_with_patched_parser(
                monkeypatch, migrated, tmp_path,
                run_ts, filename,
                pdf_bytes_extra=extra,
            )
            migrated.commit()
        rows = migrated.execute(
            "SELECT COUNT(*) FROM transactions "
            "WHERE account_external_id = 'NNN'"
        ).fetchone()[0]
        assert rows == 2, (
            f"expected 2 transactions after 4 sha256-churned loads, "
            f"got {rows}"
        )

    def test_distinct_same_day_same_amount_transactions_preserved(
            self, monkeypatch, migrated, tmp_path):
        """Two genuinely-distinct transactions with identical
        (date, amount, description, symbol) must survive as SEPARATE
        rows — the ordinal index disambiguates them."""
        filename = "Brokerage-Statement_2026-01-31_NNN.PDF"
        self._run_with_patched_parser(
            monkeypatch, migrated, tmp_path,
            "20260201T080000Z", filename,
        )
        migrated.commit()
        rows = migrated.execute(
            "SELECT activity_id FROM transactions "
            "WHERE account_external_id = 'NNN' "
            "ORDER BY activity_id"
        ).fetchall()
        # Both rows exist and have distinct activity_ids.
        assert len(rows) == 2
        assert rows[0][0] != rows[1][0]

    def test_logical_doc_key_column_populated(
            self, monkeypatch, migrated, tmp_path):
        """Every inserted transaction must carry a non-NULL
        logical_doc_key so the load gate and --reparse delete work."""
        filename = "Brokerage-Statement_2026-01-31_NNN.PDF"
        self._run_with_patched_parser(
            monkeypatch, migrated, tmp_path,
            "20260201T080000Z", filename,
        )
        migrated.commit()
        null_count = migrated.execute(
            "SELECT COUNT(*) FROM transactions "
            "WHERE logical_doc_key IS NULL"
        ).fetchone()[0]
        assert null_count == 0

    def test_idempotent_same_run_ts_is_noop(
            self, monkeypatch, migrated, tmp_path):
        """Re-running load_run with the exact same run dir (same
        run_ts, same sha256) must not duplicate transactions. The
        dump_run PK prevents re-entry at the run level; this test
        covers the load-gate path."""
        filename = "Brokerage-Statement_2026-01-31_NNN.PDF"
        self._run_with_patched_parser(
            monkeypatch, migrated, tmp_path,
            "20260201T080000Z", filename,
        )
        migrated.commit()
        n_before = migrated.execute(
            "SELECT COUNT(*) FROM transactions"
        ).fetchone()[0]
        # Manually re-invoke the inserter (bypassing the
        # already_loaded dump_run gate) via _insert_statement_transactions
        # directly to confirm INSERT OR IGNORE holds.
        ldk = load._logical_doc_key("NNN", load.parse_doc_date("01/31/2026"),
                                    filename)
        for tx in self.PARSED_TWO_TX["transactions"]:
            load._insert_statement_transactions(
                migrated, "NNN", [tx], "any-sha256", ldk,
            )
        migrated.commit()
        n_after = migrated.execute(
            "SELECT COUNT(*) FROM transactions"
        ).fetchone()[0]
        assert n_before == n_after


# ============================================================
# Cross-run parse-dedup (parse markers, shared seen_logical_docs)
# ============================================================

class TestSeenLogicalDocsSharedAcrossRuns:
    """A statement that yields no transactions leaves no transaction row
    to detect on the next run. Its parse marker in `parsed_documents`
    closes the gate across runs and invocations instead. `--reparse`
    ignores the markers; there the invocation-wide `seen_logical_docs`
    set keeps each logical statement to one parse. Silver is identical
    either way — the skipped parse would only re-produce rows already
    present.
    """

    # Zero transactions, but positions + cash present.
    PARSED_ZERO_TX = {
        "path": "<patched>",
        "period_start": "2026-02-01",
        "period_end": "2026-02-28",
        "transactions": [],
        "positions": [
            {"instrument_key": "SYN1", "description": "Synthetic One",
             "quantity": 100.0, "market_price": 50.0,
             "market_value": 5000.0, "cost_basis": 4000.0,
             "unrealized_gain_loss": 1000.0, "accrued_interest": None,
             "est_yield": None, "est_annual_income": None,
             "pct_of_acct": "1%", "section": "Equities", "raw_lines": []},
        ],
        "cash_summary": {
            "opening_balance": 100.0, "closing_balance": 100.0,
            "deposits": 0.0, "withdrawals": 0.0, "purchases": 0.0,
            "sales_redemptions": 0.0, "dividends_interest": 0.0,
            "expenses": 0.0, "other_activity": 0.0,
            "total_credits": 0.0, "total_debits": 0.0,
            "currency_iso": "USD", "raw_line": "",
        },
        "account_registration": None,
    }

    def _bronze(self, tmp_path, run_ts, extra=b""):
        """One bronze run holding a single logical statement. `extra`
        appended to the PDF bytes forces a fresh sha256 (Schwab regen)
        while the logical document — account + date + filename — is
        unchanged."""
        run = _make_bronze_run(tmp_path, run_ts, [
            {"suffix": "NNN", "label": "L",
             "documents": [{"date": "02/28/2026", "type": "Statements",
                            "document": "Brokerage Statement",
                            "filename": "Brokerage-Statement_2026-02-28_NNN.PDF"}]},
        ])
        if extra:
            p = run / "statements" / "NNN" / \
                "Brokerage-Statement_2026-02-28_NNN.PDF"
            p.write_bytes(p.read_bytes() + extra)
            new_sha = bronze.sha256_file(p)[0]
            m = json.loads((run / "run.json").read_text())
            m["statements"][0]["documents"][0]["sha256"] = new_sha
            (run / "run.json").write_text(json.dumps(m))
        return run

    def _count_calls(self, monkeypatch):
        calls: list[str] = []

        def _counting(path, statement_year=None):
            calls.append(path)
            return dict(self.PARSED_ZERO_TX)

        monkeypatch.setattr(load.pp, "parse_statement_pdf", _counting)
        return calls

    def _counts(self, conn):
        return [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("historical_position_snapshots", "transactions",
                          "parsed_documents")]

    def test_a_parse_marker_skips_the_statement_in_a_later_run(
            self, monkeypatch, migrated, tmp_path):
        calls = self._count_calls(monkeypatch)
        run1 = self._bronze(tmp_path, "20260301T000000Z")
        run2 = self._bronze(tmp_path, "20260302T000000Z",
                            extra=b"%SCHWAB-REGEN-2%")
        load.load_run(migrated, run1, workers=1)
        load.load_run(migrated, run2, workers=1)
        migrated.commit()
        assert len(calls) == 1
        # One position row, no transactions, one marker.
        assert self._counts(migrated) == [1, 0, 1]

    def test_shared_set_parses_once_under_reparse(
            self, monkeypatch, migrated, tmp_path):
        calls = self._count_calls(monkeypatch)
        seen: set[tuple] = set()
        run1 = self._bronze(tmp_path, "20260301T000000Z")
        run2 = self._bronze(tmp_path, "20260302T000000Z",
                            extra=b"%SCHWAB-REGEN-2%")
        load.load_run(migrated, run1, reparse=True, workers=1,
                      seen_logical_docs=seen)
        stats2 = load.load_run(migrated, run2, reparse=True, workers=1,
                               seen_logical_docs=seen)
        migrated.commit()
        assert len(calls) == 1
        assert stats2["statements_logical_deduped"] == 1
        assert self._counts(migrated) == [1, 0, 1]

    def test_reparse_ignores_the_marker(self, monkeypatch, migrated, tmp_path):
        calls = self._count_calls(monkeypatch)
        load.load_run(migrated, self._bronze(tmp_path, "20260301T000000Z"),
                      workers=1)
        load.load_run(migrated, self._bronze(tmp_path, "20260302T000000Z",
                                             extra=b"%SCHWAB-REGEN-2%"),
                      reparse=True, workers=1)
        migrated.commit()
        assert len(calls) == 2
        assert self._counts(migrated) == [1, 0, 1]


class TestRollbackDoesNotPoisonSeenSet:
    """A bronze run that rolls back must not leave its logical docs marked
    seen in the invocation-scoped set. load_run marks a doc seen during
    the manifest walk, before the run commits; run_load snapshots the set
    before each run and restores it on failure. Without that restore, a
    doc first seen in a run that later fails would be skipped by every
    subsequent run, silently dropping its rows."""

    PARSED = {
        "path": "<patched>",
        "period_start": "2026-02-01",
        "period_end": "2026-02-28",
        "transactions": [],
        "positions": [
            {"instrument_key": "SYN1", "description": "Synthetic One",
             "quantity": 100.0, "market_price": 50.0,
             "market_value": 5000.0, "cost_basis": 4000.0,
             "unrealized_gain_loss": 1000.0, "accrued_interest": None,
             "est_yield": None, "est_annual_income": None,
             "pct_of_acct": "1%", "section": "Equities", "raw_lines": []},
        ],
        "cash_summary": None,
        "account_registration": None,
    }

    def test_failing_run_does_not_skip_doc_in_later_run(
            self, monkeypatch, tmp_path):
        args = _generation_args(tmp_path)
        bronze = args.bronze_dir
        filename = "Brokerage-Statement_2026-02-28_NNN.PDF"
        # Two runs carrying the same logical statement.
        for ts in ("20260301T000000Z", "20260302T000000Z"):
            _make_bronze_run(bronze, ts, [
                {"suffix": "NNN", "label": "L",
                 "documents": [{"date": "02/28/2026", "type": "Statements",
                                "document": "Brokerage Statement",
                                "filename": filename}]},
            ])

        parse_calls: list[str] = []

        def _counting(path, statement_year=None):
            parse_calls.append(path)
            return dict(self.PARSED)

        monkeypatch.setattr(load.pp, "parse_statement_pdf", _counting)

        # Fail the position insert on its first call (the first bronze
        # run) so that run rolls back; succeed on every later call.
        orig_insert = load._insert_position_snapshots
        insert_calls = {"n": 0}

        def _flaky_insert(*a, **k):
            insert_calls["n"] += 1
            if insert_calls["n"] == 1:
                raise RuntimeError("synthetic insert failure")
            return orig_insert(*a, **k)

        monkeypatch.setattr(load, "_insert_position_snapshots", _flaky_insert)

        db = args.silver_db
        # The rolled-back run makes the load exit 1; the later run loads.
        assert load.run_load(args) == 1

        conn = sqlite3.connect(str(db))
        try:
            n_pos = conn.execute(
                "SELECT COUNT(*) FROM historical_position_snapshots"
            ).fetchone()[0]
        finally:
            conn.close()
        # Run 1 marked the doc seen then rolled back; run 2 must take it
        # up again and insert it — one surviving position row. Its copy
        # holds the same bytes, so the parse cache serves run 1's parse.
        # With a poisoned seen-set run 2 would skip the doc and leave zero
        # rows.
        assert len(parse_calls) == 1
        assert n_pos == 1


class TestFailedCopyLeavesDocUnseen:
    """A logical document whose first copy fails to parse is taken from a
    later copy in the same invocation. Each document pass marks the doc
    seen before it parses it; a failed parse takes the mark back, so the
    later copy is not skipped as a duplicate of a copy that yielded
    nothing."""

    # (marker kind, manifest doc, patched module, parser name, result)
    CASES = {
        "statement": (
            {"date": "02/28/2026", "type": "Statements",
             "document": "Brokerage Statement",
             "filename": "Brokerage-Statement_2026-02-28_NNN.PDF"},
            "pp", "parse_statement_pdf",
            TestRollbackDoesNotPoisonSeenSet.PARSED),
        "third_party_distribution": (
            {"date": "01/23/2024", "type": "Letters",
             "document": "3rd Party Distribution",
             "filename": "3rd-Party-Distribution_2024-01-23_NNN.PDF"},
            "pp", "parse_distribution_pdf", []),
        "form_1099b": (
            {"date": "02/09/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": "XXXX-X999.XML"},
            "tf", "parse_1099b", {"lots": []}),
        "gain_loss_report": (
            {"date": "01/26/2022", "type": "Tax Forms",
             "document": "Year End Gain Loss Reporting - 2021",
             "filename": "Year-End-Gain-Loss-Reporting---2021_2022-01-26_NNN.PDF"},
            "tf", "parse_realized_report_pdf",
            {"lots": [], "incomplete": 0, "methods": [], "tax_year": 2021}),
    }

    @pytest.mark.parametrize("kind", list(CASES))
    def test_a_later_copy_replaces_a_failed_first_copy(
            self, monkeypatch, tmp_path, kind):
        doc, module, name, result = self.CASES[kind]
        args = _generation_args(tmp_path)
        bronze_dir = args.bronze_dir
        for ts in ("20260301T000000Z", "20260302T000000Z"):
            _make_doc_bronze(bronze_dir, ts, "NNN", [
                {**doc, "content": f"%PDF-1.4 stub {doc['filename']}\n"}])

        calls: list[str] = []

        def _first_fails(path, *a, **k):
            calls.append(str(path))
            if len(calls) == 1:
                raise ValueError("synthetic parse failure")
            return json.loads(json.dumps(result))

        monkeypatch.setattr(getattr(load, module), name, _first_fails)
        db = args.silver_db
        assert load.run_load(args) == 0
        conn = sqlite3.connect(str(db))
        try:
            markers = conn.execute(
                "SELECT COUNT(*) FROM parsed_documents"
                " WHERE document_kind = ?", (kind,)).fetchone()[0]
            n_pos = conn.execute(
                "SELECT COUNT(*) FROM historical_position_snapshots"
            ).fetchone()[0]
        finally:
            conn.close()
        assert len(calls) == 2
        assert markers == 1
        assert n_pos == (1 if kind == "statement" else 0)


# ============================================================
# 1099-B + 3rd-Party-Distribution load integration
# ============================================================

def _pdf_text(text):
    """A stand-in for extraction.pdfium: every PDF reads as `text`, or as
    what `text(path)` returns, on one page that holds no words."""
    def pdfium(path, *_, **__):
        page = text(path) if callable(text) else text
        return Extracted("pdfium", (Page(page, ((params_key({}), ()),)),))
    return pdfium


def _make_doc_bronze(root: Path, run_ts: str, suffix: str,
                     docs: list[dict]) -> Path:
    """Bronze run whose statements area holds arbitrary documents.

    Each doc: {date, type, document, filename, content}. `content` is
    written verbatim (real synthetic XML/CSV, or a stub PDF body), so
    the real parsers run against it where applicable. format is
    inferred from the extension."""
    run_dir = root / run_ts
    run_dir.mkdir(parents=True, exist_ok=True)
    stmts = []
    for d in docs:
        p = run_dir / "statements" / suffix / d["filename"]
        p.parent.mkdir(parents=True, exist_ok=True)
        content = d["content"]
        p.write_bytes(content.encode("utf-8") if isinstance(content, str)
                      else content)
        sha, _ = bronze.sha256_file(p)
        stmts.append({
            "date": d["date"], "type": d["type"],
            "document": d.get("document", ""), "filename": d["filename"],
            "format": d.get("format")
            or d["filename"].rsplit(".", 1)[-1].lower(),
            "size": p.stat().st_size, "sha256": sha,
        })
    manifest = {
        "run_ts": run_ts, "mode": "statements", "dry_run": False,
        "statements": [{"suffix": suffix, "label": f"Demo …{suffix}",
                        "documents": stmts}],
        "transactions": [],
    }
    (run_dir / "run.json").write_text(json.dumps(manifest))
    return run_dir


# A 2-lot synthetic 1099-B OFX-2.x XML (covered + Various lots).
_MINI_1099B_XML = (
    '<?xml version="1.0"?>\n<?OFX OFXHEADER="200" VERSION="200" ?>\n'
    "<OFX><TAX1099MSGSRSV1><TAX1099TRNRS><TAX1099RS>"
    "<TAX1099B_V100><TAXYEAR>2021</TAXYEAR><EXTDBINFO_V100>"
    "<PROCDET_V100><FORM8949CODE>D</FORM8949CODE><DTSALE>20211001</DTSALE>"
    "<SECNAME>SYNTH ALPHA CORP</SECNAME>"
    "<SALEDESCRIPTION>100.00 SYNTH ALPHA CORP</SALEDESCRIPTION>"
    "<NUMSHRS>100.000000</NUMSHRS><COSTBASIS>100.00</COSTBASIS>"
    "<SALESPR>3000.00</SALESPR><LONGSHORT>LONG</LONGSHORT>"
    "<DTAQD>20100104</DTAQD><NONCOVEREDSECURITY>N</NONCOVEREDSECURITY>"
    "<BASISNOTSHOWN>N</BASISNOTSHOWN></PROCDET_V100>"
    "<PROCDET_V100><FORM8949CODE>B</FORM8949CODE><DTSALE>20210615</DTSALE>"
    "<SECNAME>SYNTH BETA INC</SECNAME>"
    "<SALEDESCRIPTION>50.00 SYNTH BETA INC</SALEDESCRIPTION>"
    "<NUMSHRS>50.000000</NUMSHRS><COSTBASIS>500.00</COSTBASIS>"
    "<SALESPR>1000.00</SALESPR><LONGSHORT>SHORT</LONGSHORT><DTVAR>Y</DTVAR>"
    "<NONCOVEREDSECURITY>N</NONCOVEREDSECURITY>"
    "<BASISNOTSHOWN>N</BASISNOTSHOWN></PROCDET_V100>"
    "</EXTDBINFO_V100></TAX1099B_V100></TAX1099RS></TAX1099TRNRS>"
    "</TAX1099MSGSRSV1></OFX>"
)

# A 1-lot CSV twin whose security name is a sentinel — if it ever shows
# up in silver, the CSV was parsed when the XML twin should have won.
_MINI_1099B_CSV = (
    ":Account,XXXX-X999\r\n"
    "Form 1099 B\r\n"
    "1a,1b,1c,1d,1e,2,12\r\n"
    "Description of property,Date acquired,Date sold,Proceeds,"
    "Cost or other basis,Term,Basis reported\r\n"
    "9.00 CSV SENTINEL CORP,01/02/2020,03/04/2021,99.00,9.00,Long Term,X\r\n"
)


class TestForm1099bLoad:
    def test_xml_loads_sale_rows(self, migrated, tmp_path):
        run = _make_doc_bronze(tmp_path, "20260520T120000Z", "999", [
            {"date": "02/15/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": "XXXX-X999.XML", "content": _MINI_1099B_XML},
        ])
        stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert stats["form_1099b_transactions_inserted"] == 2
        rows = migrated.execute(
            "SELECT kind, instrument_key, source,"
            " json_extract(payload,'$.security_name'),"
            " json_extract(payload,'$.cost_basis'),"
            " json_extract(payload,'$.tax_year')"
            " FROM transactions WHERE source='form_1099b' ORDER BY timestamp"
        ).fetchall()
        assert rows == [
            ("Sale", None, "form_1099b", "SYNTH BETA INC", 500.0, 2021),
            ("Sale", None, "form_1099b", "SYNTH ALPHA CORP", 100.0, 2021),
        ]

    def test_xml_preferred_over_csv_twin(self, migrated, tmp_path):
        # XML + CSV share the base filename "XXXX-X999"; the loader must
        # parse exactly one (XML) — 2 rows, never the CSV sentinel.
        run = _make_doc_bronze(tmp_path, "20260520T120000Z", "999", [
            {"date": "02/15/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": "XXXX-X999.XML", "content": _MINI_1099B_XML},
            {"date": "02/15/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": "XXXX-X999.CSV", "content": _MINI_1099B_CSV},
        ])
        stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert stats["form_1099b_transactions_inserted"] == 2
        n = migrated.execute(
            "SELECT COUNT(*) FROM transactions WHERE source='form_1099b'"
        ).fetchone()[0]
        assert n == 2
        sentinel = migrated.execute(
            "SELECT COUNT(*) FROM transactions WHERE"
            " json_extract(payload,'$.security_name') = 'CSV SENTINEL CORP'"
        ).fetchone()[0]
        assert sentinel == 0

    def test_csv_fallback_when_no_xml(self, migrated, tmp_path):
        run = _make_doc_bronze(tmp_path, "20260520T120000Z", "999", [
            {"date": "02/15/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": "XXXX-X999.CSV", "content": _MINI_1099B_CSV},
        ])
        stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert stats["form_1099b_transactions_inserted"] == 1
        name = migrated.execute(
            "SELECT json_extract(payload,'$.security_name')"
            " FROM transactions WHERE source='form_1099b'"
        ).fetchone()[0]
        assert name == "CSV SENTINEL CORP"

    def test_reload_is_idempotent(self, migrated, tmp_path):
        docs = [{"date": "02/15/2022", "type": "Tax Forms",
                 "document": "1099 Composite and Year-End Summary - 2021",
                 "filename": "XXXX-X999.XML", "content": _MINI_1099B_XML}]
        load.load_run(migrated, _make_doc_bronze(
            tmp_path, "20260520T120000Z", "999", docs), workers=1)
        migrated.commit()
        # Re-download (new run_ts, same logical form). The base-filename
        # logical_doc_key gate must skip re-insertion.
        stats2 = load.load_run(migrated, _make_doc_bronze(
            tmp_path, "20260521T120000Z", "999", docs), workers=1)
        migrated.commit()
        assert stats2["form_1099b_transactions_inserted"] == 0
        n = migrated.execute(
            "SELECT COUNT(*) FROM transactions WHERE source='form_1099b'"
        ).fetchone()[0]
        assert n == 2

    def test_a_broken_first_copy_is_read_from_a_later_one(self, tmp_path):
        args = _generation_args(tmp_path)
        doc = {"date": "02/15/2022", "type": "Tax Forms",
               "document": "1099 Composite and Year-End Summary - 2021",
               "filename": "XXXX-X999.XML"}
        _make_doc_bronze(args.bronze_dir, "20260520T120000Z", "999", [
            {**doc, "content": _MINI_1099B_XML[:150]}])
        _make_doc_bronze(args.bronze_dir, "20260521T120000Z", "999", [
            {**doc, "content": _MINI_1099B_XML}])
        db = args.silver_db
        assert load.run_load(args) == 0
        conn = sqlite3.connect(str(db))
        try:
            n = conn.execute("SELECT COUNT(*) FROM transactions"
                             " WHERE source = 'form_1099b'").fetchone()[0]
        finally:
            conn.close()
        assert n == 2

    def _broken_xml_and_csv(self, tmp_path, xml_content):
        twin = {"date": "02/15/2022", "type": "Tax Forms",
                "document": "1099 Composite and Year-End Summary - 2021"}
        return _make_doc_bronze(tmp_path, "20260520T120000Z", "999", [
            {**twin, "filename": "XXXX-X999.XML", "content": xml_content},
            {**twin, "filename": "XXXX-X999.CSV", "content": _MINI_1099B_CSV},
        ])

    def _form_1099b_names(self, conn):
        return [r[0] for r in conn.execute(
            "SELECT json_extract(payload,'$.security_name')"
            " FROM transactions WHERE source='form_1099b'")]

    def test_an_xml_that_does_not_parse_is_read_from_its_csv_twin(
            self, migrated, tmp_path):
        run = self._broken_xml_and_csv(tmp_path, _MINI_1099B_XML[:150])
        stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert stats["form_1099b_transactions_inserted"] == 1
        assert stats["form_1099b_parse_errors"] == 0
        assert self._form_1099b_names(migrated) == ["CSV SENTINEL CORP"]
        (sha,) = migrated.execute(
            "SELECT source_sha256 FROM parsed_documents"
            " WHERE document_kind = 'form_1099b'").fetchone()
        assert sha == bronze.sha256_file(
            run / "statements" / "999" / "XXXX-X999.CSV")[0]

    def test_an_xml_missing_on_disk_is_read_from_its_csv_twin(
            self, migrated, tmp_path):
        run = self._broken_xml_and_csv(tmp_path, _MINI_1099B_XML)
        (run / "statements" / "999" / "XXXX-X999.XML").unlink()
        stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert stats["documents_missing_on_disk"] == 1
        assert self._form_1099b_names(migrated) == ["CSV SENTINEL CORP"]

    def test_a_form_whose_twins_both_fail_is_given_back(
            self, monkeypatch, migrated, tmp_path):
        calls = []

        def _boom(path, fmt=None):
            calls.append(fmt)
            raise ValueError("synthetic parse failure")
        monkeypatch.setattr(load.tf, "parse_1099b", _boom)
        run = self._broken_xml_and_csv(tmp_path, _MINI_1099B_XML)
        stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert calls == ["xml", "csv"]
        assert stats["form_1099b_parse_errors"] == 1
        assert self._form_1099b_names(migrated) == []
        assert migrated.execute(
            "SELECT COUNT(*) FROM parsed_documents").fetchone()[0] == 0

    def test_reparse_parse_failure_preserves_prior_rows(
            self, monkeypatch, migrated, tmp_path):
        """A parse that fails during --reparse must NOT drop the prior
        rows (delete happens only after a successful parse)."""
        docs = [{"date": "02/15/2022", "type": "Tax Forms",
                 "document": "1099 Composite and Year-End Summary - 2021",
                 "filename": "XXXX-X999.XML", "content": _MINI_1099B_XML}]
        load.load_run(migrated, _make_doc_bronze(
            tmp_path, "20260520T120000Z", "999", docs), workers=1)
        migrated.commit()
        n0 = migrated.execute(
            "SELECT COUNT(*) FROM transactions WHERE source='form_1099b'"
        ).fetchone()[0]
        assert n0 == 2

        def _boom(path, fmt=None):
            raise RuntimeError("synthetic parse failure")
        monkeypatch.setattr(load.tf, "parse_1099b", _boom)
        stats = load.load_run(migrated, _make_doc_bronze(
            tmp_path, "20260521T120000Z", "999", docs),
            reparse=True, workers=1)
        migrated.commit()
        assert stats["form_1099b_parse_errors"] == 1
        assert stats["transactions_reparsed"] == 0   # delete not performed
        n1 = migrated.execute(
            "SELECT COUNT(*) FROM transactions WHERE source='form_1099b'"
        ).fetchone()[0]
        assert n1 == n0 == 2                          # prior rows preserved

    def test_pdf_only_form_is_coverage_gap(self, migrated, tmp_path):
        run = _make_doc_bronze(tmp_path, "20260520T120000Z", "999", [
            {"date": "02/15/2019", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2018",
             "filename": "XXXX-X999.PDF", "content": "%PDF-1.4 stub\n"},
        ])
        stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert stats["form_1099b_transactions_inserted"] == 0
        assert stats["form_1099b_pdf_only"] == 1

    def test_a_pdf_with_a_machine_readable_twin_is_no_coverage_gap(
            self, monkeypatch, migrated, tmp_path):
        # The PDF is named apart from its XML twin; the manifest row they
        # share (date and document) pairs them.
        monkeypatch.setattr(load.extraction, "pdfium", _pdf_text(""))
        pdf = "1099-Composite-and-Year-End-Summary---2021_2022-02-15_999.PDF"
        run = _make_doc_bronze(tmp_path, "20260520T120000Z", "999", [
            {"date": "02/15/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": "XXXX-X999.XML", "content": _MINI_1099B_XML},
            {"date": "02/15/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": pdf, "content": f"%PDF-1.4 stub {pdf}\n"},
        ])
        stats = load.load_run(migrated, run, workers=1)
        assert stats["form_1099b_transactions_inserted"] == 2
        assert stats["form_1099b_pdf_only"] == 0


class TestDistributionLoad:
    _SYNTH_ROWS = [{
        "date": "2024-01-23", "direction": "out", "method": "schwab_third_party",
        "counterparty": "SYNTH FAMILY TRUST", "counterparty_bank": None,
        "counterparty_account_suffix": "321", "kind": "Transfer Out",
        "amount": 1250.0, "symbol": "VTI", "instrument_key": "VTI",
        "description": "Securities transfer out to SYNTH FAMILY TRUST",
        "transfer_kind": "securities", "security_symbol": "VTI",
        "quantity": 12.5, "market_value": 1250.0,
    }]

    def _bronze(self, tmp_path, run_ts="20260520T120000Z",
                filename="3rd-Party-Distribution_2024-01-23_999.PDF"):
        return _make_doc_bronze(tmp_path, run_ts, "999", [
            {"date": "01/23/2024", "type": "Letters",
             "document": "3rd Party Distribution",
             "filename": filename, "content": f"%PDF-1.4 stub {filename}\n"},
        ])

    def test_distribution_letter_loads(self, monkeypatch, migrated, tmp_path):
        monkeypatch.setattr(load.pp, "parse_distribution_pdf",
                            lambda path: [dict(r) for r in self._SYNTH_ROWS])
        stats = load.load_run(migrated, self._bronze(tmp_path), workers=1)
        migrated.commit()
        assert stats["distribution_transactions_inserted"] == 1
        row = migrated.execute(
            "SELECT kind, instrument_key, source,"
            " json_extract(payload,'$.transfer_kind'),"
            " json_extract(payload,'$.counterparty'),"
            " json_extract(payload,'$.market_value')"
            " FROM transactions WHERE source='third_party_distribution'"
        ).fetchone()
        assert row == ("Transfer Out", "VTI", "third_party_distribution",
                       "securities", "SYNTH FAMILY TRUST", 1250.0)

    def test_distribution_reload_is_idempotent(
            self, monkeypatch, migrated, tmp_path):
        monkeypatch.setattr(load.pp, "parse_distribution_pdf",
                            lambda path: [dict(r) for r in self._SYNTH_ROWS])
        load.load_run(migrated, self._bronze(tmp_path), workers=1)
        migrated.commit()
        stats2 = load.load_run(
            migrated, self._bronze(tmp_path, run_ts="20260521T120000Z"),
            workers=1)
        migrated.commit()
        assert stats2["distribution_transactions_inserted"] == 0
        n = migrated.execute(
            "SELECT COUNT(*) FROM transactions"
            " WHERE source='third_party_distribution'"
        ).fetchone()[0]
        assert n == 1

    def test_a_letter_without_rows_is_parsed_once(
            self, monkeypatch, migrated, tmp_path):
        calls: list = []
        monkeypatch.setattr(load.pp, "parse_distribution_pdf",
                            lambda path: calls.append(path) or [])
        for run_ts in ("20260520T120000Z", "20260521T120000Z"):
            load.load_run(migrated, self._bronze(tmp_path, run_ts=run_ts),
                          workers=1)
            migrated.commit()
        assert len(calls) == 1

    def test_reparse_parse_failure_preserves_prior_rows(
            self, monkeypatch, migrated, tmp_path):
        monkeypatch.setattr(load.pp, "parse_distribution_pdf",
                            lambda path: [dict(r) for r in self._SYNTH_ROWS])
        load.load_run(migrated, self._bronze(tmp_path), workers=1)
        migrated.commit()

        def _boom(path):
            raise RuntimeError("synthetic parse failure")
        monkeypatch.setattr(load.pp, "parse_distribution_pdf", _boom)
        stats = load.load_run(
            migrated, self._bronze(tmp_path, run_ts="20260521T120000Z"),
            reparse=True, workers=1)
        migrated.commit()
        assert stats["distribution_parse_errors"] == 1
        assert stats["transactions_reparsed"] == 0
        n = migrated.execute(
            "SELECT COUNT(*) FROM transactions"
            " WHERE source='third_party_distribution'"
        ).fetchone()[0]
        assert n == 1                                # prior row preserved

    def test_parsed_once_per_invocation_under_reparse(
            self, monkeypatch, migrated, tmp_path):
        calls: list[str] = []

        def parse(path):
            calls.append(path)
            return [dict(r) for r in self._SYNTH_ROWS]

        monkeypatch.setattr(load.pp, "parse_distribution_pdf", parse)
        seen: set[tuple] = set()
        for run_ts in ("20260520T120000Z", "20260521T120000Z"):
            load.load_run(migrated, self._bronze(tmp_path, run_ts=run_ts),
                          reparse=True, workers=1, seen_logical_docs=seen)
        migrated.commit()
        assert len(calls) == 1
        assert migrated.execute(
            "SELECT COUNT(*) FROM transactions"
            " WHERE source='third_party_distribution'").fetchone()[0] == 1


# ============================================================
# Parser generations — a moved parser implies --reparse
# ============================================================

def _generation_args(tmp_path):
    import argparse
    (tmp_path / "bronze").mkdir(exist_ok=True)
    return argparse.Namespace(
        silver_db=tmp_path / "silver.db",
        bronze_dir=tmp_path / "bronze",
        migrations_dir=MIGRATIONS_DIR,
        reparse=False, workers=1, verbose=False, force=False,
    )


def _seed_snapshot_rows(db):
    conn = sqlite3.connect(str(db))
    try:
        conn.execute(
            "INSERT OR REPLACE INTO historical_position_snapshots ("
            "as_of_date, account_external_id, instrument_key, quantity, "
            "source_sha256, payload) "
            "VALUES (1700000000, '1234', 'ABCDE1234', 1.0, 'sha0', '{}')")
        conn.execute(
            "INSERT OR REPLACE INTO historical_cash_balances ("
            "period_end, period_start, account_external_id, currency_iso, "
            "closing_balance, source_sha256, payload) "
            "VALUES (1700000000, 1697500000, '1234', 'USD', 1.0, "
            "'sha0', '{}')")
        conn.execute(
            "INSERT OR REPLACE INTO open_lots ("
            "as_of_date, account_external_id, instrument_key, lot_index, "
            "quantity, source_sha256, payload) "
            "VALUES (1700000000, '1234', 'ABCDE1234', 0, 1.0, 'sha0', '{}')")
        conn.commit()
    finally:
        conn.close()


def _snapshot_row_count(db):
    conn = sqlite3.connect(str(db))
    try:
        return sum(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                   for t in load._SNAPSHOT_TABLES)
    finally:
        conn.close()


def test_a_moved_parser_purges_the_snapshot_tables(tmp_path):
    # Neither table has a delete path of its own — `--reparse` deletes only
    # from `transactions` — and both key on parser output, so a moved
    # capture would strand the old row under a key nothing writes again.
    args = _generation_args(tmp_path)
    assert load.run_load(args) == 0          # stamps the current generation
    _seed_snapshot_rows(args.silver_db)

    conn = sqlite3.connect(str(args.silver_db))
    load.silver.stamp_generation(
        conn, load.WALK_SCOPE, "an older parser")
    conn.commit()
    conn.close()

    assert load.run_load(args) == 0
    assert _snapshot_row_count(args.silver_db) == 0


def test_a_failed_run_leaves_the_generation_unstamped(tmp_path, monkeypatch):
    # A purge removed the run's rows and its dump_runs row survives the
    # rollback, so a stamped generation would skip the run for good.
    args = _generation_args(tmp_path)
    _make_bronze_run(args.bronze_dir, "20260520T120000Z", [])
    assert load.run_load(args) == 0
    conn = sqlite3.connect(str(args.silver_db))
    load.silver.stamp_generation(
        conn, load.WALK_SCOPE, "an older parser")
    conn.commit()
    conn.close()

    def boom(*_a, **_k):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(load, "load_run", boom)
    assert load.run_load(args) == 1
    conn = sqlite3.connect(str(args.silver_db))
    try:
        assert load.silver.stale_generation(
            conn, load.WALK_SCOPE, load.WALK_GENERATION)
    finally:
        conn.close()


def test_an_unmoved_parser_leaves_the_snapshot_tables_alone(tmp_path):
    args = _generation_args(tmp_path)
    assert load.run_load(args) == 0
    _seed_snapshot_rows(args.silver_db)

    assert load.run_load(args) == 0
    assert _snapshot_row_count(args.silver_db) == 3


def test_an_explicit_reparse_still_purges_a_moved_generation(tmp_path):
    # The purge is the only delete path these tables have. Gating it on
    # `reparse` rather than on the generation let `load --reparse` over a
    # moved parser re-walk the archive, insert the re-keyed rows beside the
    # old ones, and then stamp the generation current — putting that miss
    # permanently out of reach of any later load.
    args = _generation_args(tmp_path)
    assert load.run_load(args) == 0
    _seed_snapshot_rows(args.silver_db)

    conn = sqlite3.connect(str(args.silver_db))
    load.silver.stamp_generation(
        conn, load.WALK_SCOPE, "an older parser")
    conn.commit()
    conn.close()

    args.reparse = True
    assert load.run_load(args) == 0
    assert _snapshot_row_count(args.silver_db) == 0


# ---------------------------------------------------------------------------
# Statement positions: one instrument on several rows, and the account-value
# check every statement is held to.
# ---------------------------------------------------------------------------

def _pos(key, qty, mv, cost=None, ugl=None, lots=None):
    return {"instrument_key": key, "quantity": qty, "market_value": mv,
            "cost_basis": cost, "unrealized_gain_loss": ugl,
            "market_price": 10.0, "section": "Equities", "raw_lines": [key],
            "lots": lots or []}


def _lot(qty, cost, acquired, footnotes=None):
    return {"quantity": qty, "unit_cost": cost / qty, "cost_basis": cost,
            "acquired_date": acquired, "unrealized_gain_loss": 1.0,
            "holding_days": 30, "term": "SHORT", "footnotes": footnotes,
            "raw_line": f"{qty} {cost} {acquired}"}


def _open_lots(conn):
    return conn.execute(
        "SELECT as_of_date, instrument_key, lot_index, quantity, cost_basis,"
        " acquired_date, term, covered, footnotes, json(payload)"
        " FROM open_lots ORDER BY as_of_date, instrument_key, lot_index"
    ).fetchall()


class TestStatementPositions:
    def test_one_instrument_on_two_rows_is_summed(self, migrated):
        # silver keys a position by instrument, so the second row would
        # otherwise overwrite the first and its value would be lost.
        n = load._insert_position_snapshots(
            migrated, "001", 1700000000,
            [_pos("XDUP", 30.0, 300.0, 250.0, 50.0),
             _pos("XMPL", 10.0, 100.0),
             _pos("XDUP", 20.0, 200.0, None, None)],
            "sha", "ldk")
        assert n == 2
        rows = dict((r[0], r[1:]) for r in migrated.execute(
            "SELECT instrument_key, quantity, market_value, cost_basis "
            "FROM historical_position_snapshots"))
        # A part with no cost makes the summed cost unknown, not partial.
        assert rows == {"XDUP": (50.0, 500.0, None), "XMPL": (10.0, 100.0, None)}

    def test_lots_land_in_open_lots(self, migrated):
        load._insert_position_snapshots(
            migrated, "001", 1700000000,
            [_pos("XMPL", 15.0, 150.0, 120.0, 30.0,
                  [_lot(10.0, 80.0, "2022-01-03", ["t"]),
                   _lot(5.0, 40.0, None)]),
             _pos("XNOL", 1.0, 10.0)],
            "sha", "ldk")
        assert _open_lots(migrated) == [
            (1700000000, "XMPL", 0, 10.0, 80.0, "2022-01-03", "SHORT", None, "t",
             '{"holding_days":30,"raw_line":"10.0 80.0 2022-01-03"}'),
            (1700000000, "XMPL", 1, 5.0, 40.0, None, "SHORT", None, None,
             '{"holding_days":30,"raw_line":"5.0 40.0 None"}'),
        ]

    def test_lots_of_one_instrument_on_two_rows_keep_print_order(self, migrated):
        load._insert_position_snapshots(
            migrated, "001", 1700000000,
            [_pos("XDUP", 10.0, 100.0, 80.0, 20.0, [_lot(10.0, 80.0, "2022-01-03")]),
             _pos("XDUP", 5.0, 50.0, 40.0, 10.0, [_lot(5.0, 40.0, "2022-02-03")])],
            "sha", "ldk")
        assert [(r[2], r[5]) for r in _open_lots(migrated)] == [
            (0, "2022-01-03"), (1, "2022-02-03")]

    def test_a_reparse_replaces_the_statement_lots(self, migrated):
        two = [_lot(10.0, 80.0, "2022-01-03"), _lot(5.0, 40.0, "2022-02-03")]
        load._insert_position_snapshots(
            migrated, "001", 1700000000,
            [_pos("XMPL", 15.0, 150.0, 120.0, 30.0, two)], "sha", "ldk")
        load._insert_position_snapshots(
            migrated, "001", 1700086400,
            [_pos("XMPL", 15.0, 150.0, 120.0, 30.0, two)], "sha", "ldk")
        load._insert_position_snapshots(
            migrated, "001", 1700000000,
            [_pos("XMPL", 10.0, 100.0, 80.0, 20.0, two[:1])], "sha2", "ldk")
        # The re-parsed statement's lots replace its old ones; another
        # statement's lots stay.
        assert [(r[0], r[2]) for r in _open_lots(migrated)] == [
            (1700000000, 0), (1700086400, 0), (1700086400, 1)]

    def test_a_statement_that_does_not_add_up_is_reported(self, caplog):
        parsed = {"account_value": 1000.0,
                  "cash_summary": {"closing_balance": 100.0},
                  "positions": [_pos("XMPL", 10.0, 850.0)]}
        with caplog.at_level("WARNING", logger=load.log.name):
            load._check_account_value(parsed, "doc-1")
        # The difference alone: the balances stay out of the log.
        assert "by -50.00" in caplog.text
        assert "950.00" not in caplog.text and "1000.00" not in caplog.text

    def test_a_statement_that_adds_up_is_silent(self, caplog):
        parsed = {"account_value": 1000.0,
                  "cash_summary": {"closing_balance": 150.0},
                  "positions": [_pos("XMPL", 10.0, 850.0)]}
        with caplog.at_level("WARNING", logger=load.log.name):
            load._check_account_value(parsed, "doc-1")
        assert caplog.text == ""


# ---------------------------------------------------------------------------
# Open lots reach a silver loaded before migration 0006: the parser change
# moves the parser generation, and the re-parse fills the holding's cost
# basis and its lots.
# ---------------------------------------------------------------------------

_LEGACY_STATEMENT_TEXT = (
    "Investment Detail - Equities\n"
    "EXAMPLE CORP (M) 10.0000 12.00000 120.00 100% 20.00 N/A N/A\n"
    "SYMBOL: XMPL 10.0000 10.0000 100.00 03/15/22 20.00 400 Long-Term\n"
    "Total Investment Detail 120.00\n"
)


def test_a_silver_loaded_before_open_lots_gains_them_on_the_next_load(
        tmp_path, monkeypatch):
    args = _generation_args(tmp_path)
    _make_bronze_run(args.bronze_dir, "20260520T120000Z", [
        {"suffix": "NNN", "label": "Demo …NNN",
         "documents": [{"date": "06/30/2022", "type": "Statements",
                        "document": "Brokerage Statement",
                        "filename": "Brokerage-Statement_2022-06-30_NNN.PDF"}]},
    ])
    as_of = load.parse_doc_date("06/30/2022")

    # A silver at schema 5, written by an older parser that left the
    # single-lot holding without a cost basis.
    early = tmp_path / "m"
    early.mkdir()
    for f in sorted(MIGRATIONS_DIR.glob("000[1-5]_*.sql")):
        (early / f.name).write_text(f.read_text())
    conn = sqlite3.connect(str(args.silver_db))
    load.silver.apply_migrations(conn, early)
    conn.execute(
        "INSERT INTO historical_position_snapshots (as_of_date,"
        " account_external_id, instrument_key, quantity, market_value,"
        " cost_basis, source_sha256, payload)"
        " VALUES (?, 'NNN', 'XMPL', 10.0, 120.0, NULL, 'sha0', '{}')",
        (as_of,))
    load.silver.stamp_generation(
        conn, load.WALK_SCOPE, "an older parser")
    conn.commit()
    conn.close()

    monkeypatch.setattr(load.extraction, "pdfium",
                        _pdf_text(_LEGACY_STATEMENT_TEXT))
    assert load.run_load(args) == 0

    conn = sqlite3.connect(str(args.silver_db))
    try:
        assert load.silver.current_schema_version(conn) == _HEAD_VERSION
        assert conn.execute(
            "SELECT cost_basis FROM historical_position_snapshots"
            " WHERE instrument_key = 'XMPL'").fetchall() == [(100.0,)]
        assert [r[:7] for r in _open_lots(conn)] == [
            (as_of, "XMPL", 0, 10.0, 100.0, "2022-03-15", "LONG")]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Realized lots (migration 0007): 1099-B lots, Year-End Summary and Gain/Loss
# Report sections into closed_lots, and a Gain/Loss Report's cost-basis
# methods into cost_basis_methods.
# ---------------------------------------------------------------------------

_MINI_YES_TEXT = (
    "TAX YEAR 2021\n"
    "Short-Term Realized Gain or (Loss)\n"
    "This section is for covered securities and corresponds to transactions"
    " reported on your 1099-B. Report on Form 8949, Part I, with Box A checked.\n"
    "Description OR\n"
    "Gain or (Loss)\n"
    "SYNTH BETA INC 000000BB2 50.00 Various 06/15/21 $ 1,000.00 $ 500.00 -- $ 500.00 \n"
    "Total Short-Term $ 1,000.00 $ 500.00 -- $ 500.00\n"
    "Long-Term Realized Gain or (Loss)\n"
    "The transactions in this section are not reported on Form 1099-B or to"
    " the IRS. Report on Form 8949, Part II, with Box F checked.\n"
    "Description OR\n"
    "Gain or (Loss)\n"
    "SYNTH OMEGA LTD 000000OO9 4.00 01/04/10 10/01/21 $ 80.00 $ 20.00 -- $ 60.00 \n"
    "Total Long-Term $ 80.00 $ 20.00 -- $ 60.00\n"
)

_MINI_GLR_TEXT = (
    "2021 Year-End Schwab Gain/Loss Report\n"
    "Realized Gain or (Loss)\n"
    "Accounting Method \n"
    "Mutual Funds: First In First Out \n"
    "All Other Investments: High Cost \n"
    "Long-Term Quantity/Par\n"
    "Gain or (Loss)\n"
    "SYNTH OMEGA LTD: XOMG 4.0000 01/04/10 10/01/21 $80.00 $20.00 $60.00\n"
    "Total Long-Term $80.00 $20.00 $60.00\n"
)


def _closed_lots(conn):
    return conn.execute(
        "SELECT document_kind, lot_index, security_name, instrument_key,"
        " quantity, acquired_date, disposed_date, proceeds, cost_basis,"
        " realized_gain_loss, term, covered, form_8949_box, tax_year"
        " FROM closed_lots ORDER BY document_kind, logical_doc_key, lot_index"
    ).fetchall()


class TestClosedLotsLoad:
    _YES = "1099-Composite-and-Year-End-Summary---2021_2022-02-09_999.PDF"
    _GLR = "Year-End-Gain-Loss-Reporting---2021_2022-01-26_999.PDF"

    def _bronze(self, tmp_path, run_ts="20260520T120000Z"):
        return _make_doc_bronze(tmp_path, run_ts, "999", [
            {"date": "02/15/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": "XXXX-X999.XML", "content": _MINI_1099B_XML},
            {"date": "02/09/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": self._YES, "content": f"%PDF-1.4 stub {self._YES}\n"},
            {"date": "01/26/2022", "type": "Tax Forms",
             "document": "Year End Gain Loss Reporting - 2021",
             "filename": self._GLR, "content": f"%PDF-1.4 stub {self._GLR}\n"},
        ])

    @staticmethod
    def _patch_pdf_text(monkeypatch, calls=None):
        def text(path):
            if calls is not None:
                calls.append(Path(path).name)
            return (_MINI_GLR_TEXT if "Gain-Loss" in str(path)
                    else _MINI_YES_TEXT)
        monkeypatch.setattr(load.extraction, "pdfium", _pdf_text(text))

    def test_a_1099b_lot_lands_in_transactions_and_closed_lots(
            self, monkeypatch, migrated, tmp_path):
        self._patch_pdf_text(monkeypatch)
        stats = load.load_run(migrated, self._bronze(tmp_path), workers=1)
        migrated.commit()
        assert stats["form_1099b_transactions_inserted"] == 2
        assert stats["closed_lots_inserted"] == 5
        rows = [r for r in _closed_lots(migrated) if r[0] == "form_1099b"]
        assert rows == [
            ("form_1099b", 0, "SYNTH ALPHA CORP", None, 100.0, "2010-01-04",
             "2021-10-01", 3000.0, 100.0, None, "LONG", 1, "D", 2021),
            ("form_1099b", 1, "SYNTH BETA INC", None, 50.0, "Various",
             "2021-06-15", 1000.0, 500.0, None, "SHORT", 1, "B", 2021),
        ]
        # The same sale also prints in the Year-End Summary; silver keeps both.
        yes = [r for r in _closed_lots(migrated) if r[0] == "year_end_summary"]
        assert [(r[2], r[3], r[8], r[9], r[11], r[12]) for r in yes] == [
            ("SYNTH BETA INC", "000000BB2", 500.0, 500.0, 1, "A"),
            ("SYNTH OMEGA LTD", "000000OO9", 20.0, 60.0, None, "F"),
        ]
        glr = [r for r in _closed_lots(migrated) if r[0] == "gain_loss_report"]
        assert [(r[3], r[8], r[10], r[13]) for r in glr] == [("XOMG", 20.0, "LONG", 2021)]

    def test_methods_land_in_cost_basis_methods(self, monkeypatch, migrated, tmp_path):
        self._patch_pdf_text(monkeypatch)
        load.load_run(migrated, self._bronze(tmp_path), workers=1)
        migrated.commit()
        rows = migrated.execute(
            "SELECT account_external_id, as_of_date, tax_year, asset_class, method"
            " FROM cost_basis_methods ORDER BY asset_class").fetchall()
        as_of = load.parse_doc_date("01/26/2022")
        assert rows == [("999", as_of, 2021, "All Other Investments", "High Cost"),
                        ("999", as_of, 2021, "Mutual Funds", "First In First Out")]

    def test_a_report_is_parsed_once_and_replaced_on_reparse(
            self, monkeypatch, migrated, tmp_path):
        calls: list[str] = []
        self._patch_pdf_text(monkeypatch, calls)
        load.load_run(migrated, self._bronze(tmp_path), workers=1)
        # A later run that carries the same reports leaves them alone.
        load.load_run(migrated, self._bronze(tmp_path, "20260521T120000Z"),
                      workers=1)
        assert sorted(calls) == sorted([self._YES, self._GLR])
        n = len(_closed_lots(migrated))
        load.load_run(migrated, self._bronze(tmp_path, "20260522T120000Z"),
                      reparse=True, workers=1)
        migrated.commit()
        assert len(_closed_lots(migrated)) == n == 5
        assert migrated.execute(
            "SELECT COUNT(*) FROM cost_basis_methods").fetchone()[0] == 2

    def test_unreadable_lots_are_counted(self, monkeypatch, migrated, tmp_path):
        broken = _MINI_YES_TEXT.replace(
            "$ 80.00 $ 20.00 -- $ 60.00 \n", "$ 80.00 $\n")
        monkeypatch.setattr(load.extraction, "pdfium", _pdf_text(broken))
        # The page layout does not hold the lot either: _pdf_text's
        # pages carry no words.
        stats = load.load_run(migrated, self._bronze(tmp_path), workers=1)
        assert stats["realized_lots_unreadable"] == 1


def test_0007_backfills_1099b_lots_from_transactions(conn, tmp_path):
    early = tmp_path / "m"
    early.mkdir()
    for f in sorted(MIGRATIONS_DIR.glob("000[1-6]_*.sql")):
        (early / f.name).write_text(f.read_text())
    load.silver.apply_migrations(conn, early)
    row = {"date": "2021-06-15", "date_sold": "2021-06-15", "kind": "Sale",
           "security_name": "SYNTH BETA INC", "quantity": 50.0,
           "acquired_date": "Various", "proceeds": 1000.0, "cost_basis": None,
           "cost_basis_raw": 0.0, "basis_not_shown": True, "noncovered": True,
           "wash_sale_disallowed": None, "accrued_market_discount": 0.0,
           "term": "SHORT", "form_8949_code": "B", "tax_year": 2021}
    for i, r in enumerate((row, dict(row, security_name="SYNTH ALPHA CORP",
                                     noncovered=False, cost_basis=10.0))):
        conn.execute(
            "INSERT INTO transactions (activity_id, timestamp,"
            " account_external_id, kind, source, source_sha256,"
            " logical_doc_key, payload)"
            " VALUES (?, 1623715200, '999', 'Sale', 'form_1099b', 'sha1',"
            " '999|1644883200|XXXX-X999', ?)",
            (f"id{i}", load.canonical_json(r)))
    load.silver.apply_migrations(conn, MIGRATIONS_DIR)
    assert _closed_lots(conn) == [
        ("form_1099b", 0, "SYNTH BETA INC", None, 50.0, "Various",
         "2021-06-15", 1000.0, None, None, "SHORT", 0, "B", 2021),
        ("form_1099b", 1, "SYNTH ALPHA CORP", None, 50.0, "Various",
         "2021-06-15", 1000.0, 10.0, None, "SHORT", 1, "B", 2021),
    ]
    # The backfilled payload is the transaction's, which is what a
    # re-parse writes too.
    assert conn.execute(
        "SELECT COUNT(*) FROM closed_lots c JOIN transactions t"
        " ON t.logical_doc_key = c.logical_doc_key AND t.payload = c.payload"
    ).fetchone()[0] == 2


# ---------------------------------------------------------------------------
# Parse markers and statement ownership (migration 0008).
# ---------------------------------------------------------------------------

# A 1099 Composite XML without a 1099-B section.
_MINI_1099_NO_B_XML = (
    '<?xml version="1.0"?>\n<?OFX OFXHEADER="200" VERSION="200" ?>\n'
    "<OFX><TAX1099MSGSRSV1><TAX1099TRNRS><TAX1099RS>"
    "<TAX1099DIV_V100><TAXYEAR>2021</TAXYEAR></TAX1099DIV_V100>"
    "</TAX1099RS></TAX1099TRNRS></TAX1099MSGSRSV1></OFX>"
)


class TestReportsWithoutRows:
    """A 1099, Year-End Summary or Gain/Loss Report whose parse yields no
    rows is parsed once per parser generation, like one that does."""

    _YES = "Year-End-Summary---2021_2022-02-09_999.PDF"
    _GLR = "Year-End-Gain-Loss-Reporting---2021_2022-01-26_999.PDF"

    def _bronze(self, tmp_path, run_ts):
        return _make_doc_bronze(tmp_path, run_ts, "999", [
            {"date": "02/15/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": "XXXX-X999.XML", "content": _MINI_1099_NO_B_XML},
            {"date": "02/09/2022", "type": "Tax Forms",
             "document": "Year-End Summary - 2021",
             "filename": self._YES, "content": f"%PDF-1.4 stub {self._YES}\n"},
            {"date": "01/26/2022", "type": "Tax Forms",
             "document": "Year End Gain Loss Reporting - 2021",
             "filename": self._GLR, "content": f"%PDF-1.4 stub {self._GLR}\n"},
        ])

    def _count_parses(self, monkeypatch):
        calls: list[str] = []

        def text(path):
            calls.append(Path(path).name)
            return ("2021 Year-End Schwab Gain/Loss Report\n" if "Gain-Loss" in str(path)
                    else "TAX YEAR 2021\nYEAR-END SUMMARY\n")

        def parse_1099b(path, fmt=None):
            calls.append(Path(path).name)
            return orig_1099b(path, fmt)

        orig_1099b = load.tf.parse_1099b
        monkeypatch.setattr(load.extraction, "pdfium", _pdf_text(text))
        monkeypatch.setattr(load.tf, "parse_1099b", parse_1099b)
        return calls

    def test_parsed_once_across_runs(self, monkeypatch, migrated, tmp_path):
        calls = self._count_parses(monkeypatch)
        load.load_run(migrated, self._bronze(tmp_path, "20260520T120000Z"), workers=1)
        load.load_run(migrated, self._bronze(tmp_path, "20260521T120000Z"), workers=1)
        migrated.commit()
        assert sorted(calls) == sorted([self._YES, self._GLR, "XXXX-X999.XML"])
        assert migrated.execute(
            "SELECT document_kind FROM parsed_documents ORDER BY 1").fetchall() == [
            ("form_1099b",), ("gain_loss_report",), ("year_end_summary",)]
        assert migrated.execute("SELECT COUNT(*) FROM closed_lots").fetchone()[0] == 0

    def test_parsed_again_on_reparse(self, monkeypatch, migrated, tmp_path):
        calls = self._count_parses(monkeypatch)
        load.load_run(migrated, self._bronze(tmp_path, "20260520T120000Z"), workers=1)
        load.load_run(migrated, self._bronze(tmp_path, "20260521T120000Z"),
                      reparse=True, workers=1)
        assert len(calls) == 6


_STMT_NAME = "Brokerage-Statement_2026-02-28_NNN.PDF"


def _stmt_parsed(market_value=5000.0):
    """A parsed February statement of account NNN: one position, one lot."""
    return {
        "period_start": "2026-02-01", "period_end": "2026-02-28",
        "transactions": [],
        "positions": [_pos("SYN1", 100.0, market_value, 4000.0, 1000.0,
                           [_lot(100.0, 4000.0, "2025-01-02")])],
        "cash_summary": {"opening_balance": 100.0, "closing_balance": 150.0,
                         "currency_iso": "USD", "raw_line": ""},
    }


def _patch_statement_parse(monkeypatch, by_name):
    """Make parse_statement_pdf return by_name[file name]; returns the
    names parsed."""
    calls: list[str] = []

    def parse(path, statement_year=None):
        calls.append(Path(path).name)
        return by_name[Path(path).name]

    monkeypatch.setattr(load.pp, "parse_statement_pdf", parse)
    return calls


def _statement_bronze(tmp_path, run_ts, docs):
    """A bronze run of account NNN holding the (date, file name) statements."""
    return _make_bronze_run(tmp_path, run_ts, [
        {"suffix": "NNN", "label": "L",
         "documents": [{"date": date, "type": "Statements",
                        "document": "Brokerage Statement", "filename": name}
                       for date, name in docs]},
    ])


class TestStatementOwnership:
    """Statement snapshot rows are keyed by account and the period end the
    statement prints. The first statement to write a key owns it."""

    _NAME = _STMT_NAME
    _COPY = "Brokerage-Statement_2026-02-28_NNN.2.PDF"
    _END = load.parse_doc_date("02/28/2026")

    @staticmethod
    def _rows(conn):
        return (conn.execute(
            "SELECT as_of_date, market_value, logical_doc_key"
            " FROM historical_position_snapshots").fetchall(),
            conn.execute(
            "SELECT period_end, closing_balance, logical_doc_key"
            " FROM historical_cash_balances").fetchall(),
            conn.execute("SELECT COUNT(*) FROM open_lots").fetchone()[0])

    def _ldk(self, date, name):
        return load._logical_doc_key("NNN", load.parse_doc_date(date), name)

    def test_a_misdated_statement_is_parsed_once_under_its_period_end(
            self, monkeypatch, migrated, tmp_path):
        # The manifest dates the statement a month early; its rows take
        # the period end it prints, and its marker closes the gate.
        calls = _patch_statement_parse(monkeypatch, {self._COPY: _stmt_parsed()})
        docs = [("01/31/2026", self._COPY)]
        load.load_run(migrated, _statement_bronze(tmp_path, "20260301T000000Z", docs),
                      workers=1)
        load.load_run(migrated, _statement_bronze(tmp_path, "20260302T000000Z", docs),
                      workers=1)
        migrated.commit()
        assert calls == [self._COPY]
        ldk = self._ldk("01/31/2026", self._COPY)
        assert self._rows(migrated) == (
            [(self._END, 5000.0, ldk)], [(self._END, 150.0, ldk)], 1)

    def test_a_copy_under_another_name_writes_nothing(
            self, monkeypatch, migrated, tmp_path, caplog):
        _patch_statement_parse(monkeypatch, {self._NAME: _stmt_parsed(),
                                  self._COPY: _stmt_parsed()})
        run = _statement_bronze(tmp_path, "20260301T000000Z",
                           [("02/28/2026", self._NAME), ("01/31/2026", self._COPY)])
        with caplog.at_level("WARNING", logger=load.log.name):
            stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert (stats["statements_copies"], stats["statements_conflicting"]) == (1, 0)
        ldk = self._ldk("02/28/2026", self._NAME)
        assert self._rows(migrated) == (
            [(self._END, 5000.0, ldk)], [(self._END, 150.0, ldk)], 1)
        assert caplog.text == ""
        # Both statements are marked parsed.
        assert migrated.execute(
            "SELECT COUNT(*) FROM parsed_documents").fetchone()[0] == 2

    def test_other_content_for_the_same_period_end_is_kept_out(
            self, monkeypatch, migrated, tmp_path, caplog):
        _patch_statement_parse(monkeypatch, {self._NAME: _stmt_parsed(),
                                  self._COPY: _stmt_parsed(market_value=6000.0)})
        run = _statement_bronze(tmp_path, "20260301T000000Z",
                           [("02/28/2026", self._NAME), ("01/31/2026", self._COPY)])
        with caplog.at_level("WARNING", logger=load.log.name):
            stats = load.load_run(migrated, run, workers=1)
        migrated.commit()
        assert (stats["statements_copies"], stats["statements_conflicting"]) == (0, 1)
        ldk = self._ldk("02/28/2026", self._NAME)
        assert self._rows(migrated) == (
            [(self._END, 5000.0, ldk)], [(self._END, 150.0, ldk)], 1)
        assert self._ldk("01/31/2026", self._COPY) in caplog.text

    def test_a_reparse_of_the_owner_replaces_its_rows(
            self, monkeypatch, migrated, tmp_path):
        by_name = {self._NAME: _stmt_parsed()}
        _patch_statement_parse(monkeypatch, by_name)
        docs = [("02/28/2026", self._NAME)]
        load.load_run(migrated, _statement_bronze(tmp_path, "20260301T000000Z", docs),
                      workers=1)
        by_name[self._NAME] = _stmt_parsed(market_value=6000.0)
        load.load_run(migrated, _statement_bronze(tmp_path, "20260302T000000Z", docs),
                      reparse=True, workers=1)
        migrated.commit()
        assert self._rows(migrated)[0] == [
            (self._END, 6000.0, self._ldk("02/28/2026", self._NAME))]


def test_a_moved_parser_clears_the_parse_markers(tmp_path):
    args = _generation_args(tmp_path)
    assert load.run_load(args) == 0
    conn = sqlite3.connect(str(args.silver_db))
    load._mark_parsed(conn, "NNN|0|Brokerage-Statement.PDF", "statement", "sha0")
    load.silver.stamp_generation(
        conn, load.WALK_SCOPE, "an older parser")
    conn.commit()
    conn.close()

    assert load.run_load(args) == 0
    conn = sqlite3.connect(str(args.silver_db))
    try:
        assert conn.execute("SELECT COUNT(*) FROM parsed_documents").fetchone()[0] == 0
    finally:
        conn.close()


def test_0008_backfills_the_owner_of_snapshot_rows(conn, tmp_path):
    early = tmp_path / "m"
    early.mkdir()
    for f in sorted(MIGRATIONS_DIR.glob("000[1-7]_*.sql")):
        (early / f.name).write_text(f.read_text())
    load.silver.apply_migrations(conn, early)
    end = load.parse_doc_date("02/28/2026")
    conn.execute(
        "INSERT INTO documents (sha256, snapshot_at, account_external_id,"
        " doc_date, doc_kind, file_format, filename, size_bytes, payload)"
        " VALUES ('sha1', 0, 'NNN', ?, 'statement', 'pdf',"
        " 'Brokerage-Statement_2026-02-28_NNN.PDF', 1, '{}')", (end,))
    for key, sha in (("SYN1", "sha1"), ("SYN2", "sha-not-in-documents")):
        conn.execute(
            "INSERT INTO historical_position_snapshots (as_of_date,"
            " account_external_id, instrument_key, source_sha256, payload)"
            " VALUES (?, 'NNN', ?, ?, '{}')", (end, key, sha))
    conn.execute(
        "INSERT INTO historical_cash_balances (period_end, period_start,"
        " account_external_id, currency_iso, source_sha256, payload)"
        " VALUES (?, ?, 'NNN', 'USD', 'sha1', '{}')", (end, end))
    load.silver.apply_migrations(conn, MIGRATIONS_DIR)
    ldk = f"NNN|{end}|Brokerage-Statement_2026-02-28_NNN.PDF"
    assert conn.execute(
        "SELECT instrument_key, logical_doc_key FROM historical_position_snapshots"
        " ORDER BY 1").fetchall() == [("SYN1", ldk), ("SYN2", None)]
    assert conn.execute(
        "SELECT logical_doc_key FROM historical_cash_balances").fetchall() == [(ldk,)]


class TestCashInterestRate:
    """The rate a statement states for its cash lands beside its closing
    cash balance; a statement that states none leaves it NULL."""

    def _load(self, monkeypatch, migrated, tmp_path, cash):
        parsed = {**_stmt_parsed(), "cash_summary": cash}
        _patch_statement_parse(monkeypatch, {_STMT_NAME: parsed})
        run = _statement_bronze(
            tmp_path, "20260301T000000Z", [("02/28/2026", _STMT_NAME)])
        load.load_run(migrated, run, workers=1)
        migrated.commit()
        return migrated.execute(
            "SELECT closing_balance, interest_rate, interest_rate_line"
            " FROM historical_cash_balances").fetchall()

    def test_a_stated_rate(self, monkeypatch, migrated, tmp_path):
        cash = {"opening_balance": 100.0, "closing_balance": 150.0,
                "currency_iso": "USD", "raw_line": "",
                "interest_rate": 2.41,
                "interest_rate_line": "1.00 2.00 1.00 2.41% <1%"}
        assert self._load(monkeypatch, migrated, tmp_path, cash) == [
            (150.0, 2.41, "1.00 2.00 1.00 2.41% <1%")]

    def test_no_rate_line(self, monkeypatch, migrated, tmp_path):
        cash = {"opening_balance": 100.0, "closing_balance": 150.0,
                "currency_iso": "USD", "raw_line": "",
                "interest_rate": None, "interest_rate_line": None}
        assert self._load(monkeypatch, migrated, tmp_path, cash) == [
            (150.0, None, None)]

    def test_the_migration_forces_a_reparse(self, conn):
        # 0011 clears the documents generation, so the next load is stale
        # and re-reads every kept statement.
        for f in sorted(MIGRATIONS_DIR.glob("[0-9]*.sql")):
            conn.executescript(f.read_text())
            if f.name.startswith("0010"):
                conn.execute("INSERT INTO parser_generations VALUES"
                             " ('documents', 'old', 0)")
        assert conn.execute("SELECT COUNT(*) FROM parser_generations"
                            ).fetchone()[0] == 0


# ---------------------------------------------------------------------------
# One generation per document kind; the parse cache
# ---------------------------------------------------------------------------

_LETTER_NAME = "3rd-Party-Distribution_2024-01-23_NNN.PDF"
_FORM_NAME = "XXXX-XNNN.XML"
_REPORT_NAME = "Year-End-Gain-Loss-Reporting---2021_2022-01-26_NNN.PDF"
_LATER_STMT_NAME = "Brokerage-Statement_2026-03-31_NNN.PDF"

# What the 1099-B and realized-report stubs return.
_SALE = {"date": "2021-06-01", "kind": "Sell", "amount": 100.0,
         "description": "SYN SALE", "symbol": "VTI", "instrument_key": "VTI",
         "quantity": 1.0, "proceeds": 100.0, "cost_basis": 90.0,
         "date_sold": "2021-06-01", "tax_year": 2021, "term": "LONG"}
_REALIZED = {"lots": [{"tax_year": 2021, "security_name": "SYN",
                       "instrument_key": "VTI", "quantity": 1.0,
                       "disposed_date": "2021-06-01", "proceeds": 100.0,
                       "cost_basis": 90.0, "term": "LONG"}],
             "incomplete": 0, "tax_year": 2021,
             "methods": [{"asset_class": "Stocks", "method": "FIFO"}]}


class TestGenerationPerKind:
    """Each document kind records the documents it parses under its
    generation (`document_derivations`). A moved kind re-derives its own
    documents from every run and no others; a routine load parses
    nothing; a rebuilt silver reads its parses from the cache."""

    def _setup(self, monkeypatch, tmp_path):
        """Two runs holding a document of every kind. The second holds
        another copy of the first's statement, which the load reads only
        once, and a later statement with the same period end, which writes
        no row. Returns the load's args and the kinds each parse is of."""
        args = _generation_args(tmp_path)
        stmt = {"date": "02/28/2026", "type": "Statements",
                "document": "Brokerage Statement", "filename": _STMT_NAME}
        _make_doc_bronze(args.bronze_dir, "20260301T000000Z", "NNN", [
            {**stmt, "content": "%PDF-1.4 stub statement\n"},
            {"date": "01/23/2024", "type": "Letters",
             "document": "3rd Party Distribution", "filename": _LETTER_NAME,
             "content": "%PDF-1.4 stub letter\n"},
            {"date": "02/09/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": _FORM_NAME, "content": "<OFX>stub form</OFX>\n"},
            {"date": "01/26/2022", "type": "Tax Forms",
             "document": "Year End Gain Loss Reporting - 2021",
             "filename": _REPORT_NAME, "content": "%PDF-1.4 stub report\n"}])
        _make_doc_bronze(args.bronze_dir, "20260302T000000Z", "NNN", [
            {**stmt, "content": "%PDF-1.4 stub statement, downloaded again\n"},
            {**stmt, "date": "03/31/2026", "filename": _LATER_STMT_NAME,
             "content": "%PDF-1.4 stub later statement\n"}])
        calls: list[str] = []

        def stub(kind, result):
            def parse(*_a, **_k):
                calls.append(kind)
                return json.loads(json.dumps(result))
            return parse

        parsed = {**TestRollbackDoesNotPoisonSeenSet.PARSED, "transactions": [
            {"date": "2026-02-10", "category": "Dividend", "amount": 1.5,
             "symbol": "SYN1", "description": "SYN DIVIDEND"}]}
        monkeypatch.setattr(load.pp, "parse_statement_pdf",
                            stub("statement", parsed))
        monkeypatch.setattr(load.pp, "parse_distribution_pdf", stub(
            "third_party_distribution", TestDistributionLoad._SYNTH_ROWS))
        monkeypatch.setattr(load.tf, "parse_1099b",
                            stub("form_1099b", {"lots": [_SALE]}))
        monkeypatch.setattr(load.tf, "parse_realized_report_pdf",
                            stub("realized_report", _REALIZED))
        return args, calls

    @staticmethod
    def _empty_the_cache(monkeypatch, tmp_path):
        """A cache root no load has filled, so a re-derive parses."""
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "other-cache"))

    def test_every_kind_records_its_documents(self, monkeypatch, tmp_path):
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        assert sorted(calls) == ["form_1099b", "realized_report", "statement",
                                 "statement", "third_party_distribution"]
        records = _records(args.silver_db)
        assert sorted((scope, generation, rows)
                      for _, scope, generation, rows in records) == [
            ("form_1099b", load.GENERATIONS["form_1099b"], 2),
            ("realized_report", load.GENERATIONS["realized_report"], 2),
            # A transaction and a position; the later statement repeats
            # the period end and writes none.
            ("statement", load.GENERATIONS["statement"], 0),
            ("statement", load.GENERATIONS["statement"], 2),
            ("third_party_distribution",
             load.GENERATIONS["third_party_distribution"], 1)]
        conn = sqlite3.connect(str(args.silver_db))
        try:
            # Each record names the copy its document's marker names.
            assert {sha for sha, *_ in records} == {sha for (sha,) in conn.execute(
                "SELECT source_sha256 FROM parsed_documents")}
            # The walk keeps its stamp; the kinds have none.
            assert conn.execute(
                "SELECT scope, generation FROM parser_generations"
            ).fetchall() == [(load.WALK_SCOPE, load.WALK_GENERATION)]
        finally:
            conn.close()

    def test_a_routine_load_parses_nothing(self, monkeypatch, tmp_path):
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        records = _records(args.silver_db)
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == []
        assert _records(args.silver_db) == records

    @pytest.mark.parametrize("kind", list(load.PASSES))
    def test_a_moved_kind_rederives_only_its_documents(
            self, monkeypatch, tmp_path, caplog, kind):
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        before, records = _silver_rows(args.silver_db), _records(args.silver_db)
        _record_earlier_parser(args.silver_db, kind)
        self._empty_the_cache(monkeypatch, tmp_path)
        calls.clear()
        with caplog.at_level("INFO", logger=load.log.name):
            assert load.run_load(args) == 0
        assert f"{kind}: the parser has changed" in caplog.text
        # The kind's documents, once each; no other kind's.
        assert calls == [kind] * (2 if kind == "statement" else 1)
        assert _silver_rows(args.silver_db) == before
        assert _records(args.silver_db) == records
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == []

    def test_a_moved_statement_kind_rederives_its_snapshot_tables(
            self, monkeypatch, tmp_path):
        # The snapshot tables have no delete path of their own: a moved
        # statement kind purges them, and the re-derive refills them.
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        before = _silver_rows(args.silver_db)
        _seed_snapshot_rows(args.silver_db)
        _record_earlier_parser(args.silver_db, "statement")
        self._empty_the_cache(monkeypatch, tmp_path)
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == ["statement", "statement"]
        assert _silver_rows(args.silver_db) == before

    def test_a_failed_re_derivation_leaves_the_kind_moved(
            self, monkeypatch, tmp_path):
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        _record_earlier_parser(args.silver_db, "statement")
        real_load_run = load.load_run

        def second_run_fails(conn, run_dir, *a, **k):
            stats = real_load_run(conn, run_dir, *a, **k)
            if run_dir.name == "20260302T000000Z":
                raise RuntimeError("synthetic failure")
            return stats

        monkeypatch.setattr(load, "load_run", second_run_fails)
        assert load.run_load(args) == 1
        assert _moved(args.silver_db, "statement")
        monkeypatch.setattr(load, "load_run", real_load_run)
        self._empty_the_cache(monkeypatch, tmp_path)
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == ["statement", "statement"]
        assert not _moved(args.silver_db, "statement")

    def test_a_moved_kind_drops_the_record_of_a_document_gone_from_bronze(
            self, monkeypatch, tmp_path):
        # The later statement's run is gone: the re-derive cannot read it,
        # its record goes, and the kind reads as current.
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        _record_earlier_parser(args.silver_db, "statement")
        shutil.rmtree(args.bronze_dir / "20260302T000000Z")
        self._empty_the_cache(monkeypatch, tmp_path)
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == ["statement"]
        assert not _moved(args.silver_db, "statement")
        assert [r for r in _records(args.silver_db)
                if r[1] == "statement"] == [
            (_bronze_sha(args, "20260301T000000Z", _STMT_NAME), "statement",
             load.GENERATIONS["statement"], 2)]
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == []

    def test_a_reparse_records_the_copy_it_read(self, monkeypatch, tmp_path):
        # `--reparse` reads each document's first copy and records it: here
        # the second run's copy, which the first load did not read.
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        shutil.rmtree(args.bronze_dir / "20260301T000000Z")
        args.reparse = True
        self._empty_the_cache(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        assert {_bronze_sha(args, "20260302T000000Z", name)
                for name in (_STMT_NAME, _LATER_STMT_NAME)} <= {
            sha for sha, scope, generation, _ in _records(args.silver_db)
            if scope == "statement"
            and generation == load.GENERATIONS["statement"]}

    def test_a_kind_that_never_parsed_is_read_once_its_parser_moves(
            self, monkeypatch, tmp_path):
        # A failed parse is recorded with no rows and gets no marker, so
        # the kind's next generation reads the document again.
        args, calls = self._setup(monkeypatch, tmp_path)
        kind = "third_party_distribution"

        def letter(result):
            def parse(*_a, **_k):
                calls.append(kind)
                if result is None:
                    raise ValueError("synthetic layout")
                return json.loads(json.dumps(result))
            return parse

        monkeypatch.setattr(load.pp, "parse_distribution_pdf", letter(None))
        assert load.run_load(args) == 0
        assert [r[1:] for r in _records(args.silver_db) if r[1] == kind] == [
            (kind, load.GENERATIONS[kind], 0)]
        monkeypatch.setattr(load.pp, "parse_distribution_pdf",
                            letter(TestDistributionLoad._SYNTH_ROWS))
        monkeypatch.setitem(load.GENERATIONS, kind, "a-later-parser")
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == [kind]
        assert [r[1:] for r in _records(args.silver_db) if r[1] == kind] == [
            (kind, "a-later-parser", 1)]
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == []

    def test_a_rebuilt_silver_reads_the_parse_cache(
            self, monkeypatch, tmp_path):
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        before = _silver_rows(args.silver_db)
        args.silver_db.unlink()
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == []
        assert _silver_rows(args.silver_db) == before

    # ---- migration 0015 ------------------------------------------------

    def test_a_silver_migrated_from_its_stamps_derives_nothing_again(
            self, monkeypatch, tmp_path, caplog):
        """0015 seeds the records from the stamps a load that failed
        nowhere wrote: the next load parses nothing, derives nothing and
        keeps them."""
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        before, records = _silver_rows(args.silver_db), _records(args.silver_db)
        _undo_document_derivations(args.silver_db)

        conn = sqlite3.connect(str(args.silver_db))
        try:
            assert load.silver.apply_migrations(conn, MIGRATIONS_DIR) == 15
            # The kinds' stamps go; the walk keeps its own.
            assert conn.execute(
                "SELECT scope FROM parser_generations").fetchall() == [
                (load.WALK_SCOPE,)]
        finally:
            conn.close()
        # Every copy of a kind in `documents` is seeded, under the kind's
        # stamp; none reads as moved.
        seeded = _records(args.silver_db)
        assert set(records) < set(seeded)
        assert not any(_moved(args.silver_db, kind) for kind in load.PASSES)

        self._empty_the_cache(monkeypatch, tmp_path)
        calls.clear()
        with caplog.at_level("INFO", logger=load.log.name):
            assert load.run_load(args) == 0
        assert calls == []
        for said in ("re-deriving", "has changed", "re-parsing"):
            assert said not in caplog.text
        assert _silver_rows(args.silver_db) == before
        # The seeded copies no marker names stay, under the current
        # generation.
        assert _records(args.silver_db) == seeded

    def test_a_kind_with_no_stamp_is_re_derived_after_the_migration(
            self, monkeypatch, tmp_path):
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        _undo_document_derivations(args.silver_db)
        conn = sqlite3.connect(str(args.silver_db))
        conn.execute("DELETE FROM parser_generations WHERE scope = ?",
                     ("third_party_distribution",))
        conn.commit()
        conn.close()
        self._empty_the_cache(monkeypatch, tmp_path)
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == ["third_party_distribution"]
        assert not _moved(args.silver_db, "third_party_distribution")

    def test_a_kind_purged_before_a_failed_load_is_re_derived_after_it(
            self, monkeypatch, tmp_path):
        # A moved kind purges its markers and commits before the runs; a
        # load that then failed left no marker and a stale stamp. Its
        # documents in `documents` still carry that stamp.
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        _undo_document_derivations(args.silver_db)
        conn = sqlite3.connect(str(args.silver_db))
        load.silver.stamp_generation(conn, "statement", "an older parser")
        conn.execute("DELETE FROM parsed_documents"
                     " WHERE document_kind = 'statement'")
        conn.commit()
        conn.close()
        self._empty_the_cache(monkeypatch, tmp_path)
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == ["statement", "statement"]
        assert not _moved(args.silver_db, "statement")

    def test_migration_0015_that_fails_leaves_the_silver_at_0014(
            self, monkeypatch, tmp_path):
        """0015 is one transaction: a failure at its last statement leaves
        the silver as it was, and the next load applies it again."""
        args, calls = self._setup(monkeypatch, tmp_path)
        assert load.run_load(args) == 0
        _undo_document_derivations(args.silver_db)
        conn = sqlite3.connect(str(args.silver_db))
        before = list(conn.iterdump())
        conn.execute(
            "CREATE TEMP TRIGGER fail_0015 BEFORE INSERT ON schema_meta"
            " WHEN NEW.silver_schema_version = 15"
            " BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END")
        with pytest.raises(sqlite3.IntegrityError):
            load.silver.apply_migrations(conn, MIGRATIONS_DIR)
        conn.close()

        conn = sqlite3.connect(str(args.silver_db))
        try:
            assert list(conn.iterdump()) == before
            assert load.silver.current_schema_version(conn) == 14
        finally:
            conn.close()
        calls.clear()
        assert load.run_load(args) == 0
        assert calls == []
        assert not any(_moved(args.silver_db, kind) for kind in load.PASSES)


def _records(db):
    """The derivation records, but when each was written, sorted."""
    conn = sqlite3.connect(str(db))
    try:
        return sorted(conn.execute(
            "SELECT content_sha256, scope, generation, row_count"
            " FROM document_derivations"))
    finally:
        conn.close()


def _record_earlier_parser(db, scope):
    """Record every document of `scope` under an earlier parser."""
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("UPDATE document_derivations SET generation ="
                     " 'an earlier parser' WHERE scope = ?", (scope,))
        conn.commit()
    finally:
        conn.close()


def _moved(db, scope):
    conn = sqlite3.connect(str(db))
    try:
        return load.derivations.generation_moved(conn, scope,
                                                 load.GENERATIONS[scope])
    finally:
        conn.close()


def _bronze_sha(args, run_ts, filename):
    sha, _ = bronze.sha256_file(
        args.bronze_dir / run_ts / "statements" / "NNN" / filename)
    return sha


def _undo_document_derivations(db):
    """Put a silver back as a load before migration 0015 left it: every
    kind stamped in parser_generations under its generation, as a load
    that failed nowhere stamped it, and no document_derivations."""
    conn = sqlite3.connect(str(db))
    try:
        assert {g for (g,) in conn.execute(
            "SELECT generation FROM document_derivations")} <= set(
            load.GENERATIONS.values())
        conn.executemany(
            "INSERT INTO parser_generations VALUES (?, ?, 0)",
            load.GENERATIONS.items())
        conn.executescript("""
            DROP TABLE document_derivations;
            DELETE FROM schema_meta WHERE silver_schema_version = 15;
        """)
        conn.commit()
    finally:
        conn.close()


def _silver_rows(db):
    """Every table's rows but the stamps, the records and the dump_runs
    row, sorted."""
    conn = sqlite3.connect(str(db))
    try:
        out = {}
        for (t,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"):
            if t in ("schema_meta", "parser_generations",
                     "document_derivations", "dump_runs"):
                continue
            out[t] = sorted(map(repr, conn.execute(f"SELECT * FROM {t}")))
        return out
    finally:
        conn.close()


def test_runs_loaded_one_at_a_time_give_the_silver_of_one_force(tmp_path):
    from collectorkit import incremental
    src = tmp_path / "src"
    runs = [
        _make_doc_bronze(src, "20260301T000000Z", "NNN", [
            {"date": "02/15/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": "XXXX-XNNN.XML", "content": _MINI_1099B_XML}]),
        _make_tx_history_bronze(src, "20260302T000000Z", "NNN",
                                [TestTxHistoryIngest._TX]),
        _make_doc_bronze(src, "20260303T000000Z", "NNN", [
            {"date": "02/15/2022", "type": "Tax Forms",
             "document": "1099 Composite and Year-End Summary - 2021",
             "filename": "XXXX-XNNN.CSV", "content": _MINI_1099B_CSV}]),
    ]
    incremental.check(
        load.main,
        lambda db, bronze_dir: ["--silver-db", str(db), "--bronze-dir",
                                str(bronze_dir), "--migrations-dir",
                                str(MIGRATIONS_DIR), "--workers", "1"],
        runs, tmp_path / "work")


# ---------------------------------------------------------------------------
# Rebuild advice
# ---------------------------------------------------------------------------

class TestRebuildAdvice:
    LINE = " collect schwab-web load --force`"

    def _load(self, args, caplog):
        caplog.clear()
        with caplog.at_level("WARNING", logger="collectorkit.rebuild"):
            assert load.run_load(args) == 0
        return [r.getMessage() for r in caplog.records
                if r.name == "collectorkit.rebuild"]

    def test_an_empty_silver_records_its_level_and_is_not_advised(
            self, tmp_path, caplog):
        args = _generation_args(tmp_path)
        _make_tx_history_bronze(args.bronze_dir, "20260520T120000Z", "000",
                                [TestTxHistoryIngest._TX])
        assert self._load(args, caplog) == []
        assert self._load(args, caplog) == []

    def test_an_older_silver_is_advised_at_every_load_until_a_rebuild(
            self, tmp_path, caplog):
        args = _generation_args(tmp_path)
        _make_tx_history_bronze(args.bronze_dir, "20260520T120000Z", "000",
                                [TestTxHistoryIngest._TX])
        assert load.run_load(args) == 0
        conn = sqlite3.connect(str(args.silver_db))
        conn.execute("DELETE FROM rebuild_level")     # built before it
        conn.commit()
        conn.close()
        for _ in range(2):
            lines = self._load(args, caplog)
            assert len(lines) == 1 and self.LINE in lines[0]
            assert "More dialog" in lines[0]
        assert load.main([
            "--silver-db", str(args.silver_db),
            "--bronze-dir", str(args.bronze_dir),
            "--migrations-dir", str(MIGRATIONS_DIR), "--workers", "1",
            "--force"]) == 0
        assert self._load(args, caplog) == []


# ---------------------------------------------------------------------------
# A transaction's figures and words as columns (migration 0014)
# ---------------------------------------------------------------------------

_DIALECTS = [
    # statement rows
    {"date": "2026-02-03", "category": "Sale", "action": None,
     "symbol": "ABC", "description": "ACME CORP", "quantity": 10.0,
     "price": 12.5, "amount": 125.0, "raw_lines": []},
    {"date": "2026-02-03", "category": "Unknown", "action": " Journal ",
     "description": "  ", "quantity": None, "price": None,
     "amount": -0.30000000000000004},
    {"amount": 1e-07, "quantity": 5, "price": 1.2345678901234567e+20},
    # tx-history rows
    {"Date": "05/12/2024", "Action": "Buy", "Symbol": "ABC",
     "Description": "ACME CORP", "Quantity": "1,000", "Price": "$10.00",
     "Fees & Comm": "$0.01", "Amount": "-$100.01",
     "_more": {"amount": "x"}},
    {"Action": "Unknown", "Amount": "($1,234.56)", "Quantity": "",
     "Price": " $ 2.5 "},
    {"Amount": "(-$5.00)", "Quantity": ".5", "Price": "5."},
    {"Amount": "$", "Quantity": "1.2.3", "Price": "1e3", "Description": 7},
    {"Amount": " $3.00　", "Action": "\tSell\n"},
    {"Action": " ", "action": "unknown", "category": "Fee"},
    {"action": 5, "category": "UNKNOWN"},
    # distribution letters
    {"amount": None, "market_value": 1250.0, "quantity": 12.5,
     "description": "Securities transfer out to SYNTH TRUST"},
    {"cash_amount": 3141.59, "description": "Cash transfer out"},
    # payloads the figures cannot be read from
    {"amount": "1.00", "Quantity": "2"},
    {"Amount": 5, "quantity": 1.0},
    {"amount": True},
    {},
]


def test_the_backfill_writes_what_the_loader_writes(tmp_path):
    early = tmp_path / "m"
    early.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if int(path.name[:4]) < 14:
            (early / path.name).write_text(path.read_text())
    conn = sqlite3.connect(":memory:")
    load.silver.apply_migrations(conn, early)
    conn.executemany(
        "INSERT INTO transactions (activity_id, timestamp,"
        " account_external_id, kind, source, source_sha256, payload)"
        " VALUES (?, 0, 'NNN', 'Unknown', 'statement_pdf', 'sha', ?)",
        [(str(i), load.canonical_json(p)) for i, p in enumerate(_DIALECTS)])
    load.silver.apply_migrations(conn, MIGRATIONS_DIR)
    got = {aid: tuple(rest) for aid, *rest in conn.execute(
        "SELECT activity_id, amount, quantity, price, description, action"
        " FROM transactions")}
    for i, payload in enumerate(_DIALECTS):
        assert got[str(i)] == load._transaction_columns(payload), payload


def test_the_columns_of_the_three_dialects():
    cols = [load._transaction_columns(p) for p in _DIALECTS]
    assert cols[0] == ("125.0", "10.0", "12.5", "ACME CORP", "Sale")
    assert cols[1] == ("-0.30000000000000004", None, None, None, "Journal")
    assert cols[3] == ("-100.01", "1000", "10.00", "ACME CORP", "Buy")
    assert cols[4] == ("-1234.56", None, "2.5", None, None)
    assert cols[5][:3] == ("5.00", ".5", "5.")
    assert cols[6] == (None, None, None, None, None)
    assert cols[8][4] == "Fee" and cols[9][4] is None
    assert cols[10][:3] == ("1250.0", "12.5", None)
    assert cols[11][0] == "3141.59"
    assert cols[12][:3] == cols[13][:3] == cols[14][:3] == (None, None, None)


# ============================================================
# Runs a load does not read, and exports it cannot read
# ============================================================

def _tx(date="05/12/2024", amount="-$100.01"):
    return {"Date": date, "Action": "Buy", "Symbol": "ABC",
            "Description": "ACME CORP", "Amount": amount}


def _dump_runs(db) -> int:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute("SELECT COUNT(*) FROM dump_runs").fetchone()[0]
    finally:
        conn.close()


def test_an_unreadable_tx_history_export_ends_the_load_with_1(tmp_path,
                                                              caplog):
    """The run commits without the export's rows, and the load exits 1
    with an error that names the file and `load --reparse`."""
    import logging as _logging
    args = _generation_args(tmp_path)
    run = _make_tx_history_bronze(args.bronze_dir, "20260520T120000Z",
                                  "000", [_tx()])
    export = next((run / "transactions" / "000").glob("*.json"))
    export.write_text('{"BrokerageTransactions": [', encoding="utf-8")
    with caplog.at_level(_logging.INFO, logger="schwab-web.load"):
        assert load.run_load(args) == 1
    errors = [r.getMessage() for r in caplog.records
              if r.levelno >= _logging.ERROR]
    assert any(export.name in m and "load --reparse" in m for m in errors)
    assert any("unread exports 1" in r.getMessage()
               for r in caplog.records)
    assert _dump_runs(args.silver_db) == 1
    # The run counts as loaded; once the export reads, --reparse
    # loads its rows.
    assert load.run_load(args) == 0
    export.write_text(json.dumps({"BrokerageTransactions": [_tx()]}),
                      encoding="utf-8")
    args.reparse = True
    assert load.run_load(args) == 0
    conn = sqlite3.connect(str(args.silver_db))
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
    finally:
        conn.close()


def test_a_tx_history_export_missing_on_disk_ends_the_load_with_1(
        tmp_path):
    args = _generation_args(tmp_path)
    run = _make_tx_history_bronze(args.bronze_dir, "20260520T120000Z",
                                  "000", [_tx()])
    next((run / "transactions" / "000").glob("*.json")).unlink()
    assert load.run_load(args) == 1


def test_same_day_twins_with_a_zero_and_a_blank_amount_both_load(
        migrated, tmp_path):
    # "$0.00" and a blank Amount hash alike, so they count as twins and
    # get ordinals 0 and 1 rather than one id.
    txs = [_tx(amount="$0.00"), _tx(amount="")]
    txs[1]["Symbol"] = None
    txs[0]["Symbol"] = None
    run = _make_tx_history_bronze(tmp_path, "20260520T120000Z", "000", txs)
    stats = load.load_run(migrated, run)
    assert stats["transactions_inserted"] == 2


def test_a_run_that_did_not_finish_is_not_logged_as_loaded(tmp_path,
                                                           caplog):
    import logging as _logging
    args = _generation_args(tmp_path)
    run = _make_tx_history_bronze(args.bronze_dir, "20260520T120000Z",
                                  "000", [_tx()])
    _set_manifest_status(run, "in-progress")
    (args.bronze_dir / "20260521T120000Z").mkdir()    # no run.json yet
    with caplog.at_level(_logging.INFO, logger="schwab-web.load"):
        assert load.run_load(args) == 0
    lines = [r.getMessage() for r in caplog.records]
    assert any(m.startswith("skipping 20260520T120000Z — run.json")
               for m in lines)
    assert any(m.startswith("skipping 20260521T120000Z — no run.json")
               for m in lines)
    assert not any(m.startswith("loaded ") for m in lines)
    assert _dump_runs(args.silver_db) == 0


def test_a_run_dir_named_for_no_real_instant_is_skipped(tmp_path, caplog):
    import logging as _logging
    args = _generation_args(tmp_path)
    _make_tx_history_bronze(args.bronze_dir, "20260230T000000Z", "000",
                            [_tx()])
    _make_tx_history_bronze(args.bronze_dir, "20260301T000000Z", "000",
                            [_tx()])
    with caplog.at_level(_logging.WARNING, logger="schwab-web.load"):
        assert load.run_load(args) == 0
    assert "20260230T000000Z — not a valid run timestamp" in caplog.text
    assert _dump_runs(args.silver_db) == 1


def test_a_silver_newer_than_the_code_stops_the_load(tmp_path, caplog):
    """A silver at a schema version above the last migration is left as
    it is: nothing is loaded into it and the load exits 1."""
    args = _generation_args(tmp_path)
    assert load.run_load(args) == 0
    conn = sqlite3.connect(str(args.silver_db))
    newer = load.silver.current_schema_version(conn) + 1
    conn.execute("INSERT INTO schema_meta (silver_schema_version, "
                 "applied_at) VALUES (?, 0)", (newer,))
    conn.commit()
    conn.close()
    before = args.silver_db.read_bytes()
    _make_tx_history_bronze(args.bronze_dir, "20260520T120000Z", "000",
                            [_tx()])
    assert load.run_load(args) == 1
    assert "newer than" in caplog.text
    assert args.silver_db.read_bytes() == before
