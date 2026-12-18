#!/usr/bin/env python3
"""First Citizens bronze download — unattended logon + REST fetch.

`login.py` establishes the device-trust once (interactive 2FA). This verb
runs unattended: it launches the same persistent Camoufox profile, submits
the login form (the trusted device makes `logonUser` return 200 with no
2FA — DESIGN.md §3), and then fetches the deposit-account data over the
Q2 `mobilews` REST API via `context.request` (the data calls carry no Akamai
sensor, only the session cookie + `q2token`, so no DOM scraping is needed).

If the device-trust has expired, `logonUser` returns a 2FA challenge and
authenticate() raises `NeedsLogin` — `download` has no terminal to answer
it, so it fails loudly with a pointer to `login`.

Captured, into a UTC-stamped bronze run dir (chase's layout):

    <run>/
      run.json                      status manifest (in-progress → complete)
      accounts.json                 deposit roster (hydraProductTypeCode == D)
      history/<id>.json             accountHistory JSON — the richest ledger
                                    (stable transactionId + runningBalance)
      transactions/<id>.<fmt>       activity exports (csv, qfx, … per --format)
      statements/<id>/<period>.pdf  statement PDFs (skipped with --no-documents)
      raw/*.json                    raw roster / listing bodies (provenance)

Read-only (AGENTS.md): only the deposit accounts (checking / savings) are
touched — the roster is filtered to `hydraProductTypeCode == "D"` — and the
only POSTs are the read-only export and statement-PDF triggers. Never a
money-movement, card, or settings surface.
"""
from __future__ import annotations

import argparse
import contextlib
import logging
import sys
from datetime import date, datetime
from pathlib import Path

from collectorkit import bronze, cli, debugcap

import login
import q2client

log = logging.getLogger("firstcitizens.download")

# Safety cap on history pagination (100 rows/page → 50k transactions). A real
# deposit account is far under this; the cap only bounds a runaway loop.
MAX_HISTORY_PAGES = 500


def _fetch_history(context, account_id: str,
                   posted_date: str | None = None) -> dict | None:
    """Paginate `accountHistory` (newest-first) and merge the pages into one
    dict — `{accountId, transactionCount, oldestTransactionDate,
    truncated, transactions: [...]}`. `posted_date` narrows the fetch
    server-side to the `--lookback` window (DESIGN.md §3); without it the
    account's complete history comes back. The JSON is the authoritative
    ledger (stable transactionId + runningBalance per row). `truncated` says
    the walk was cut off, by a failed page or the page cap, rather than
    ending at the source's last row. Returns None if page 1 fails."""
    all_tx: list = []
    count = oldest = None
    truncated = False
    for pg in range(1, MAX_HISTORY_PAGES + 1):
        url = q2client.account_history_page_url(account_id, pg,
                                                posted_date=posted_date)
        st, body = login.q2_get_json(context, url)
        if st != 200 or body is None:
            if pg == 1:
                return None
            log.warning("history %s page %d: HTTP %s (stopping)",
                        bronze.log_id(account_id), pg, st)
            truncated = True
            break
        if count is None:
            d = q2client.history_data(body)
            count = d.get("transactionCount")
            oldest = d.get("oldestTransactionDate")
        txs = q2client.history_transactions(body)
        all_tx.extend(txs)
        if len(txs) < q2client.HISTORY_PAGE_SIZE:
            break
        if isinstance(count, int) and len(all_tx) >= count:
            break
    else:
        log.warning("history %s: the %d-page cap was reached (stopping)",
                    bronze.log_id(account_id), MAX_HISTORY_PAGES)
        truncated = True
    return {"accountId": account_id, "transactionCount": count,
            "oldestTransactionDate": oldest, "truncated": truncated,
            "transactions": all_tx}


def build_manifest(status: str, *, created_at: str, accounts: list[dict],
                   counts: dict, since: date | None, until: date | None,
                   formats: tuple[str, ...],
                   statement_coverage: dict | None = None) -> dict:
    """The run.json body. `status` is 'in-progress' at creation, overwritten
    with 'complete' (or 'dry-run') at the end. `created_at` is the run's
    slug, the instant it opened. Account ids only — no balances or numbers
    beyond the already-masked external id the roster carries.

    `statement_coverage` says, per account, how many statement PDFs were
    written and how many the listing held for the window (null when the
    listing did not read)."""
    return {
        "source": "firstcitizens",
        "status": status,
        "created_at": created_at,
        "since": since.isoformat() if since else None,
        "until": until.isoformat() if until else None,
        "formats": list(formats),
        "account_ids": [a.get("id") for a in accounts],
        "counts": counts,
        "statement_coverage": statement_coverage or {},
    }


