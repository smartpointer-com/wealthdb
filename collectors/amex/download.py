#!/usr/bin/env python3
"""American Express bronze download — the whole run, sign-in included.

`download` is the one verb that signs in (DESIGN.md §L): it launches the
persistent Camoufox profile, submits the form (a trusted device is signed in
with no challenge, §G), answers a passcode from the terminal when there is
one and registers the device while it is there, and then fetches the card
data over REST via `page.request`, because no data endpoint carries a
bot-defense sensor header (§A). No DOM scraping.

Without a terminal the unattended contract still holds: a challenge raises
`NeedsLogin` and fails loudly rather than blocking on a prompt nobody will
answer. A captcha is never answerable here — `vnc-login` is the verb for
that, and it runs this same walk behind a hand-driven sign-in.

Captured, into a UTC-stamped bronze run dir (the fleet layout):

    <run>/
      run.json                      status manifest (in-progress → complete)
      accounts.json                 the card roster
      activity/<key>.json           the merged activity ledger: every row in
                                    the window, the category code → label
                                    map, and the cycle balance block
      transactions/<key>.<ext>      activity exports (per --format)
      statements/<key>/<date>.pdf   statement PDFs (--no-documents skips)
      statements/<key>/yes-<yr>.pdf year-end summary PDFs
      raw/*.json                    raw roster / statement-archive bodies
                                    (provenance)

The activity JSON is the ledger of record — it alone carries the stable row
id, both charge and post dates, the merchant category, pending rows and the
cycle balances (DESIGN.md §D). The exports are captured as provenance and
for the columns the JSON lacks.

Read-only (AGENTS.md): only the card accounts are touched (the roster is
filtered to the card product type), and every call is a read — the exports
and document fetches return copies of already-authorized data. Never a
payment, rewards, offers, or settings surface.
"""
from __future__ import annotations

import argparse
import calendar
import contextlib
import logging
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from collectorkit import bronze, cli, debugcap

import amexclient
import explore
import login

log = logging.getLogger("amex.download")

# Safety cap on activity pagination (100 rows/page → 50k rows). A real card
# is far under this; the cap only bounds a runaway loop.
MAX_ACTIVITY_PAGES = 500


def _months_back(d: date, months: int) -> date:
    """`d` rolled back a whole number of CALENDAR months.

    A day the target month does not have is clamped to its last (31 Mar
    minus one month is 28 or 29 Feb), which is the same rule the source's
    own horizon follows."""
    index = d.month - 1 - months
    year = d.year + index // 12
    month = index % 12 + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def clamp_since(since: date | None, until: date) -> tuple[date | None, bool]:
    """Clamp `since` to the structured channels' 24-month horizon.

    The activity JSON and every export stop there (`maxAvailableMonths`,
    DESIGN.md §E); asking for more returns the capped window silently. The
    fleet rule is to narrow to what the source can honor and **warn** rather
    than either failing or pretending. Returns (since, was_clamped)."""
    if since is None:
        return None, False
    # The floor is the source's own `startDateForSearch` — 24 CALENDAR
    # months, not 24 thirty-day ones (DESIGN.md §E). Counting 30-day months
    # would land about ten days short, so `--lookback 2y` would warn about a
    # window the source honors and move the manifest's `since` away from
    # what was asked for. No safety hedge either way: over-asking by a day
    # is harmless because the server truncates the window silently, and the
    # seam is MIN(posted_at) over the rows that landed, not this date.
    floor = _months_back(until, amexclient.MAX_AVAILABLE_MONTHS)
    if since < floor:
        return floor, True
    return since, False


