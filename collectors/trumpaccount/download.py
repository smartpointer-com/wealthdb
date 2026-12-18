#!/usr/bin/env python3
"""Trump account bronze fetch — the REST walk over a signed-in session.

The sign-in and the fetch run in one browser lifetime: the wrapper's
`download` verb is `login.py --bronze-dir /data`, which reuses the session
or signs in, then calls :func:`walk` here with a `login.Api` (`fetch()`
inside the page, with the bearer). This module does no DOM scraping.

Captured, into a UTC-stamped bronze run dir:

    <run>/
      run.json                        status manifest (in-progress → complete)
      accounts.json                   the 530A accounts, as served (§C)
      transfers.json                  their transfers, each with its
                                      contribution detail (§D)
      instruments.json                the instruments the orders name
      gifting.json                    the login's gift feed, as served
      <account_number>/
        orders.json                   every order with its executions (§D)
        positions.json                the positions the orders name (§F)
        dividends.json                every dividend (§D)
        performance.json              the value series, span `all` (§F)
        gift_history.json             the account's gift feed, as served
        documents/listing.json + <date>_<edoc_id>.pdf   the trade
                                      confirmations (§E)
        statements/listing.json + <date>_<id>.pdf   the monthly
                                      statements (§E)

The gift feeds are kept as served: the gift row is not mapped, so no
shape is assumed and no feed is paged (DESIGN.md §D). A feed that names
another page is written nowhere.

An account's orders and dividends listings keep that account's rows
only: a row that names another account is left out, as every account
but a 530A one is (AGENTS.md), and the loader refuses a file that holds
one.

Read-only (AGENTS.md): every call is a GET. A short run is a complete one
that says so: a listing not read to its end or that failed (written
nowhere), a contribution detail that failed, or a document that did not
download, sets `short`. An account list without its rows, with a second
page, or with rows but no 530A account fails the run, since gold reads it
as the whole roster. A 401 or 403 ends the bearer (`rh.BearerEnded`) and
stops the run.
"""
from __future__ import annotations

import logging
from pathlib import Path

from collectorkit import bronze, debugcap

import robinhood as rh

log = logging.getLogger("trumpaccount.download")

MAX_PAGES = 200
# Reads go this far apart, like a person paging through the app.
PACE_MS = 400


class Short(Exception):
    """A listing that could not be read to its end."""


def build_manifest(*, created_at: str, accounts: list[str],
                   counts: dict) -> dict:
    """The run.json body; `bronze.Run` adds the status. `created_at` is the
    run's slug, the instant it opened. Account numbers only — no balances
    or names."""
    return {
        "source": "trumpaccount",
        "created_at": created_at,
        "account_numbers": accounts,
        "counts": counts,
    }


def fetch_listing(api, url: str, pump, what: str) -> list[dict]:
    """Every page of a listing that pages by `next`. Raises Short when a
    page fails, holds no `results` list, names a `next` the bearer may not
    follow, or the page cap is passed: a partial listing would read as the
    whole one."""
    rows: list[dict] = []
    for _ in range(MAX_PAGES):
        status, body = api.get_json(url)
        page = rh.results(body) if status == 200 else None
        if page is None:
            raise Short(f"{what}: HTTP {status}" if status != 200
                        else f"{what}: no result list")
        rows.extend(page)
        try:
            url = rh.next_url(body)
        except ValueError as exc:
            raise Short(f"{what}: {exc}") from None
        if url is None:
            return rows
        pump(PACE_MS)
    raise Short(f"{what}: passed the {MAX_PAGES}-page cap")


def own_listing(api, url: str, account_number: str, pump,
                what: str) -> list[dict]:
    """An account's listing (`fetch_listing`) without the rows that name
    another account (`rh.own_rows`). Their count is logged, never an
    identifier."""
    rows = fetch_listing(api, url, pump, what)
    own = rh.own_rows(rows, account_number)
    if len(own) < len(rows):
        log.info("%s %s: left out %d row(s) of another account",
                 bronze.log_id(account_number), what, len(rows) - len(own))
    return own


def fetch_accounts(api) -> list[dict]:
    """The 530A accounts. The list is the whole roster a run covers, so an
    answer without its rows, one that names a second page, and one whose
    rows hold no 530A account all fail the run. An answer with no rows is
    an empty roster."""
    status, body = api.get_json(rh.accounts_url())
    rows = rh.results(body) if status == 200 else None
    if rows is None:
        raise RuntimeError(f"could not read the account list (HTTP {status})")
    if rh.names_next_page(body):
        raise RuntimeError("the account list names a second page; the "
                           "roster would be short")
    accounts = rh.trump_accounts(rows)
    if rows and not accounts:
        raise RuntimeError("the account list holds no 530A account")
    return accounts


def fetch_json(api, url: str, what: str) -> object:
    """One GET whose 200 answer is kept as served. Raises Short otherwise."""
    status, body = api.get_json(url)
    if status != 200 or body is None:
        raise Short(f"{what}: HTTP {status}")
    return body