def _export_account(context, acct: dict, run_dir: Path,
                    formats: tuple[str, ...],
                    posted_date: str | None = None) -> int:
    """Fetch each requested export format for one account. The POST body is
    multipart carrying only the q2token; `posted_date` narrows the export to
    the `--lookback` window on the URL, matching the history (DESIGN.md §3).
    Returns the number of files written."""
    acct_id = acct["id"]
    # Binary fetch — override the JSON Accept the shared header sets, so the
    # server returns the file bytes rather than a JSON envelope.
    headers = {**login.q2_headers(context), "Accept": "*/*"}
    token = headers.get(q2client.Q2TOKEN, "")
    written = 0
    for fmt in formats:
        url = q2client.account_export_url(acct_id, fmt, posted_date=posted_date)
        try:
            resp = context.request.post(
                url, headers=headers, multipart={q2client.Q2TOKEN: token})
            if not 200 <= resp.status < 300:
                log.warning("export %s/%s: HTTP %s", bronze.log_id(acct_id), fmt, resp.status)
                continue
            out = (run_dir / "transactions"
                   / f"{bronze.safe_stem(acct_id)}.{fmt}")
            bronze.atomic_write_bytes(out, resp.body())
            written += 1
        except Exception as exc:
            # safe_error, never %r: a Playwright Call log repeats the
            # request headers, q2token and cookies included.
            log.warning("export %s/%s failed: %s", bronze.log_id(acct_id), fmt,
                        debugcap.safe_error(exc))
    return written


def _statement_in_window(period: str, since: date | None) -> bool:
    """Keep a statement whose `period` (MM/DD/YYYY, its end-of-cycle date)
    falls on or after `since` — the `--lookback` window applied to documents
    (the statement list itself is not date-filterable server-side). An
    unparseable period is kept (fail-open)."""
    if since is None:
        return True
    with contextlib.suppress(ValueError):
        return datetime.strptime(period, "%m/%d/%Y").date() >= since
    return True


def _statement_name(period: str, taken: set[str]) -> str:
    """The file name of a statement: its period, which `load` reads the
    statement date from. A period already `taken` in this run gets a
    counter after it, so a second statement of one period is kept beside
    the first."""
    stem = bronze.safe_stem(period)
    name, n = f"{stem}.pdf", 1
    while name in taken:
        n += 1
        name = f"{stem}_{n}.pdf"
    taken.add(name)
    return name


def _download_statements(context, acct: dict, run_dir: Path,
                         since: date | None = None) -> dict:
    """List an account's statements and fetch each PDF within the window
    (DESIGN.md §3). Returns the account's coverage row: the PDFs written,
    and the statements the listing holds for the window, null when the
    listing did not read."""
    acct_id = acct["id"]
    failed = {"statements": 0, "expected": None, "complete": False}
    status, body = login.q2_get_json(
        context, q2client.account_statement_list_url(acct_id))
    if status != 200 or body is None:
        log.warning("statement list %s: HTTP %s", bronze.log_id(acct_id), status)
        return failed
    bronze.atomic_write_json(
        run_dir / "raw" / f"statements-{bronze.safe_stem(acct_id)}.json", body)
    listed = q2client.parse_statement_list(body)
    if listed is None:
        log.warning("statement list %s: the answer holds no listing",
                    bronze.log_id(acct_id))
        return failed
    out_dir = run_dir / "statements" / bronze.safe_stem(acct_id)
    # The PDF POST requires the q2token as a multipart form field (like the
    # export); a header-only POST 400s.
    pdf_headers = {**login.q2_headers(context), "Accept": "*/*"}
    token = pdf_headers.get(q2client.Q2TOKEN, "")
    written = expected = 0
    taken: set[str] = set()
    for row in listed:
        if not _statement_in_window(row["period"], since):
            continue
        expected += 1
        url = q2client.account_statement_pdf_url(acct_id, row["doc_id"])
        try:
            resp = context.request.post(
                url, headers=pdf_headers, multipart={q2client.Q2TOKEN: token})
            if not 200 <= resp.status < 300:
                log.warning("statement pdf %s/%s: HTTP %s",
                            bronze.log_id(acct_id), row["period"], resp.status)
                continue
            data = resp.body()
            if not data.startswith(b"%PDF"):
                log.warning("statement pdf %s/%s: the answer is not a PDF",
                            bronze.log_id(acct_id), row["period"])
                continue
            name = _statement_name(row["period"], taken)
            if name != f"{bronze.safe_stem(row['period'])}.pdf":
                log.warning("statement pdf %s/%s: a second statement of "
                            "this period; kept as %s",
                            bronze.log_id(acct_id), row["period"], name)
            bronze.atomic_write_bytes(out_dir / name, data)
            written += 1
        except Exception as exc:
            # safe_error, never %r (see the export loop above).
            log.warning("statement pdf %s/%s failed: %s",
                        bronze.log_id(acct_id), row["period"], debugcap.safe_error(exc))
    return {"statements": written, "expected": expected,
            "complete": written == expected}