def _paginate(context, account_token: str, *, since: date | None,
              until: date | None) -> dict:
    """Fetch every activity row in the window, merging the pages.

    `offset` is 1-based, but whether it counts ROWS or PAGES is not settled
    by the captures — the SPA only ever sent offset=1 (DESIGN.md §D). Rather
    than guess, this walks with a row-based step and checks the result: a
    continuation that returns no row it has not already seen means the step
    was wrong, so it retries that page with the page-based step and keeps
    whichever works, logging which one it settled on. Dedup on the row id
    makes both readings safe regardless.

    Returns the merged ledger plus the category map and balance block.
    `truncated` says the walk was cut off, by a failed page or the page cap,
    rather than ending at the source's last row."""
    rows: list[dict] = []
    seen: set[str] = set()
    categories: dict = {}
    balances: dict = {}
    total: int | None = None
    limit = amexclient.ACTIVITY_PAGE_SIZE
    offset, page_index, mode = 1, 1, None
    truncated = False

    for _ in range(MAX_ACTIVITY_PAGES):
        body_req = amexclient.activity_body(
            account_token, view=amexclient.VIEW_DATE_RANGE,
            since=since, until=until, limit=limit, offset=offset)
        status, body = login.fn_post(
            context, amexclient.FN_ACCOUNT_ACTIVITY, body_req)
        if status != 200 or body is None:
            if not rows:
                raise RuntimeError(
                    f"activity fetch failed (HTTP {status})")
            log.warning("activity page at offset %d: HTTP %s (stopping)",
                        offset, status)
            truncated = True
            break
        if total is None:
            total = amexclient.activity_total(body)
            balances = amexclient.activity_balances(body)
        categories.update(amexclient.activity_categories(body))
        page_rows = amexclient.activity_transactions(body)
        new = [t for t in page_rows
               if amexclient.transaction_id(t) not in seen]
        if not new:
            if mode is None and page_index == 2 and page_rows:
                # The first continuation came back with rows already seen,
                # so the row-based step was wrong and the offset counts
                # pages. Retry this same continuation the other way; the
                # dedup above makes the wasted request harmless.
                mode = "pages"
                offset = 2
                continue
            break
        if mode is None and page_index > 1:
            mode = "rows"
        rows.extend(new)
        seen.update(amexclient.transaction_id(t) for t in new)
        if len(page_rows) < limit:
            break
        if isinstance(total, int) and len(rows) >= total:
            break
        page_index += 1
        offset = (page_index if mode == "pages"
                  else (page_index - 1) * limit + 1)
    else:
        log.warning("activity: the %d-page cap was reached (stopping)",
                    MAX_ACTIVITY_PAGES)
        truncated = True
    if mode:
        # Which unit `offset` counts was never settled by a capture, so the
        # first run that needs a continuation is the one that measures it.
        # Say so at INFO and record it in the manifest: burying a measurement
        # at DEBUG means paying for it again.
        log.info("activity pagination: offsets count %s (%d page(s))",
                 "PAGES" if mode == "pages" else "ROWS", page_index)
    return {
        "accountToken": account_token,
        "paginationMode": mode,
        "totalTransactionCount": total,
        "truncated": truncated,
        "since": since.isoformat() if since else None,
        "until": until.isoformat() if until else None,
        "categories": categories,
        "balancesDetails": balances,
        "transactions": rows,
    }


def activity_coverage(merged: dict | None) -> dict:
    """One account's coverage row for run.json: how the rows fetched compare
    with the total the source stated. None stands for a fetch that failed.

    `complete` is null when the walk ended normally and the source stated no
    usable total, so a fetch that was never measured cannot read as a
    positive claim of full coverage."""
    if merged is None:
        return {"transactions": 0, "expected": None, "complete": False}
    got, total = len(merged["transactions"]), merged["totalTransactionCount"]
    if merged["truncated"]:
        complete = False
    else:
        complete = got >= total if isinstance(total, int) else None
    return {"transactions": got, "expected": total, "complete": complete}


def _export_account(context, acct: dict, run_dir: Path,
                    formats: tuple[str, ...], *, since: date | None,
                    until: date | None) -> int:
    """Fetch each requested export format for one card over the window.

    The export URL is constructed (every parameter is known) rather than
    lifted from the payload, so the file carries the window this run asked
    for. Returns the number of files written."""
    key = acct["account_key"]
    written = 0
    for fmt in formats:
        url = amexclient.export_url(key, fmt, since=since, until=until)
        try:
            resp = context.request.get(url, headers={"Accept": "*/*"})
            if not 200 <= resp.status < 300:
                log.warning("export %s/%s: HTTP %s",
                            bronze.log_id(key), fmt, resp.status)
                continue
            ext = amexclient.EXPORT_EXTENSIONS[fmt]
            out = run_dir / "transactions" / f"{bronze.safe_stem(key)}.{ext}"
            bronze.atomic_write_bytes(out, resp.body())
            written += 1
        except Exception as exc:
            # safe_error, never %r: a Playwright request error's Call log
            # reproduces the request headers, cookie jar included, and this
            # line is written to be pasted around.
            log.warning("export %s/%s failed: %s", bronze.log_id(key), fmt,
                        debugcap.safe_error(exc))
    return written


