#!/usr/bin/env python3
"""firstcitizens silver loader: bronze REST captures → source-shaped SQLite.

Parses each bronze run dir (see download.py for the layout) into the silver
schema (migrations/): the account roster, the accounts each run listed, the
transaction ledger, and the statement inventory. Idempotent — an
already-loaded dump is skipped, and transactions INSERT OR IGNORE on their
id — and a movement that comes back under a new id is recognized by the
bank's host transaction number — so re-running converges.

Unlike chase, there is **no export join and no statement-PDF backfill**. The
`accountHistory` JSON (`history/<acct>.json`) is the authoritative ledger:
every row carries a stable `transactionId` AND a `runningBalance`, so the
ledger — signed amount, per-row balance, id — comes from one payload
(DESIGN.md §4.3). The CSV/QFX exports are captured for provenance only; a flat
export can omit a pending or edge item the JSON carries, so it is never the
source of record. Statements are ingested as documents (PDFs belong in
bronze) but are not a transaction source: the JSON history is the ledger,
and no older tail is rebuilt from statement PDFs. Each statement's interest
rate is read (statement_parser.py) into `statement_rates`.

Bronze run-dir layout consumed:

    <run>/
      run.json                      status manifest
      accounts.json                 [{id, account_external_id, product_type_name,
                                      nickname, balances:[{description,value}], …}, …]
      history/<acct>.json           {accountId, transactionCount,
                                      oldestTransactionDate, transactions:[…]}
      statements/<acct>/<period>.pdf
      transactions/<acct>.{csv,qfx} (provenance only — not read here)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from collectorkit import (bronze, derivations, documents, loader, pdftotext,
                          silver, srcfp)
from collectorkit.money import parse_money
from collectorkit.parse import date_in_name, epoch_day

import statement_parser


log = logging.getLogger("firstcitizens.load")

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

# `document_derivations` (migration 0004) records which generation of the
# statement parser read each statement document. A moved one reads every
# statement again. The extraction side is the `pdftotext` binary, pinned by
# the version it reports.
STATEMENT_GENERATION_SCOPE = "statements"
STATEMENT_GENERATION = srcfp.parser_fingerprint(
    [statement_parser], extra_tools=(("pdftotext", "-v"),))

# transactions.source tag. The JSON `accountHistory` ledger is the single
# source of record (no export join), so there is exactly one value.
SOURCE_HISTORY = "history"


# ============================================================
# Date / money parsing
# ============================================================

def parse_posted_date(raw) -> int | None:
    """A history row's `postedDate` → epoch-midnight seconds. First Citizens
    posts at day granularity; the Q2 API renders the date as `M/D/YYYY` (or
    zero-padded `MM/DD/YYYY`). ISO `YYYY-MM-DD` and an epoch-milliseconds /
    epoch-seconds integer are also accepted so a wire-format variant degrades
    gracefully rather than dropping the row. None on anything unparseable."""
    if raw is None:
        return None
    # Epoch integer (seconds or milliseconds), possibly as a numeric string.
    if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.strip().isdigit()):
        n = int(raw)
        if n > 10_000_000_000:          # too large for seconds → milliseconds
            n //= 1000
        try:
            return epoch_day(datetime.fromtimestamp(n, tz=timezone.utc))
        except (ValueError, OSError, OverflowError):
            return None
    s = str(raw).strip()
    if not s:
        return None
    # An ISO datetime may carry a time / offset; only the date is retained.
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return epoch_day(datetime(int(m[1]), int(m[2]), int(m[3])))
        except ValueError:
            return None
    for fmt in ("%m/%d/%Y", "%m/%d/%y"):
        try:
            return epoch_day(datetime.strptime(s.split(" ")[0], fmt))
        except ValueError:
            continue
    return None


# ============================================================
# History JSON → ledger rows
# ============================================================

def _first(d: dict, *keys):
    """First present, non-None value among `keys` — tolerance for minor wire
    naming drift (the capture the field names were pinned from is not kept)."""
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def _signed_amount(row: dict) -> float | None:
    """Signed transaction amount, canonical (positive = balance increase /
    credit, negative = debit). The magnitude comes from `amount`; the sign
    from the explicit `isDebit` flag when present (robust whether the raw
    `amount` is signed or unsigned), else from the raw sign as given."""
    amt = parse_money(_first(row, "amount", "transactionAmount"))
    if amt is None:
        return None
    is_debit = _first(row, "isDebit", "debit")
    if isinstance(is_debit, str):
        is_debit = is_debit.strip().lower() in ("true", "1", "y", "yes", "d")
    if is_debit is None:
        return amt                       # trust the raw sign
    return -abs(amt) if is_debit else abs(amt)


def _hash_fitid(account_external_id: str, posted_at: int, amount: float,
                description: str | None, check_number: str | None) -> str:
    """Stable synthetic id for a row with no `transactionId` (not expected,
    but tolerated so a malformed row is not silently dropped). Deterministic,
    so re-loads converge on it."""
    basis = "|".join([account_external_id, str(posted_at), f"{amount:.2f}",
                      (description or "").strip(), (check_number or "").strip()])
    return "syn_" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


# `transactionType` of an item the bank has memo-posted but not yet posted to
# history. It comes back under a new `transactionId` as a `History` row once
# it posts, so kept, it would stay in silver beside its posted copy for good.
MEMO_POSTED = "memo"


def history_rows(account_external_id: str, transactions: list) -> list[dict]:
    """Project the `accountHistory` `transactions` list into silver ledger
    rows. A row missing a parseable posted date or amount is skipped (mirrors
    chase's malformed-row handling) and counted in one warning, and so is a
    memo-posted item, which the posted history books again once it clears;
    everything else is preserved in `payload`."""
    out = []
    unread = 0
    for row in transactions:
        if not isinstance(row, dict):
            continue
        if str(row.get("transactionType") or "").strip().lower() == MEMO_POSTED:
            continue
        posted_at = parse_posted_date(_first(row, "postedDate", "date",
                                             "effectiveDate"))
        amount = _signed_amount(row)
        if posted_at is None or amount is None:
            unread += 1
            continue
        description = _first(row, "description", "memo", "name")
        check_raw = _first(row, "checkNumber", "checkNum")
        check_number = str(check_raw).strip() or None if check_raw is not None else None
        balance = parse_money(_first(row, "runningBalance", "balance"))
        fitid = _first(row, "transactionId", "id")
        fitid = str(fitid).strip() if fitid is not None else ""
        if not fitid:
            fitid = _hash_fitid(account_external_id, posted_at, amount,
                                description, check_number)
        out.append({
            "fitid": fitid,
            "posted_at": posted_at,
            "amount": amount,
            # A coarse label kept consistent with the (canonical) sign; the
            # richer type the source may carry survives in `payload`.
            "kind": "DEBIT" if amount < 0 else "CREDIT",
            "description": str(description).strip() if description else None,
            "check_number": check_number,
            "balance": balance,
            "source": SOURCE_HISTORY,
            "payload": row,
        })
    if unread:
        log.warning("history %s: %d row(s) without a readable posted date "
                    "or amount; skipped",
                    bronze.log_id(account_external_id), unread)
    return out


# ============================================================
# DB inserts
# ============================================================

def _pick_balance(balances: list) -> float | None:
    """The account's headline balance from the roster's labeled balances,
    preferring the Current, then Available, then the first parseable value."""
    if not isinstance(balances, list):
        return None
    def val(entry):
        return parse_money(entry.get("value")) if isinstance(entry, dict) else None
    for want in ("current", "available"):
        for entry in balances:
            if isinstance(entry, dict) and want in str(entry.get("description", "")).lower():
                v = val(entry)
                if v is not None:
                    return v
    for entry in balances:
        v = val(entry)
        if v is not None:
            return v
    return None


def _mask(acct: dict) -> str | None:
    """A human-facing last-4 mask ("…1234") from the roster's masked account
    number, if one was captured. Never the full number."""
    raw = str(acct.get("account_external_id") or "")
    digits = re.sub(r"\D", "", raw)
    if len(digits) >= 4:
        return "…" + digits[-4:]
    return None


def _account_id(acct: dict) -> str:
    """The roster account's silver key: the opaque Q2 account id (`id`), the
    same key the history and statement endpoints use. Empty when absent."""
    return str(acct.get("id") or "").strip()


def _insert_account(conn, snapshot_at: int, acct: dict) -> None:
    """Upsert one roster account, content-deduped: a new snapshot row lands
    only when the canonical payload changed since the last one."""
    ext = _account_id(acct)
    if not ext:
        return
    payload = silver.canonical_json(acct)
    prev = conn.execute(
        "SELECT payload FROM accounts WHERE account_external_id=? "
        "ORDER BY snapshot_at DESC LIMIT 1", (ext,)).fetchone()
    if prev is not None and prev[0] == payload:
        return  # content-dedup: unchanged since the last snapshot
    conn.execute(
        "INSERT OR REPLACE INTO accounts (snapshot_at, account_external_id, "
        "account_type, nickname, mask, currency, balance, payload) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (snapshot_at, ext, acct.get("product_type_name") or None,
         acct.get("nickname") or None, _mask(acct),
         acct.get("currency") or "USD", _pick_balance(acct.get("balances")),
         payload))


def _listed_ids(accounts: list[dict]) -> set[str]:
    """The silver keys of the roster accounts a run listed."""
    return {_account_id(a) for a in accounts}


def _held_under_another_id(conn, account_external_id: str, tx: dict) -> bool:
    """Whether silver already holds this movement under a different
    `transactionId`.

    The id is not as stable as it looks: a movement the account has not
    yet closed a statement cycle on can come back under a fresh
    `transactionId` on every run, which INSERT OR IGNORE on the id then
    stores once per run. The core banking system's own `hostTranNumber`
    stays put, so a row carrying one is the same movement as a stored row
    with the same number, posting date and amount, and the id first seen
    keeps it. A row without the number is keyed on its id alone."""
    host = str(tx["payload"].get("hostTranNumber") or "").strip()
    if not host:
        return False
    return conn.execute(
        "SELECT 1 FROM transactions WHERE account_external_id = ?"
        " AND posted_at = ? AND amount = ? AND fitid <> ?"
        " AND json_extract(payload, '$.hostTranNumber') = ? LIMIT 1",
        (account_external_id, tx["posted_at"], tx["amount"], tx["fitid"],
         host)).fetchone() is not None


def _insert_transaction(conn, account_external_id: str, tx: dict) -> None:
    if _held_under_another_id(conn, account_external_id, tx):
        return
    conn.execute(
        "INSERT OR IGNORE INTO transactions (fitid, posted_at, "
        "account_external_id, amount, kind, description, check_number, "
        "balance, source, payload) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (tx["fitid"], tx["posted_at"], account_external_id, tx["amount"],
         tx["kind"], tx["description"], tx["check_number"], tx["balance"],
         tx["source"], silver.canonical_json(tx["payload"])))


def _insert_document(conn, snapshot_at: int, account_external_id: str,
                     pdf: Path) -> None:
    documents.record_pdf_document(
        conn, snapshot_at, account_external_id, pdf,
        doc_date=_statement_date_from_name(pdf.name))


# The statement filename is the safe-stemmed cycle date, `MM-DD-YYYY.pdf`
# (download.py stems the `MM/DD/YYYY` period). ISO `YYYY-MM-DD` is also matched
# so a rename can't silently lose the date.
_DATE_MDY_RE = re.compile(r"(?P<m>\d{2})-(?P<d>\d{2})-(?P<y>20\d{2})")
_DATE_YMD_RE = re.compile(r"(?P<y>20\d{2})-(?P<m>\d{2})-(?P<d>\d{2})")


def _statement_date_from_name(name: str) -> int | None:
    """Best-effort statement date from a filename like `07-31-2026.pdf`. None
    when no date is embedded."""
    return (date_in_name(name, _DATE_MDY_RE)
            or date_in_name(name, _DATE_YMD_RE))


# ============================================================
# Statement rates
# ============================================================

def _statement_path(bronze_dir: Path, run_dir: str, account_external_id: str,
                    filename: str) -> Path:
    """Where a document's file sits: in the run that first held it, under
    the bronze root this load reads (download.py's layout)."""
    return (bronze_dir / Path(run_dir).name / "statements"
            / bronze.safe_stem(account_external_id) / filename)


def _rate_row(account_external_id: str, sha: str, parsed: dict) -> tuple:
    return (account_external_id, epoch_day(parsed["period_end"]),
            epoch_day(parsed["period_start"]), parsed["interest_rate"],
            parsed["apy_earned"], parsed["apy"], sha,
            silver.canonical_json({"lines": parsed["lines"]}))


def _check_rate(account_external_id: str, parsed: dict) -> None:
    """Warn where a yield the statement prints is not one its rate can give
    (statement_parser.rate_disagrees): the rate moved during the cycle, or
    a line was misread. The rate on the statement day is kept either way."""
    for key in ("apy_earned", "apy"):
        apy = parsed[key]
        if apy is not None and statement_parser.rate_disagrees(
                parsed["interest_rate"], apy):
            log.warning(
                "statement %s ending %s: interest rate %.2f%% but %s %.2f%%; "
                "keeping the rate", bronze.log_id(account_external_id),
                parsed["period_end"].isoformat(), parsed["interest_rate"],
                key.replace("_", " "), apy)


def _store_rate(conn, account_external_id: str, sha: str, parsed: dict) -> bool:
    """Write a statement's rate row, and say whether it did. The first
    document of an account and cycle writes it; another with the same
    figures is a copy, and one with other figures is kept out with a
    warning."""
    row = _rate_row(account_external_id, sha, parsed)
    held = conn.execute(
        "SELECT interest_rate, apy_earned, apy, source_sha256 FROM statement_rates"
        " WHERE account_external_id = ? AND period_end = ?", row[:2]).fetchone()
    if held is None:
        _check_rate(account_external_id, parsed)
        conn.execute("INSERT INTO statement_rates VALUES (?,?,?,?,?,?,?,?)", row)
        return True
    if tuple(held[:3]) != row[3:6]:
        log.warning("statement %s ending %s: another copy states other rates; "
                    "keeping those of %s", bronze.log_id(account_external_id),
                    parsed["period_end"].isoformat(), held[3][:12])
    return False


# The statement documents, in the order the rate pass reads them.
_STATEMENTS_SQL = (
    "SELECT d.sha256, d.account_external_id, d.filename, r.run_dir"
    "  FROM documents d JOIN dump_runs r ON r.snapshot_at = d.snapshot_at"
    " WHERE d.doc_kind = 'statement'"
    " ORDER BY d.doc_date, d.snapshot_at, d.sha256")


def load_statement_rates(conn, bronze_dir: Path) -> int:
    """Read the rate of every statement document the current parser
    generation has not read, and record it read. Returns the documents
    read.

    The PDFs are read first. Then the rows of every one that was read go,
    and the new rows are written, so a moved generation reads its
    statements into an empty table, in the pass's order. A document whose
    file is gone, or whose pdftotext timed out, stays pending: a later
    load reads it, and the rate an earlier parser read from it stays until
    then. One pdftotext cannot read is recorded: its bytes will not read
    better under the same parser. A missing pdftotext stops the pass. A
    document whose statement period does not read warns: a layout the
    parser does not know would otherwise give no rate in silence."""
    results: list[tuple[str, str, dict | None]] = []
    for sha, acct, filename, run_dir in derivations.pending_derivations(
            conn, STATEMENT_GENERATION_SCOPE, STATEMENT_GENERATION,
            _STATEMENTS_SQL):
        path = _statement_path(bronze_dir, run_dir, acct, filename)
        if not path.is_file():
            log.warning("statement %s: %s is not in bronze; not read, and "
                        "the rate of an earlier read stays",
                        bronze.log_id(acct), filename)
            continue
        try:
            parsed = statement_parser.parse_statement_pdf(path)
        except pdftotext.ToolMissing:
            raise
        except pdftotext.ExtractionError as exc:
            log.warning("statement %s: %s: %s", bronze.log_id(acct), filename, exc)
            if isinstance(exc.__cause__, subprocess.TimeoutExpired):
                continue
            parsed = None
        else:
            if parsed is None:
                log.warning("statement %s: %s: no statement period read; "
                            "no rate", bronze.log_id(acct), filename)
        results.append((sha, acct, parsed))
    conn.executemany("DELETE FROM statement_rates WHERE source_sha256 = ?",
                     [(sha,) for sha, _, _ in results])
    for sha, acct, parsed in results:
        stored = (parsed is not None and parsed["interest_rate"] is not None
                  and _store_rate(conn, acct, sha, parsed))
        derivations.record_derivation(conn, sha, STATEMENT_GENERATION_SCOPE,
                                      STATEMENT_GENERATION, int(stored))
    return len(results)


def refresh_statement_rates(conn, bronze_dir: Path) -> None:
    """The statement pass of a load, in one transaction."""
    with silver.transaction(conn):
        read = load_statement_rates(conn, bronze_dir)
    if read:
        log.info("read the rates of %d statement(s)", read)


# ============================================================
# Per-run loader
# ============================================================

def _read_accounts(run_dir: Path, *, quiet: bool = False) -> list[dict]:
    path = run_dir / "accounts.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        if not quiet:
            log.warning("%s: accounts.json is not valid JSON; skipping", run_dir.name)
        return []
    if not isinstance(data, list):
        return []
    return [a for a in data if isinstance(a, dict)]


def _read_history(path: Path) -> tuple[str | None, list]:
    """(accountId, transactions) from a `history/<acct>.json` payload. The
    `accountId` is the raw (un-stemmed) Q2 id, so it matches the roster key."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        log.warning("%s: not valid JSON; skipping", path.name)
        return None, []
    if not isinstance(data, dict):
        return None, []
    acct_id = data.get("accountId")
    txs = data.get("transactions")
    return (str(acct_id) if acct_id is not None else None,
            txs if isinstance(txs, list) else [])


def load_run(conn: sqlite3.Connection, run: loader.Run) -> int:
    """Load one pending bronze run dir (`bronze.pending_run_dirs`). Returns
    the accounts its roster listed. The frame makes the run one
    transaction, so a failure part-way leaves silver as it was, with no
    dump_runs row, and the next load retries the whole dump."""
    run_dir, snapshot_at = run.dir, run.snapshot_at
    accounts = _read_accounts(run_dir)
    # Map a statement dir's safe-stemmed name back to the raw account id, so a
    # document links to the same account_external_id the roster + history use.
    stem_to_id = {bronze.safe_stem(a.get("id", "")): str(a.get("id", ""))
                  for a in accounts if a.get("id")}

    for acct in accounts:
        _insert_account(conn, snapshot_at, acct)
    bronze.record_run_listing(conn, snapshot_at, _listed_ids(accounts))

    hist_dir = run_dir / "history"
    if hist_dir.is_dir():
        for hist in sorted(hist_dir.glob("*.json")):
            acct_id, txs = _read_history(hist)
            if not acct_id:
                acct_id = stem_to_id.get(hist.stem, hist.stem)
            for tx in history_rows(acct_id, txs):
                _insert_transaction(conn, acct_id, tx)

    stmt_dir = run_dir / "statements"
    if stmt_dir.is_dir():
        for acct_dir in sorted(p for p in stmt_dir.iterdir() if p.is_dir()):
            acct_id = stem_to_id.get(acct_dir.name, acct_dir.name)
            for pdf in sorted(acct_dir.glob("*.pdf")):
                _insert_document(conn, snapshot_at, acct_id, pdf)
    return len(accounts)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    p.add_argument("--bronze-dir", type=Path, required=True,
                   help="Bronze tree root (holds the <UTC-ts>/ run dirs).")
    p.add_argument("--silver-db", type=Path, default=None,
                   help="Silver SQLite path. Default: <bronze-dir>/firstcitizens.db.")
    return p


def _paths(args: argparse.Namespace) -> tuple[Path, Path]:
    return args.silver_db or (args.bronze_dir / "firstcitizens.db"), args.bronze_dir


def _backfill_listings(conn: sqlite3.Connection, load: loader.Load) -> None:
    """Record the roster listing of each loaded run that has none."""
    with silver.transaction(conn):
        bronze.backfill_run_listings(
            conn, load.bronze_dir,
            lambda d: _listed_ids(_read_accounts(d, quiet=True)))


def _statement_pass(conn: sqlite3.Connection, load: loader.Load) -> None:
    refresh_statement_rates(conn, load.bronze_dir)


SPEC = loader.LoaderSpec(
    name="firstcitizens", schema=MIGRATIONS_DIR, load_run=load_run,
    parser=_parser, counts=("accounts",), defaults=_paths,
    before_runs=_backfill_listings, after_runs=_statement_pass,
    run_columns=loader.given_run_columns)


def main(argv: list[str] | None = None) -> int:
    return loader.main(SPEC, argv)


if __name__ == "__main__":
    sys.exit(main())