def walk(context, bronze_dir: Path, *, formats: tuple[str, ...],
         since: date | None = None, until: date | None = None,
         documents: bool = True, dry_run: bool = False) -> dict:
    """Fetch the deposit-account data into a fresh bronze run dir over the
    authenticated context, narrowed to the `[since, until]` window
    (`--lookback`). --dry-run records the roster and logs each account's
    transaction total, but fetches no history, exports or statements, and
    stamps the manifest 'dry-run'."""
    # The server-side window carried on the history + export URLs (§3). None
    # when no window was resolved → the account's full history.
    posted_date = (q2client.posted_date_range(since, until)
                   if since and until else None)
    slug = bronze.ts_slug()
    run = bronze.open_run(bronze_dir, slug, dry_run=dry_run,
                          dry_policy="stamp", meta=build_manifest(
                              bronze.IN_PROGRESS, created_at=slug,
                              accounts=[], counts={},
                              since=since, until=until, formats=formats))
    run_dir = run.dir
    (run_dir / "raw").mkdir(parents=True, exist_ok=True)
    (run_dir / "history").mkdir(exist_ok=True)
    (run_dir / "transactions").mkdir(exist_ok=True)
    if documents:
        (run_dir / "statements").mkdir(exist_ok=True)

    status, roster = login.q2_get_json(context, q2client.accounts_url())
    if status != 200 or roster is None:
        raise RuntimeError(f"could not fetch the account roster (HTTP {status})")
    bronze.atomic_write_json(run_dir / "raw" / "accounts.json", roster)
    accounts = q2client.parse_accounts(roster)
    bronze.atomic_write_json(run_dir / "accounts.json", accounts)
    log.info("roster: %d deposit account(s)", len(accounts))

    counts = {"transactions": 0, "exports": 0, "statements": 0}
    statement_coverage: dict = {}
    # An account's history is missing or not all of it came, or a statement
    # the listing holds was not fetched.
    short = False
    for acct in accounts:
        acct_id = acct["id"]
        if dry_run:
            # Enumerate only — a single page-1 peek (within the window)
            # reports the totals (read-only), but nothing is written.
            st, body = login.q2_get_json(
                context, q2client.account_history_page_url(
                    acct_id, 1, posted_date=posted_date))
            if st != 200 or body is None:
                short = True
                log.warning("  [dry-run] history %s: HTTP %s",
                            bronze.log_id(acct_id), st)
                continue
            d = q2client.history_data(body)
            log.info("  [dry-run] %s: %s transactions (oldest %s); would "
                     "fetch history + %s exports + statements", bronze.log_id(acct_id),
                     d.get("transactionCount"), d.get("oldestTransactionDate"),
                     "+".join(formats))
            continue
        # The accountHistory JSON is the richest, authoritative ledger — a
        # stable transactionId AND a runningBalance per row (DESIGN.md
        # §3/§4.3). Paginated in full within the window.
        merged = _fetch_history(context, acct_id, posted_date=posted_date)
        if merged is not None:
            bronze.atomic_write_json(
                run_dir / "history" / f"{bronze.safe_stem(acct_id)}.json",
                merged)
            got, total = len(merged["transactions"]), merged["transactionCount"]
            counts["transactions"] += got
            if merged["truncated"] or (isinstance(total, int)
                                       and got != total):
                short = True
                log.warning("history %s: fetched %d of %s transactions",
                            bronze.log_id(acct_id), got,
                            total if isinstance(total, int)
                            else "an unstated number of")
            else:
                log.info("  %s: %d transactions", bronze.log_id(acct_id), got)
        else:
            short = True
            log.warning("history %s: fetch failed", bronze.log_id(acct_id))

        counts["exports"] += _export_account(context, acct, run_dir, formats,
                                             posted_date=posted_date)
        if documents:
            row = statement_coverage[acct_id] = _download_statements(
                context, acct, run_dir, since=since)
            counts["statements"] += row["statements"]
            if not row["complete"]:
                short = True
                log.warning("statements %s: fetched %d of %s",
                            bronze.log_id(acct_id), row["statements"],
                            "a listing that did not read"
                            if row["expected"] is None else row["expected"])

    status_str = bronze.DRY_RUN if dry_run else bronze.COMPLETE_STATUS
    run.finish(build_manifest(
        status_str, created_at=slug, accounts=accounts, counts=counts,
        since=since, until=until, formats=formats,
        statement_coverage=statement_coverage))
    log.info("download %s: %s", status_str, counts)
    return {"run_dir": str(run_dir), "accounts": len(accounts),
            "short": short, **counts}