def _statement_in_window(end_date: str, since: date | None) -> bool:
    """Keep a statement period ending on or after `since` — `--lookback`
    applied to documents. An unparseable date is kept (fail-open)."""
    if since is None:
        return True
    with contextlib.suppress(ValueError):
        return datetime.strptime(end_date, "%Y-%m-%d").date() >= since
    return True


def _fetch_pdf(context, url: str, out: Path) -> bool:
    if not url:
        return False
    try:
        resp = context.request.get(url, headers={"Accept": "*/*"})
        if not 200 <= resp.status < 300:
            log.warning("document %s: HTTP %s", out.name, resp.status)
            return False
        data = resp.body()
        if not data.startswith(b"%PDF"):
            log.warning("document %s: the answer is not a PDF", out.name)
            return False
        bronze.atomic_write_bytes(out, data)
        return True
    except Exception as exc:
        log.warning("document %s failed: %s", out.name,
                    debugcap.safe_error(exc))
        return False


def _download_statements(context, acct: dict, run_dir: Path, *,
                         since: date | None) -> tuple[dict, int]:
    """List a card's statement archive and fetch each PDF in the window.

    The archive comes from the activity endpoint's STATEMENTS view, in one
    response, and each period carries its own opaque document URL — which is
    used verbatim, since it cannot be constructed (DESIGN.md §E).

    Returns (coverage, year-end summary PDFs written). The coverage row says
    how many statement PDFs were written and how many the source offers in
    the window, null when the listing failed. A period that offers no PDF is
    not expected, and a year-end summary is never counted there."""
    key = acct["account_key"]
    status, body = login.fn_post(
        context, amexclient.FN_ACCOUNT_ACTIVITY,
        amexclient.activity_body(acct["account_token"],
                                 view=amexclient.VIEW_STATEMENTS))
    if status != 200 or body is None:
        log.warning("statement list %s: HTTP %s", bronze.log_id(key), status)
        return {"statements": 0, "expected": None, "complete": False}, 0
    bronze.atomic_write_json(
        run_dir / "raw" / f"statements-{bronze.safe_stem(key)}.json", body)
    out_dir = run_dir / "statements" / bronze.safe_stem(key)
    entries = amexclient.parse_statements(body)
    structured = sum(1 for e in entries if e.has_structured_export)
    log.info("  %s: %d statement period(s), %d with a structured export",
             bronze.log_id(key), len(entries), structured)
    pdfs = expected = 0
    for entry in entries:
        if not entry.offers_pdf or not _statement_in_window(entry.end_date,
                                                            since):
            continue
        expected += 1
        out = out_dir / f"{bronze.safe_stem(entry.end_date)}.pdf"
        pdfs += _fetch_pdf(context, entry.pdf_url, out)
    summaries = 0
    for row in amexclient.parse_year_end_summaries(body):
        out = out_dir / f"yes-{bronze.safe_stem(str(row['year']))}.pdf"
        summaries += _fetch_pdf(context, row["pdf_url"], out)
    if pdfs < expected:
        log.warning("statements %s: fetched %d of %d — the run stays "
                    "loadable, and run.json flags this account as short",
                    bronze.log_id(key), pdfs, expected)
    return {"statements": pdfs, "expected": expected,
            "complete": pdfs == expected}, summaries