def fetch_feed(api, url: str, what: str) -> object:
    """A gift feed's first page, kept as served. Its rows are not mapped
    (§D), so it is not paged: an answer that names another page raises
    Short, as a partial feed would read as the whole one."""
    body = fetch_json(api, url, what)
    if rh.names_next_page(body):
        raise Short(f"{what}: names another page, which is not read")
    return body


def fetch_positions(api, account_number: str, orders: list[dict],
                    pump) -> list[dict]:
    """The positions the account's orders name (§F). A 404 is a position
    never held or closed, and is left out. A position off the account's
    own resources raises Short."""
    try:
        urls = rh.position_urls(orders, account_number)
    except ValueError as exc:
        raise Short(f"positions: {exc}") from None
    out = []
    for url in urls:
        status, body = api.get_json(url)
        if status == 404:
            continue
        if status != 200 or not isinstance(body, dict):
            raise Short(f"position: HTTP {status}")
        out.append(body)
        pump(PACE_MS)
    return out


def fetch_documents(api, account_number: str, orders: list[dict],
                    pump) -> list[dict]:
    """The account's trade confirmations, asked for one trade date at a
    time, as the app does (§E). The listing of every document at once is
    refused (HTTP 400)."""
    found: dict[str, dict] = {}
    for day in rh.trade_days(orders):
        pump(PACE_MS)
        for row in fetch_listing(
                api, rh.documents_url(account_number, edoc_type=rh.TRADE_CONFIRM,
                                      day=day), pump, "trade confirmations"):
            found[str(row.get("edoc_id"))] = row
    return list(found.values())


def download_document(api, url: object, stem: str, out_dir: Path) -> bool:
    """Write one document's PDF as `<stem>.pdf`. Its download call `url`
    is made only when it is the custodial download (§E). It answers a
    presigned S3 link, which is fetched without the bearer."""
    if not rh.is_document_download_url(url):
        log.debug("document: no custodial download call")
        return False
    try:
        status, body = api.get_json(rh.json_download_url(url))
        link = rh.download_link(body) if status == 200 else None
        data = api.fetch_document(link) if link else None
    except rh.BearerEnded:
        raise
    except Exception as exc:
        # safe_error, never %r: a Playwright call log repeats the request
        # headers.
        log.debug("document failed: %s", debugcap.safe_error(exc))
        return False
    if not rh.is_pdf(data):
        log.debug("document: the answer is not a PDF")
        return False
    bronze.atomic_write_bytes(out_dir / f"{bronze.safe_stem(stem)}.pdf", data)
    return True


def download_documents(api, rows: list[dict], out_dir: Path, counts: dict,
                       pump, *, url_key: str, id_key: str) -> None:
    """Download the PDF of every listed row, counting each that came and
    each that did not. A row names its download call under `url_key`, and
    its file is `<date>_<id>.pdf`."""
    for row in rows:
        pump(PACE_MS)
        stem = f"{row.get('date') or 'undated'}_{row.get(id_key)}"
        if download_document(api, row.get(url_key), stem, out_dir):
            counts["documents"] += 1
        else:
            counts["documents_failed"] += 1


def fetch_account(api, account_number: str, acct_dir: Path, counts: dict,
                  *, documents: bool, pump) -> list[dict]:
    """One account's listings into `acct_dir`. Returns its orders. A
    listing that came back short is written nowhere and counted. The
    positions and the trade confirmations are found through the orders,
    so without the orders neither is written: an empty file would read as
    an account that holds nothing."""
    def step(name: str, fetch) -> object:
        pump(PACE_MS)
        try:
            out = fetch()
        except Short as exc:
            log.warning("%s %s", bronze.log_id(account_number), exc)
            counts["listings_failed"] += 1
            return None
        bronze.atomic_write_json(acct_dir / f"{name}.json", out)
        return out

    orders = step("orders", lambda: own_listing(
        api, rh.orders_url(account_number), account_number, pump, "orders"))
    if orders is not None:
        counts["orders"] += len(orders)
        positions = step("positions", lambda: fetch_positions(
            api, account_number, orders, pump))
        counts["positions"] += len(positions or [])
    dividends = step("dividends", lambda: own_listing(
        api, rh.dividends_url(account_number), account_number, pump,
        "dividends"))
    counts["dividends"] += len(dividends or [])
    step("performance", lambda: fetch_json(
        api, rh.performance_url(account_number), "the value series"))
    step("gift_history", lambda: fetch_feed(
        api, rh.gift_history_url(account_number), "the gift history"))
    if orders is None:
        return []

    pump(PACE_MS)
    try:
        docs = fetch_documents(api, account_number, orders, pump)
    except Short as exc:
        log.warning("%s documents: %s", bronze.log_id(account_number), exc)
        counts["listings_failed"] += 1
        return orders
    doc_dir = acct_dir / "documents"
    bronze.atomic_write_json(doc_dir / "listing.json", docs)
    if documents:
        download_documents(api, docs, doc_dir, counts, pump,
                           url_key="download_request_url", id_key="edoc_id")
    return orders


