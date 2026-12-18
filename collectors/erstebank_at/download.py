#!/usr/bin/env python3
"""George bronze fetch — the REST walk over a signed-in session.

The sign-in and the fetch run in one browser lifetime (DESIGN.md §F): the
wrapper's `download` verb is `login.py --bronze-dir /data`, which reuses a
live session or signs in, then calls :func:`walk` here with a `login.Api`
(the browser context's `request` API plus the bearer). This module does no
DOM scraping.

Captured, into a UTC-stamped bronze run dir:

    <run>/
      run.json                       status manifest (in-progress → complete)
      accounts.json                  checking roster rows (§C)
      cards.json                     credit-card ids: card, shadow account,
                                     product (§G)
      history/<product>.json         transaction rows, newest first, with
                                     the paging facts (§C)
      statements/<account>/listing.json + <date>_<id>.pdf   (§E)
      invoices/<product>/listing.json + <date>_<billId>.pdf  (§G)
      raw/*.json                     the roster bodies as served

A product is a checking account (its id) or a credit card
(`<shadowAccountId>-<cardId>`).

Read-only (AGENTS.md): every call is a GET except the two document
downloads, whose POST body carries only the bearer.

A short run is a complete one that says so: a history not read to its end,
a listing that failed (written nowhere), a PDF that did not download, or a
roster row without the id or IBAN that keys it sets `short` in the
summary. A short roster fails the run, since gold reads every roster as the
whole one: an answer without its list, a page that is not the one asked
for, the page cap, fewer rows than it declares, or a card roster that
declares more than the one page read. A 401 or 403 ends the bearer
(`george.BearerEnded`) and stops the run.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from collectorkit import bronze, debugcap

import george_client as george

log = logging.getLogger("erstebank_at.download")

MAX_ROSTER_PAGES = 20
MAX_HISTORY_PAGES = 400                      # 400 * 50 = 20 000 rows
MAX_STATEMENT_PAGES = 20
# A statement renders on demand (§E): the download answers 422 ASYNCHRON
# until the file is ready, a few seconds later. Asked again this often,
# this far apart, as the SPA does when the button is pressed again.
RENDER_ATTEMPTS = 6
RENDER_WAIT_MS = 3000
# Statements still rendering after their attempts are asked for again once,
# after the rest of the run and this wait.
LATE_RETRY_WAIT_MS = 30_000


def build_manifest(*, created_at: str, accounts: list[str],
                   cards: list[str], counts: dict, since: date | None,
                   until: date | None) -> dict:
    """The run.json body; `bronze.Run` adds the status. `created_at` is the
    run's slug, the instant it opened. Product ids only — no balances or
    names."""
    return {
        "source": "erstebank_at",
        "created_at": created_at,
        "since": since.isoformat() if since else None,
        "until": until.isoformat() if until else None,
        "account_ids": accounts,
        "card_products": cards,
        "counts": counts,
    }


def fetch_roster(api, run_dir: Path) -> list[dict]:
    """Every checking-roster page, merged. The roster is the whole set of
    accounts a run covers, so a short one fails the run: a page without its
    `accounts` list, a page that is not the one asked for (the roster would
    repeat), the page cap, or fewer rows than the roster declares. A roster
    that declares no total is logged, since nothing then checks its
    count."""
    rows: list[dict] = []
    listed = 0
    declared = None
    for page in range(MAX_ROSTER_PAGES):
        status, body = api.get_json(george.accounts_url(page))
        if status != 200 or not isinstance(body, dict):
            raise RuntimeError(f"could not read the account roster page "
                               f"{page} (HTTP {status})")
        bronze.atomic_write_json(run_dir / "raw" / f"accounts-{page}.json",
                                 body)
        if not isinstance(body.get("accounts"), list):
            raise RuntimeError(f"the account roster page {page} holds no "
                               f"account list")
        if page and not george.page_number_is(body, page):
            raise RuntimeError(f"the account roster ignored page={page}; "
                               f"the roster is short")
        if page == 0:
            declared = george.roster_declared_total(body)
            if declared is None:
                log.warning("the account roster declares no total "
                            "(pageTotalSize); its row count goes unchecked")
        listed += len(body["accounts"])
        rows.extend(george.roster_accounts(body))
        if not george.page_has_more(body, page):
            break
    else:
        raise RuntimeError(f"the account roster passed {MAX_ROSTER_PAGES} "
                           f"pages; the roster is short")
    if declared is not None and listed != declared:
        raise RuntimeError(f"the account roster holds {listed} row(s) "
                           f"but declares {declared}")
    return rows


def fetch_cards(api, run_dir: Path) -> tuple[list[dict], int]:
    """The credit cards of the card roster, and the number of credit cards
    left out for want of the ids that key them. The roster is read as one
    page, so an answer that declares more pages, or a total above the rows
    it holds, fails the run, as does one without its `cards` list."""
    status, body = api.get_json(george.cards_url())
    if status != 200 or not isinstance(body, dict):
        raise RuntimeError(f"could not read the card roster (HTTP {status})")
    bronze.atomic_write_json(run_dir / "raw" / "cards.json", body)
    rows = body.get("cards")
    if not isinstance(rows, list):
        raise RuntimeError("the card roster holds no card list")
    if george.page_has_more(body, 0):
        raise RuntimeError(f"the card roster declares {body['pageCount']} "
                           f"pages but is read as one; the roster is short")
    declared = george.roster_declared_total(body)
    if declared is not None and declared > len(rows):
        raise RuntimeError(f"the card roster holds {len(rows)} row(s) but "
                           f"declares {declared}")
    return george.credit_cards(body), george.unkeyed_credit_cards(body)


def fetch_history(api, product_id: str, since: date | None) -> dict | None:
    """Page a product's history, newest first, until the last page or a
    page that reaches before `since`. `complete` is true only then: a
    failed later page or the page cap leave the oldest part of the window
    unread, and the run counts as short. A page without its `collection`
    list fails as a failed request does, and so does a later page whose
    every row an earlier page held: a server that ignored `page`. An empty
    list ends the history.

    A history that ends before `since` is held against `totalElements`,
    the size of the whole history: it is complete when it holds that many
    rows, or when no total is stated. A walk that reaches before `since`
    stops short of the total by design. Returns None if the first page
    fails."""
    rows: list[dict] = []
    seen: set = set()
    complete = False
    total = None
    for page in range(MAX_HISTORY_PAGES):
        status, body = api.get_json(george.transactions_url(product_id, page))
        if status != 200 or not isinstance(body, dict):
            failure = f"HTTP {status}"
        elif not isinstance(body.get("collection"), list):
            failure = "no transaction list"
        else:
            failure = None
        if failure:
            if page == 0:
                return None
            log.warning("history %s page %d: %s (stopping)",
                        bronze.log_id(product_id), page, failure)
            break
        if total is None:
            total = body.get("totalElements")
        page_rows = george.history_rows(body)
        ids = {r.get("id") for r in page_rows}
        if page and page_rows and None not in ids and ids <= seen:
            log.warning("history %s page %d: repeats an earlier page "
                        "(stopping)", bronze.log_id(product_id), page)
            break
        seen |= ids
        rows.extend(page_rows)
        oldest = george.oldest_booking(page_rows)
        if since is not None and oldest is not None and oldest < since:
            complete = True
            break
        if not page_rows or not george.history_has_more(body, page):
            stated = isinstance(total, int) and not isinstance(total, bool)
            complete = not stated or len(rows) >= total
            if not complete:
                log.warning("history %s: ended at %d of the %d rows it "
                            "states", bronze.log_id(product_id), len(rows),
                            total)
            break
    else:
        log.warning("history %s: stopped at the %d-page cap",
                    bronze.log_id(product_id), MAX_HISTORY_PAGES)
    return {"product_id": product_id,
            "since": since.isoformat() if since else None,
            "complete": complete,
            "total_elements": total,
            "transactions": rows}


RENDERING = "rendering"


def download_document(api, url: str, pump) -> bytes | str | None:
    """POST a document download and return its bytes, `RENDERING` while
    the server still renders it, or None on any other answer. A `422
    ASYNCHRON` answer is the rendering one (§E): the same call is repeated
    after a short wait, a bounded number of times."""
    for attempt in range(RENDER_ATTEMPTS):
        try:
            status, body, error = api.post_token_form(url)
        except george.BearerEnded:
            raise
        except Exception as exc:
            # safe_error, never %r: a Playwright call log repeats the
            # request headers, the bearer included.
            log.debug("document failed: %s", debugcap.safe_error(exc))
            return None
        if 200 <= status < 300 and body:
            if george.is_pdf(body):
                return body
            log.debug("document: the body is not a PDF")
            return None
        if not george.is_render_pending(status, error):
            log.debug("document: HTTP %s", status)
            return None
        if attempt + 1 < RENDER_ATTEMPTS:
            pump(RENDER_WAIT_MS)
    return RENDERING


@dataclass(frozen=True)
class Document:
    """One PDF to fetch: where from, where to, and which count it adds to."""
    url: str
    path: Path
    kind: str                                # 'statements' / 'card_statements'


def _doc_path(out_dir: Path, day, key: str) -> Path:
    stamp = day.isoformat() if isinstance(day, date) else "undated"
    return out_dir / (bronze.safe_stem(f"{stamp}_{key}") + ".pdf")


def statement_documents(api, account_id: str, out_dir: Path,
                        since: date | None) -> list[Document] | None:
    """Write a checking account's statement listing and return the PDFs in
    the window. A listing that failed on any page is written nowhere, since
    a partial one would read as the whole archive; None says so."""
    listing: list[dict] = []
    for page in range(MAX_STATEMENT_PAGES):
        status, body = api.get_json(george.statements_url(account_id, page))
        if status != 200 or not isinstance(body, dict):
            log.warning("statements %s page %d: HTTP %s",
                        bronze.log_id(account_id), page, status)
            return None
        if page and not george.page_number_is(body, page):
            log.warning("statements %s: page %d ignored the page asked for",
                        bronze.log_id(account_id), page)
            return None
        rows = george.statement_rows(body)
        if rows is None:
            log.warning("statements %s page %d: no statement list",
                        bronze.log_id(account_id), page)
            return None
        listing.extend(rows)
        if not george.page_has_more(body, page):
            break
    else:
        log.warning("statements %s: stopped at the %d-page cap",
                    bronze.log_id(account_id), MAX_STATEMENT_PAGES)
        return None
    bronze.atomic_write_json(out_dir / "listing.json", listing)
    return [Document(
        george.statement_download_url(account_id, str(row["id"])),
        _doc_path(out_dir, george.iso_day(row.get("statementDate")),
                  str(row["id"])),
        "statements")
        for row in listing
        if row.get("id") and george.statement_in_window(row, since)]


def invoice_documents(api, card: dict, out_dir: Path,
                      since: date | None) -> list[Document] | None:
    """Write a credit card's statement listing and return the PDFs in the
    window, or None, writing nothing, when the listing failed."""
    status, body = api.get_json(george.invoices_url(card["product_id"]))
    if status != 200 or not isinstance(body, list):
        log.warning("card statements %s: HTTP %s",
                    bronze.log_id(card["product_id"]), status)
        return None
    listing = george.invoice_rows(body)
    bronze.atomic_write_json(out_dir / "listing.json", listing)
    return [Document(
        george.invoice_pdf_url(card["card_id"], str(row["billId"])),
        _doc_path(out_dir, george.iso_day(row.get("billingDate")),
                  str(row["billId"])),
        "card_statements")
        for row in listing
        if row.get("billId") and george.invoice_in_window(row, since)]


def download_documents(api, docs: list[Document], counts: dict,
                       pump) -> None:
    """Download `docs`, adding to `counts`. A statement still rendering
    after its attempts is asked for once more at the end, after
    `LATE_RETRY_WAIT_MS`: a statement never downloaded before can take
    longer to render than the attempts span (§E)."""
    rendering: list[Document] = []
    failed = 0
    for doc in docs:
        data = download_document(api, doc.url, pump)
        if data == RENDERING:
            rendering.append(doc)
        elif data is None:
            failed += 1
        else:
            bronze.atomic_write_bytes(doc.path, data)
            counts[doc.kind] += 1
    if rendering:
        log.info("%d statement(s) still rendering — asking again in %ds",
                 len(rendering), LATE_RETRY_WAIT_MS // 1000)
        pump(LATE_RETRY_WAIT_MS)
        for doc in rendering:
            data = download_document(api, doc.url, pump)
            if isinstance(data, bytes):
                bronze.atomic_write_bytes(doc.path, data)
                counts[doc.kind] += 1
            else:
                failed += 1
    if failed:
        log.warning("%d statement PDF(s) could not be downloaded; the next "
                    "run asks again", failed)
    counts["documents_failed"] = failed


def walk(api, bronze_dir: Path, *, since: date | None = None,
         until: date | None = None, documents: bool = True,
         dry_run: bool = False, pump=lambda ms: None) -> dict:
    """Fetch the checking accounts and credit cards into a fresh bronze run
    dir, each history read back to `since` (`--lookback`). `until` is
    recorded in the manifest. --dry-run reads the rosters only and stamps
    the manifest 'dry-run'. `pump` waits `ms` milliseconds while keeping
    the browser's event loop running."""
    slug = bronze.ts_slug()
    run = bronze.open_run(bronze_dir, slug, dry_run=dry_run,
                          dry_policy="stamp",
                          meta=build_manifest(created_at=slug, accounts=[],
                                              cards=[], counts={},
                                              since=since, until=until))
    run_dir = run.dir

    accounts = fetch_roster(api, run_dir)
    bronze.atomic_write_json(run_dir / "accounts.json", accounts)
    cards, unkeyed = fetch_cards(api, run_dir)
    bronze.atomic_write_json(run_dir / "cards.json", cards)
    account_ids = [str(a["id"]) for a in accounts if a.get("id")]
    card_products = [c["product_id"] for c in cards]
    log.info("roster: %d checking account(s), %d credit card(s)",
             len(account_ids), len(cards))
    # A row without the ids that key it is neither read nor loaded, and
    # gold reads the roster as the whole one: its account would read as
    # ended.
    unkeyed += sum(1 for a in accounts
                   if not (a.get("id") and george.account_iban(a)))
    if unkeyed:
        log.warning("%d roster row(s) without the id or IBAN that keys "
                    "them; they are not loaded", unkeyed)

    counts = {"transactions": 0, "statements": 0, "card_statements": 0,
              "documents_failed": 0, "incomplete_histories": 0,
              "listings_failed": 0, "unkeyed_rows": unkeyed}
    if dry_run:
        log.info("[dry-run] would fetch history%s for each product",
                 " + statements" if documents else "")
    else:
        products = ([(a, "account") for a in account_ids]
                    + [(c, "card") for c in card_products])
        for product_id, kind in products:
            history = fetch_history(api, product_id, since)
            if history is None:
                log.warning("history %s: fetch failed",
                            bronze.log_id(product_id))
                counts["incomplete_histories"] += 1
                continue
            history["kind"] = kind
            bronze.atomic_write_json(
                run_dir / "history" / f"{bronze.safe_stem(product_id)}.json",
                history)
            counts["transactions"] += len(history["transactions"])
            if not history["complete"]:
                counts["incomplete_histories"] += 1
            log.info("  %s %s: %d transaction(s)", kind,
                     bronze.log_id(product_id), len(history["transactions"]))
        docs: list[Document] = []
        listed = ([statement_documents(
            api, account_id,
            run_dir / "statements" / bronze.safe_stem(account_id), since)
            for account_id in account_ids]
            + [invoice_documents(
                api, card,
                run_dir / "invoices" / bronze.safe_stem(card["product_id"]),
                since) for card in cards])
        for found in listed:
            if found is None:
                counts["listings_failed"] += 1
            else:
                docs += found
        if documents:
            download_documents(api, docs, counts, pump)

    run.finish(build_manifest(created_at=slug, accounts=account_ids,
                              cards=card_products, counts=counts,
                              since=since, until=until))
    log.info("download %s: %s",
             bronze.DRY_RUN if dry_run else bronze.COMPLETE_STATUS, counts)
    short = bool(counts["incomplete_histories"] or counts["documents_failed"]
                 or counts["listings_failed"] or counts["unkeyed_rows"])
    return {"run_dir": str(run_dir), "short": short, **counts}