def build_manifest(status: str, *, created_at: str, accounts: list[dict],
                   counts: dict, since: date | None, until: date | None,
                   formats: tuple[str, ...], clamped: bool,
                   documents_since: date | None,
                   pagination: str | None = None,
                   coverage: dict | None = None,
                   statement_coverage: dict | None = None) -> dict:
    """The run.json body. `status` is 'in-progress' at creation, overwritten
    with 'complete' (or 'dry-run') at the end. `created_at` is the run's
    slug, the instant it opened. Account keys only — no balances, and no
    card number beyond the mask the roster already carries.

    `coverage` says, per account, how much of the activity window the source
    actually honored, and `statement_coverage` how many of the statement
    PDFs offered in the documents window were fetched. A run whose fetch
    came back short is still `complete` — what it holds is real and loadable
    — but a consumer must be able to tell it from one that got everything,
    which `status` alone cannot."""
    return {
        "source": "amex",
        "status": status,
        "created_at": created_at,
        "since": since.isoformat() if since else None,
        "until": until.isoformat() if until else None,
        "window_clamped": clamped,
        # The documents run on the window as requested, so a clamped run
        # covers a wider span in statements than in activity.
        "documents_since": (documents_since.isoformat()
                            if documents_since else None),
        # Which unit the activity endpoint's `offset` counts, as measured by
        # this run — None when one page sufficed and nothing was measured.
        "pagination_mode": pagination,
        "formats": list(formats),
        "account_keys": [a.get("account_key") for a in accounts],
        "counts": counts,
        # Per account: rows fetched, rows the source said it had, and
        # whether the two agree. See the docstring.
        "coverage": coverage or {},
        "statement_coverage": statement_coverage or {},
    }


def walk(context, bronze_dir: Path, *, since: date | None = None,
         until: date | None = None, formats: tuple[str, ...] = (),
         documents: bool = True, dry_run: bool = False) -> dict:
    """Fetch the card data into a fresh bronze run dir over the authenticated
    context, narrowed to the `[since, until]` window (`--lookback`).
    --dry-run enumerates the roster and pages the activity window, but
    writes the roster only — no activity, exports or documents — and stamps
    the manifest 'dry-run'."""
    formats = formats or amexclient.DEFAULT_EXPORT_FORMATS
    until = until or datetime.now(timezone.utc).date()
    # Two windows, not one. The activity JSON and every export stop at the
    # provider's 24-month horizon, so theirs is clamped; the statement
    # archive reaches the provider's full retention, so the documents keep
    # the window as asked for. Clamping both would put the deep backfill
    # (DESIGN.md §E) out of reach of every invocation, which is the only
    # thing that reaches past 24 months.
    documents_since = since if documents else None
    since, clamped = clamp_since(since, until)
    if clamped:
        log.warning("--lookback reaches past the %d-month horizon Amex's "
                    "activity and exports offer; narrowed to %s.%s",
                    amexclient.MAX_AVAILABLE_MONTHS, since,
                    " The statement PDFs reach further and are still fetched."
                    if documents else
                    " --no-documents, so nothing this run reaches further.")

    slug = bronze.ts_slug()
    run = bronze.open_run(bronze_dir, slug, dry_run=dry_run,
                          dry_policy="stamp", meta=build_manifest(
                              bronze.IN_PROGRESS, created_at=slug,
                              accounts=[], counts={},
                              since=since, until=until, formats=formats,
                              clamped=clamped,
                              documents_since=documents_since))
    run_dir = run.dir
    (run_dir / "raw").mkdir(parents=True, exist_ok=True)
    (run_dir / "activity").mkdir(exist_ok=True)
    (run_dir / "transactions").mkdir(exist_ok=True)
    if documents:
        (run_dir / "statements").mkdir(exist_ok=True)

    status, roster = login.fn_post(context, amexclient.FN_CUSTOMER_OVERVIEW)
    if status != 200 or roster is None:
        raise RuntimeError(f"could not fetch the card roster (HTTP {status})")
    bronze.atomic_write_json(run_dir / "raw" / "overview.json", roster)
    accounts = amexclient.parse_accounts(roster)
    bronze.atomic_write_json(run_dir / "accounts.json", accounts)
    log.info("roster: %d card account(s)", len(accounts))

    counts = {"transactions": 0, "exports": 0, "statements": 0,
              "year_end_summaries": 0}
    coverage: dict = {}
    statement_coverage: dict = {}
    pagination: str | None = None
    for acct in accounts:
        # `stem` names files (the loader joins on the full key); `shown` is
        # the shortened form the log carries.
        stem = bronze.safe_stem(acct["account_key"])
        shown = bronze.log_id(acct["account_key"])
        if not acct["account_token"]:
            log.warning("account %s has no activity token — skipped", shown)
            # Recorded rather than omitted: a key present in `accounts` with
            # no coverage row is indistinguishable from one the block forgot,
            # and telling a full fetch from a short one is the whole point.
            coverage[acct["account_key"]] = activity_coverage(None)
            continue
        if dry_run:
            try:
                merged = _paginate(context, acct["account_token"],
                                   since=since, until=until)
            except RuntimeError as exc:
                log.warning("  [dry-run] %s: %s", shown, exc)
                coverage[acct["account_key"]] = activity_coverage(None)
                continue
            coverage[acct["account_key"]] = activity_coverage(merged)
            pagination = merged.get("paginationMode") or pagination
            log.info("  [dry-run] %s: %s row(s) in window (total %s); "
                     "would fetch %s exports + statements", shown,
                     len(merged["transactions"]),
                     merged["totalTransactionCount"], "+".join(formats))
            continue
        try:
            merged = _paginate(context, acct["account_token"],
                               since=since, until=until)
        except RuntimeError as exc:
            log.warning("activity %s: %s — the run stays loadable, and "
                        "run.json flags this account as short", shown, exc)
            coverage[acct["account_key"]] = activity_coverage(None)
        else:
            pagination = merged.get("paginationMode") or pagination
            bronze.atomic_write_json(
                run_dir / "activity" / f"{stem}.json", merged)
            row = coverage[acct["account_key"]] = activity_coverage(merged)
            got, total = row["transactions"], row["expected"]
            counts["transactions"] += got
            if row["complete"] is False:
                log.warning("activity %s: fetched %d of %s rows — the run "
                            "stays loadable, and run.json flags this account "
                            "as short", shown, got,
                            "an unstated number of" if total is None
                            else total)
            else:
                log.info("  %s: %d transaction(s)", shown, got)

        counts["exports"] += _export_account(context, acct, run_dir, formats,
                                             since=since, until=until)
        if documents:
            row, summaries = _download_statements(context, acct, run_dir,
                                                  since=documents_since)
            statement_coverage[acct["account_key"]] = row
            counts["statements"] += row["statements"]
            counts["year_end_summaries"] += summaries

    status_str = bronze.DRY_RUN if dry_run else bronze.COMPLETE_STATUS
    run.finish(build_manifest(
        status_str, created_at=slug, accounts=accounts, counts=counts,
        since=since, until=until, formats=formats, clamped=clamped,
        documents_since=documents_since, pagination=pagination,
        coverage=coverage, statement_coverage=statement_coverage))
    log.info("download %s: %s", status_str, counts)
    short = any(c["complete"] is False
                for c in (*coverage.values(), *statement_coverage.values()))
    return {"run_dir": str(run_dir), "accounts": len(accounts),
            "short": short, **counts}