def fetch_statements(api, account_dirs: dict[str, Path], counts: dict, *,
                     documents: bool, pump) -> None:
    """The monthly statements (§E): one listing for the login, kept per
    account as `statements/listing.json`, and each statement's PDF beside
    it. Every account of the roster gets a listing, an empty one when it
    has no statement yet. A row of an account off the roster is left out.
    An answer without its list, one that names another page, or a row
    that names no account raises Short and writes nothing: such a row
    belongs to no listing, and a renamed key would empty them all."""
    body = fetch_json(api, rh.statements_url(), "statements")
    rows = rh.statement_rows(body)
    if rows is None:
        raise Short("statements: no statement list")
    if rh.names_next_page(body):
        raise Short("statements: names another page, which is not read")
    if any(not r.get("accountId") for r in rows):
        raise Short("statements: a row names no account")
    left_out = [r for r in rows if r.get("accountId") not in account_dirs]
    if left_out:
        log.info("statements: left out %d row(s) of another account",
                 len(left_out))
    for number, acct_dir in account_dirs.items():
        own = [r for r in rows if r.get("accountId") == number]
        counts["statements"] += len(own)
        out_dir = acct_dir / "statements"
        bronze.atomic_write_json(out_dir / "listing.json", own)
        if documents:
            download_documents(api, own, out_dir, counts, pump,
                               url_key="downloadRequestUrl", id_key="id")


def fetch_transfers(api, account_numbers: list[str], counts: dict,
                    pump) -> list[dict]:
    """The 530A accounts' transfers, each with its contribution detail
    (§D). Every transfer is kept. A transfer without a detail (HTTP 404)
    keeps None. A detail that failed otherwise keeps None too, and counts
    as a failed listing, so the run comes back short."""
    rows = fetch_listing(api, rh.transfers_url(), pump, "transfers")
    out = []
    for number in account_numbers:
        for row in rh.account_transfers(rows, number):
            pump(PACE_MS)
            detail = None
            if isinstance(row.get("id"), str):
                status, body = api.get_json(rh.contribution_url(row["id"]))
                if status == 200 and body is not None:
                    detail = body
                elif status != 404:
                    log.warning("%s contribution detail: HTTP %s",
                                bronze.log_id(number), status)
                    counts["listings_failed"] += 1
            out.append({"account_number": number, "transfer": row,
                        "contribution": detail})
    return out


def walk(api, bronze_dir: Path, *, documents: bool = True,
         dry_run: bool = False, pump=lambda ms: None) -> dict:
    """Fetch the 530A accounts into a fresh bronze run dir. --dry-run reads
    the account list only and stamps the manifest 'dry-run'. `pump` waits
    `ms` milliseconds while keeping the browser's event loop running."""
    slug = bronze.ts_slug()
    run = bronze.open_run(bronze_dir, slug, dry_run=dry_run,
                          dry_policy="stamp",
                          meta=build_manifest(created_at=slug, accounts=[],
                                              counts={}))
    run_dir = run.dir

    accounts = fetch_accounts(api)
    bronze.atomic_write_json(run_dir / "accounts.json", accounts)
    numbers = [a["account_number"] for a in accounts]
    log.info("roster: %d 530A account(s)", len(numbers))

    counts = {"orders": 0, "positions": 0, "dividends": 0, "transfers": 0,
              "statements": 0, "documents": 0, "documents_failed": 0,
              "listings_failed": 0}
    if dry_run:
        log.info("[dry-run] would fetch each account's history%s",
                 " + documents" if documents else "")
    else:
        orders: list[dict] = []
        account_dirs = {n: run_dir / bronze.safe_stem(n) for n in numbers}
        for number, acct_dir in account_dirs.items():
            orders += fetch_account(api, number, acct_dir, counts,
                                    documents=documents, pump=pump)
        pump(PACE_MS)
        try:
            fetch_statements(api, account_dirs, counts, documents=documents,
                             pump=pump)
        except Short as exc:
            log.warning("%s", exc)
            counts["listings_failed"] += 1
        ids = rh.instrument_ids(orders)
        for name, fetch in (
                ("transfers", lambda: fetch_transfers(api, numbers, counts,
                                                      pump)),
                ("instruments", lambda: fetch_listing(
                    api, rh.instruments_url(ids), pump, "instruments")
                    if ids else []),
                ("gifting", lambda: fetch_feed(api, rh.gifting_url(),
                                               "the gift feed"))):
            pump(PACE_MS)
            try:
                out = fetch()
            except Short as exc:
                log.warning("%s", exc)
                counts["listings_failed"] += 1
                continue
            bronze.atomic_write_json(run_dir / f"{name}.json", out)
            if name == "transfers":
                counts["transfers"] = len(out)

    run.finish(build_manifest(created_at=slug, accounts=numbers,
                              counts=counts))
    short = bool(counts["documents_failed"] or counts["listings_failed"])
    return {"run_dir": str(run_dir), "short": short, **counts}