def _resolve_formats(raw: list[str] | None) -> tuple[str, ...]:
    """Validate --format handles against q2client.EXPORT_FORMATS; default to
    DEFAULT_EXPORT_FORMATS. Unknown handles fail loudly (fleet convention)."""
    if not raw:
        return q2client.DEFAULT_EXPORT_FORMATS
    unknown = [f for f in raw if f not in q2client.EXPORT_FORMATS]
    if unknown:
        raise SystemExit(
            f"unknown export format(s): {', '.join(unknown)} "
            f"(known: {', '.join(sorted(q2client.EXPORT_FORMATS))})")
    return tuple(raw)


def run_download(args: argparse.Namespace) -> int:
    # Bounded collector: `accountHistory` and `accountExport` narrow
    # server-side to the `--lookback` window via `postedDate` (DESIGN.md §3),
    # so resolve_standard's (since, until) is honored at the source. The
    # default window (~90 days) suits routine refreshes; `--lookback all`
    # pulls the account's complete history for the initial backfill.
    since, until = cli.resolve_standard(args, verb="download", log=log)
    formats = _resolve_formats(args.format)
    bronze.ensure_writable_dir(args.bronze_dir)
    with login.camoufox(args.profile_dir) as (context, page):
        try:
            ok = login.drive_to_auth(context, page, args,
                                     two_factor=login.TWOFACTOR_NONE)
        except login.NeedsLogin as exc:
            log.error("%s", exc)
            return cli.EXIT_NEEDS_PERSON
        if not ok:
            log.error("authentication failed; see the message above")
            return 1
        summary = walk(context, args.bronze_dir, since=since,
                       until=until, formats=formats,
                       documents=not args.no_documents, dry_run=args.dry_run)
    log.info("done: %s", summary)
    return cli.EXIT_SHORT if summary["short"] else cli.EXIT_OK


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip().splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--profile-dir", type=Path,
                   default=login.DEFAULT_PROFILE_DIR,
                   help="Persistent Camoufox profile dir (holds the "
                        "device-trust). Default: %(default)s.")
    p.add_argument("--bronze-dir", type=Path, required=True,
                   help="Bronze tree root (the wrapper passes /data).")
    p.add_argument("--env-file", type=Path, default=login.DEFAULT_ENV_FILE,
                   help="Bash-sourced env file with the credentials. "
                        "Default: %(default)s.")
    p.add_argument("--format", action="append",
                   help="Export format handle to fetch (repeatable). Known: "
                        f"{', '.join(sorted(q2client.EXPORT_FORMATS))}. "
                        f"Default: {'+'.join(q2client.DEFAULT_EXPORT_FORMATS)}.")
    p.add_argument("--no-documents", action="store_true",
                   help="Skip the statement-PDF pass (the run's heavy part).")
    p.add_argument("--dry-run", action="store_true",
                   help="Record the roster and log each account's "
                        "transaction total, but fetch no history, exports "
                        "or statements; stamp the manifest 'dry-run'.")
    p.add_argument("--debug", action="store_true",
                   help="Capture login DOM/screenshots into --screenshot-dir.")
    p.add_argument("--screenshot-dir", type=Path, default=Path("/debug"),
                   help="Where login diagnostics land (outside bronze). "
                        "Default: %(default)s.")
    cli.add_standard_args(p, verb="download")
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose or args.debug)
    return run_download(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