def resolve_two_factor(cli_mfa: bool | None, *, vnc: bool = False,
                       isatty: bool = False) -> str:
    """Which mode a passcode challenge is answered in.

    This is the one verb that signs in (DESIGN.md §L), so a challenge is a
    routine event on any run rather than an exceptional one — so the default
    is **auto**: drive it from the terminal when stdin is a TTY, and keep the
    unattended contract when it is not, where a run fails loudly rather
    than blocking on a prompt nobody will answer.

    `--vnc-mfa` (what the `vnc-login` verb passes) hands the challenge to a
    human in the browser instead; it is the only mode that can answer a
    captcha. `--cli-mfa` / `--no-cli-mfa` force either half of the default.
    """
    if vnc:
        return login.TWOFACTOR_VNC
    if cli_mfa is True:
        return login.TWOFACTOR_CLI
    if cli_mfa is False:
        return login.TWOFACTOR_NONE
    return login.TWOFACTOR_CLI if isatty else login.TWOFACTOR_NONE


def _resolve_formats(raw: list[str] | None) -> tuple[str, ...]:
    """Validate --format handles against amexclient.EXPORT_FORMATS; default
    to DEFAULT_EXPORT_FORMATS. Unknown handles fail loudly (fleet
    convention)."""
    if not raw:
        return amexclient.DEFAULT_EXPORT_FORMATS
    unknown = [f for f in raw if f not in amexclient.EXPORT_FORMATS]
    if unknown:
        raise SystemExit(
            f"unknown export format(s): {', '.join(unknown)} "
            f"(known: {', '.join(sorted(amexclient.EXPORT_FORMATS))})")
    return tuple(raw)


def run_download(args: argparse.Namespace) -> int:
    # Bounded collector: the activity call takes an explicit date range and
    # the export takes start_date/end_date, so `--lookback` narrows at the
    # source (DESIGN.md §E). Past 24 months the structured channels stop and
    # clamp_since warns; the statement PDFs still reach further.
    since, until = cli.resolve_standard(args, verb="download", log=log)
    formats = _resolve_formats(args.format)
    two_factor = resolve_two_factor(args.cli_mfa, vnc=args.vnc_mfa,
                                    isatty=sys.stdin.isatty())
    if two_factor == login.TWOFACTOR_CLI:
        log.info("a passcode challenge, if one fires, will be answered from "
                 "this terminal")
    bronze.ensure_writable_dir(args.bronze_dir)
    with login.camoufox(args.profile_dir, fresh=args.fresh) as (context, page):
        try:
            ok = login.drive_to_auth(context, page, args,
                                     two_factor=two_factor)
        except login.NeedsLogin as exc:
            log.error("%s", exc)
            return cli.EXIT_NEEDS_PERSON
        except login.LogonFailed as exc:
            log.error("%s", exc)
            return 1
        if not ok:
            log.error("authentication failed — retry from a terminal, "
                      "which can answer the passcode an expired device "
                      "trust brings back, or `vnc-login` for a captcha")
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
                   default=explore.DEFAULT_PROFILE_DIR,
                   help="Persistent Camoufox profile dir (holds the "
                        "device-trust cookie). Default: %(default)s.")
    p.add_argument("--bronze-dir", type=Path, required=True,
                   help="Bronze tree root (the wrapper passes /data).")
    p.add_argument("--env-file", type=Path, default=explore.DEFAULT_ENV_FILE,
                   help="Bash-sourced env file with the credentials. "
                        "Default: %(default)s.")
    p.add_argument("--format", action="append",
                   help="Export format handle to fetch (repeatable). Known: "
                        f"{', '.join(sorted(amexclient.EXPORT_FORMATS))}. "
                        "Default: "
                        f"{'+'.join(amexclient.DEFAULT_EXPORT_FORMATS)}.")
    p.add_argument("--no-documents", action="store_true",
                   help="Skip the statement-PDF pass (the run's heavy part).")
    p.add_argument("--dry-run", action="store_true",
                   help="Enumerate the roster and activity but export "
                        "nothing; stamp the manifest 'dry-run'.")
    p.add_argument("--cli-mfa", dest="cli_mfa", action="store_true",
                   default=None,
                   help="Answer a passcode challenge from the terminal even "
                        "without a TTY (it will fail fast on EOF). The "
                        "default decides by whether stdin is a TTY.")
    p.add_argument("--no-cli-mfa", dest="cli_mfa", action="store_false",
                   help="Never prompt: a passcode challenge is a hard error. "
                        "The default already does this without a TTY; this "
                        "forces it.")
    p.add_argument("--vnc-mfa", action="store_true",
                   help="Hand a challenge to a human in the browser over VNC "
                        "(what the `vnc-login` verb passes). The only mode "
                        "that can answer a captcha.")
    p.add_argument("--fresh", action="store_true",
                   help="Move the persistent Camoufox profile aside first, so "
                        "the sign-in is treated as an unrecognized device and "
                        "a real passcode fires — the untrusted-device flow. "
                        "Costs a real passcode; never routine.")
    p.add_argument("--mfa-timeout", type=int, default=login.MFA_TIMEOUT_S,
                   help="Seconds to wait for the authenticated session to "
                        "appear once a challenge has been answered: the "
                        "by-hand VNC window, and the same ceiling after the "
                        "terminal drive submits. The waits for the challenge "
                        "screen itself are fixed, and the terminal prompt "
                        "blocks until answered. Default: %(default)s.")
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
