#!/usr/bin/env python3
"""
viac bronze scrape (pure httpx, no browser).

Reads the session-state file produced by login.py, walks the
VIAC REST API, and writes a timestamped bronze dump to disk.

Bronze layout (mirrors the sibling toolkits):

    <bronze-dir>/<UTC-ts>/
    ├── run.json                          manifest
    ├── customer.json                     customer profile
    ├── wealth/
    │   ├── portfolio-inventory.json      list of all portfolios (p3a + pvb + inv)
    │   ├── summary.json                  daily NAV time series
    │   └── allocation.json               overall allocation
    ├── positions/<portfolio-num>/
    │   ├── strategy.json                 strategy / target weights
    │   ├── assets.json                   current holdings (per fund)
    │   └── fees.json                     fee config
    ├── transactions/all.json             every transaction across portfolios
    └── documents/
        ├── index.json                    document catalog (one entry per document)
        └── <docid>.pdf                   PDF binaries (see gating below)

PDF gating (in order):
  - DATE gate: doc `timestamp` must fall in the run's window. The
    shared --lookback contract names its start and runs to today,
    defaulting to the last 90 days; --lookback all lifts it to ~30y.
    Docs with a missing/unparseable timestamp are kept (better to
    over-fetch than silently lose data the source didn't time-stamp).
  - TYPE gate, applied to in-window docs:
    * Non-TRANSACTION docs (statements, Bescheinigungen, contracts,
      investment profile, …) always download.
    * SECURITY_FUSION PDFs always download — the JSON transaction
      record carries `amountInChf: 0`; the old→new ISIN mapping is
      ONLY in the PDF.
    * Other TRANSACTION docs (TRADE_REPORT, FEE_CHARGE, INTEREST,
      DIVIDEND, DIVIDEND_CANCELLATION) downloaded by default (the
      bulk of the archive); `--no-transaction-documents` skips them.

Transactions are written FULL to bronze (the REST envelope is one
small JSON; keeping it complete preserves bronze faithfulness). The
window is recorded in run.json's `windows` block so the silver
loader can re-apply it without taking its own CLI args.

`--dry-run` walks every URL (verifying the session and enumerating
the export surfaces) and logs the plan, but persists NOTHING under
`--bronze-dir`: no run dir, no manifest, no JSON, no PDFs. It leaves no
bronze dump for load/prune to see — useful for checking that the
endpoints still answer without touching bronze.

PDF fetches are download-avoidant via the shared
`collectorkit.docdedup` engine, keyed by document number and chosen
per document class so the fetch-avoidance never serves a stale figure:
  - PARSED / restatement-prone documents — the `INVESTMENT_REPORTING`
    period-end statements load.py parses for historical holdings, every
    `TAX` document (the Pillar-3a `Bescheinigung` certificates), and the
    data-bearing `SECURITY_FUSION` PDF (its old→new ISIN map lives only in
    the PDF) — are ALWAYS fetched and content-compared against the
    prior copy: a byte-identical one is hardlinked (disk reclaimed), a
    changed one keeps its fresh bytes, so a re-issued/corrected statement
    is never missed;
  - executed-once, immutable, unparsed documents (contracts, investment
    profiles, credit notes, communications, and the per-event transaction
    receipts) are HARDLINKED from a prior complete run when the document
    number matches, and the fetch is skipped — the fetch-avoidance win at
    zero silver-correctness risk (any hardlink error falls through to a
    real fetch, so a document degrades to a fetch, never to a miss);
  - any unrecognized document type is fetch-verified too (the safe
    default).
Every run dir stays self-contained (a hardlink is a real in-run file),
so load.py needs no cross-run fallback. --documents-force bypasses the
download-avoidance index entirely.

Read-only — see AGENTS.md §1. Never invokes a write-state endpoint.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

import httpx

from collectorkit import bronze, cli, debugcap, docdedup, parse
from collectorkit.session import SESSION_REFUSED
from viac_client import BASE_URL, ViacClient

log = logging.getLogger("viac.download")

# Stands in for callers with no run dir to write into — the dry-run walk,
# which persists nothing. A disabled trace swallows every record(), so the
# request path needs no None-guard.
_NO_TRACE = debugcap.HttpTrace(None, log=log, enabled=False)

DEFAULT_STATE_PATH = Path("/secrets/viac-state.json")
DEFAULT_BRONZE_DIR = Path("/data")

# Build-bound endpoint version suffixes. The SPA appends these
# (e.g. `customer/current/7-5`); the digits are bundle-build-
# bound and appear stable per VIAC deploy. If any endpoint
# starts 404-ing, capture a fresh login flow against the SPA to
# discover the new suffixes (see DESIGN.md §2.2).
ENDPOINT_SUFFIXES = {
    "customer/current": "7-5",
    "document": "7-0",
}
PORTFOLIO_FEES_SUFFIX = "70"  # /p3a/portfolio/<num>/fees-<this>

# Document types that always get downloaded regardless of the
# --no-transaction-documents opt-out (PDF content not derivable
# from the JSON API).
ALWAYS_DOWNLOAD_TX_SUBTYPES = frozenset({"SECURITY_FUSION"})


# --- document (type, subType) → docdedup class (link vs fetch-verify) ------
#
# VIAC's document index carries a (type, subType) taxonomy (see
# migrations/0001_initial.sql):
#   TRANSACTION      TRADE_REPORT, FEE_CHARGE, INTEREST, DIVIDEND,
#                    DIVIDEND_CANCELLATION, SECURITY_FUSION
#   CONTRACT         PROVISION_CONTRACT, INVESTMENT_PROFILE
#   REPORT           INVESTMENT_REPORTING, MANUAL_INVESTMENT_REPORTING
#   TAX              TAX_REPORT (Pillar-3a Bescheinigungen)
#   ACCOUNT_MOVEMENT CONTRIBUTION_CREDIT_NOTE
#   COMMUNICATION    GENERIC_COMMUNICATION
# docdedup's fetch-avoidance mode is a property of the document CLASS, and
# fetch-verify is the safe default: only classes that are immutable-under-
# their-docid AND never parsed for a silver figure are opted into link-mode.

# fetch-verify (always re-read + content-compare): parsed / restatement-
# prone documents. The REPORT statements are parsed by load.py's
# load_historical_reports_phase (pdf_parsers) for historical holdings and
# can be re-issued under a stable documentNumber, so link-mode would risk
# feeding a superseded figure into the positions replay — a correctness bug.
_REPORT_SUBTYPES = frozenset({
    "INVESTMENT_REPORTING",
    "MANUAL_INVESTMENT_REPORTING",
})
# The SECURITY_FUSION PDF is data-bearing — its old→new ISIN fusion map is
# the ONLY copy (the JSON tx carries amountInChf:0) — so it is
# fetch-verified, never linked. Aliased to
# the gate's always-download set on purpose: a TRANSACTION subtype worth
# fetching because its data lives only in the PDF is by that same token one
# to fetch-verify, not to trust a link for.
_FUSION_SUBTYPES = ALWAYS_DOWNLOAD_TX_SUBTYPES

# link (fetch-avoidance): executed-once, immutable-under-docid, NOT parsed
# for any silver figure — an explicit allow-list, never a default. The
# per-event TRANSACTION receipts document a single settled event and are
# recorded in silver only by sha256 + (type, subType) metadata (DESIGN.md
# §8), so a prior identical copy is safe to hardlink in.
_LINK_SUBTYPES = frozenset({
    # CONTRACT
    "PROVISION_CONTRACT", "INVESTMENT_PROFILE",
    # ACCOUNT_MOVEMENT
    "CONTRIBUTION_CREDIT_NOTE",
    # COMMUNICATION
    "GENERIC_COMMUNICATION",
    # per-event TRANSACTION receipts (SECURITY_FUSION handled above)
    "TRADE_REPORT", "FEE_CHARGE", "INTEREST", "DIVIDEND",
    "DIVIDEND_CANCELLATION",
})


def _document_class(doc: dict) -> str | None:
    """Map a VIAC document-index entry to a docdedup class (mode selection).

    Parsed / restatement-prone documents resolve to fetch-verify: every
    ``TAX`` document (the Pillar-3a ``Bescheinigung`` certificates) is
    ``tax``, and the parsed ``REPORT`` statements plus the data-bearing
    ``SECURITY_FUSION`` PDF are ``mutable`` — both fetch-verify-dedup, so a
    re-issue under a stable documentNumber is caught rather than served
    stale. The executed-once, immutable, unparsed documents
    (``_LINK_SUBTYPES``) are ``immutable`` → link-mode. Anything else is
    left unclassified → the engine fetch-verifies it (the safe default).
    The safe classes trigger on ``type`` as well as ``subType`` so a
    not-yet-cataloged tax/report subtype still fetch-verifies.
    """
    return (
        docdedup.classify(doc.get("type"),
                          ((docdedup.CLASS_TAX, {"TAX"}),
                           (docdedup.CLASS_MUTABLE, {"REPORT"})))
        or docdedup.classify(doc.get("subType"),
                             ((docdedup.CLASS_MUTABLE,
                               _REPORT_SUBTYPES | _FUSION_SUBTYPES),
                              (docdedup.CLASS_IMMUTABLE, _LINK_SUBTYPES))))


def extract_viac(run_dir, manifest):
    """docdedup extract hook (disk-driven): recover each prior run's document
    identities from its ``documents/<docid>.pdf`` files. Key = ``(docid,)``,
    the ``documentNumber`` the file is named after — collision-free, so the
    same logical document lands at the same path every run. No reliable
    pre-fetch issue date drives a freshness window here, so ``doc_date`` is
    None. Enumerating on-disk files means a key counts only while its blob
    still exists, so a pruned bronze self-heals. ``index.json`` and any
    non-PDF stray under ``documents/`` are ignored."""
    docs_root = run_dir / "documents"
    if not docs_root.is_dir():
        return
    for f in docs_root.iterdir():
        if f.is_file() and not f.is_symlink() and f.suffix == ".pdf":
            yield docdedup.DocRef(key=(f.stem,), doc_date=None,
                                  relpath=str(f.relative_to(run_dir)))


# The run.json documents audit block (shared docdedup counters). `skipped`
# (a doc the should_download_pdf gate declined, or a dry-run) and `total` are
# set by the walk itself, not by a docdedup outcome, so `skipped` is a viac
# extra bucket alongside the standard ones.
def _empty_doc_counts() -> dict:
    return docdedup.empty_audit("skipped")


# Transient httpx errors worth retrying. VIAC can drop an HTTP/2
# stream during a full-archive run with the
# h2 "ConnectionTerminated" diagnostic — that surfaces in httpx
# as RemoteProtocolError. Network blips during the same run could
# also trip TimeoutException or NetworkError; treat them all the
# same.
RETRYABLE_HTTPX_ERRORS = (
    httpx.RemoteProtocolError,
    httpx.NetworkError,
    httpx.TimeoutException,
)


def with_retry(
    fn,
    *,
    label: str,
    max_attempts: int = 3,
    base_delay: float = 1.0,
):
    """Call `fn()` with simple exponential backoff on transient
    httpx-level errors. Non-transient errors (4xx via
    raise_for_status, programming bugs, etc.) propagate
    immediately."""
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except RETRYABLE_HTTPX_ERRORS as e:
            if attempt == max_attempts:
                log.warning(
                    "%s: %s after %d attempts; giving up",
                    label, type(e).__name__, attempt)
                raise
            delay = base_delay * (2 ** (attempt - 1))
            log.warning(
                "%s: transient %s (attempt %d/%d): %s; retry in %.1fs",
                label, type(e).__name__, attempt, max_attempts, e, delay)
            time.sleep(delay)


# A portfolio number in an endpoint's path. It embeds the customer id.
_PORTFOLIO_IN_PATH = re.compile(r"(?<=/portfolio/)\d[\d.]*")


def _log_path(path: str) -> str:
    """`path` for the log, with its portfolio number masked. The manifest's
    `endpoints` list keeps it whole."""
    return _PORTFOLIO_IN_PATH.sub(lambda m: bronze.log_id(m.group()), path)


def _traced_get(client: ViacClient, path: str,
                trace: debugcap.HttpTrace) -> httpx.Response:
    """One `client.get(path)`, with the exchange recorded.

    Called from inside `with_retry`'s loop rather than around it, so a
    retried attempt lands its own line instead of vanishing behind the try
    that eventually worked. The URL is resolved the same way the client
    resolves it (base + path); redacting it is debugcap's job."""
    url = BASE_URL + path
    t0 = time.monotonic()
    try:
        resp = client.get(path)
    except httpx.HTTPError as e:
        # No status: nothing came back to carry one.
        trace.record("GET", url, elapsed_ms=(time.monotonic() - t0) * 1000,
                     error=f"{type(e).__name__}: {e}")
        raise
    trace.record("GET", url, status=resp.status_code,
                 elapsed_ms=(time.monotonic() - t0) * 1000,
                 bytes_=len(resp.content), headers=resp.headers)
    return resp


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--state-path", default=DEFAULT_STATE_PATH, type=Path,
        help=f"Session-state JSON from login.py. Default: {DEFAULT_STATE_PATH}.",
    )
    p.add_argument(
        "--bronze-dir", default=DEFAULT_BRONZE_DIR, type=Path,
        help=(f"Bronze tree root. Each run lands under "
              f"<bronze-dir>/<UTC-ts>/. Default: {DEFAULT_BRONZE_DIR}."),
    )
    p.add_argument(
        "--no-transaction-documents", dest="with_transaction_documents",
        action="store_false",
        help=("Skip the per-event TRANSACTION PDFs (TRADE_REPORT, "
              "FEE_CHARGE, INTEREST, DIVIDEND, DIVIDEND_CANCELLATION; "
              "the bulk of the archive). These are downloaded by DEFAULT; "
              "pass this to "
              "skip them. This is the narrower per-event-receipt opt-out — "
              "distinct from the always-on document center. SECURITY_FUSION "
              "is downloaded regardless of this flag."),
    )
    p.add_argument(
        "--documents-force", action="store_true",
        help=("Bypass the document download-avoidance index: fetch every "
              "in-gate PDF even when a byte-identical copy exists in a prior "
              "bronze run (no hardlink reuse). Use to re-establish ground "
              "truth or as a first-run confidence check (run once with, once "
              "without, diff silver under `load --force`)."),
    )
    # Shared date-window contract. VIAC's REST endpoints don't take
    # a date filter (the transactions and documents-index calls
    # always return the full history), so the windows apply
    # client-side: documents are filtered AT FETCH (skip the PDF
    # binaries whose `timestamp` falls outside the window) and
    # transactions are written full to bronze then filtered AT
    # SILVER-LOAD (the JSON envelope is small; keeping it complete
    # preserves bronze faithfulness and lets the loader re-derive any
    # window without a re-download). The window is persisted into
    # run.json's `windows` block so the loader doesn't need its own CLI
    # args.
    cli.add_standard_args(p, verb="download")
    p.add_argument(
        "--dry-run", action="store_true",
        help=("Walk the REST API (verify the session, enumerate the "
              "surfaces, log the plan) but persist NOTHING under "
              "--bronze-dir — no run dir, manifest, JSON, or PDFs. "
              "Useful for checking that the endpoints still answer "
              "without touching bronze."),
    )
    p.add_argument(
        "--debug", action="store_true",
        help=("Capture debug artifacts into the bronze run dir (default "
              "off): an HTTP trace at <run>/screenshots/http-trace.jsonl, "
              "one line per VIAC request with its status, timing, size and "
              "rate-limit headers — including every transient retry, which "
              "the saved bodies beside it do not record. Bodies are not "
              "duplicated and no credential is written. `prune` reclaims "
              "the trace; `load` never reads it. A --dry-run persists no "
              "run dir, so it captures nothing. (Use -v/--verbose for "
              "DEBUG logging to stderr.)"),
    )
    return p.parse_args(argv)


def fetch_json(client: ViacClient, path: str, dest_file: Path,
               *, persist: bool = True,
               trace: debugcap.HttpTrace = _NO_TRACE) -> dict | list:
    """GET `path` (with retry on transient errors), save the
    response body to `dest_file`, return the parsed JSON.
    Raises on non-2xx.

    With `persist=False` (the dry-run walk) the GET + status check +
    parse still run — that's the point of a dry-run: verify the session
    and enumerate the export surfaces — but nothing is written to disk
    (no `dest_file`, no parent dir), so the bronze root stays untouched.

    `trace` records inside the retried closure, so each ATTEMPT lands a
    line: a dropped HTTP/2 stream that was retried into a success is the
    shape of the exchange --debug exists to show, and tracing only the
    attempt that finally worked would hide it."""
    shown = _log_path(path)
    log.debug("GET %s", shown)
    resp = with_retry(lambda: _traced_get(client, path, trace),
                      label=f"GET {shown}")
    if resp.status_code != 200:
        raise RuntimeError(
            f"GET {shown}: HTTP {resp.status_code} (expected 200) — "
            f"if a /N-N suffix changed, re-discover from a fresh "
            f"login capture (see DESIGN.md §2.2).")
    if persist:
        dest_file.parent.mkdir(parents=True, exist_ok=True)
        dest_file.write_bytes(resp.content)
    return resp.json()


def _doc_date(doc: dict) -> date | None:
    """Extract a YYYY-MM-DD date from a doc-index entry's `timestamp`.
    Returns None if the field is missing or unparseable — callers
    treat "unknown date" as "in window", so a document the source
    didn't time-stamp is never silently dropped.

    VIAC's timestamps come back as `YYYY-MM-DDTHH:MM:SS.ffffff` with
    no timezone suffix; only the date portion matters, so the first
    10 chars are enough."""
    return parse.iso_date(doc.get("timestamp"))


def should_download_pdf(doc: dict, with_tx: bool,
                        since: date, until: date) -> bool:
    """True if this document should be downloaded under the gate."""
    # Date gate first: drop anything outside [since, until]
    # regardless of type. Docs with no/unparseable timestamp are kept
    # — over-fetching beats silently losing a document the source
    # didn't time-stamp.
    d = _doc_date(doc)
    if d is not None and (d < since or d > until):
        return False
    if doc.get("type") != "TRANSACTION":
        return True  # non-tx: statements, Bescheinigungen, etc.
    if doc.get("subType") in ALWAYS_DOWNLOAD_TX_SUBTYPES:
        return True  # SECURITY_FUSION: critical, JSON has no ISIN map
    return with_tx


def fetch_pdf(client: ViacClient, doc: dict, docid: str, target: Path,
              skip: docdedup.SkipSet, *, force: bool = False,
              trace: debugcap.HttpTrace = _NO_TRACE) -> str:
    """Fetch a document PDF into `target`, routing the download-avoidance
    decision through the shared `collectorkit.docdedup` engine by the
    document's class (`_document_class`): the immutable, unparsed documents
    are hardlinked from a prior identical copy (fetch avoided), while the
    parsed / tax / fusion documents are always fetched and content-compared
    so a re-issue is never served stale. Any hardlink error falls through to
    a real fetch (degrade to a fetch, never to a miss). Returns a docdedup
    outcome code (LINKED / FETCHED / VERIFIED / CHANGED / FETCH_FAILED).

    A hardlinked document makes no request, so it leaves no trace line —
    the trace records the exchanges, and an avoided fetch is not one. The
    run.json documents audit is what accounts for those."""
    path = f"/files/document/{docid}"
    url = BASE_URL + path
    # A document the index states as another type is kept as it comes.
    expects_pdf = "pdf" in (doc.get("mimeType") or "application/pdf").lower()

    def _stream_to_disk() -> int:
        # Each attempt streams into a temp file beside the target, which
        # becomes the target only once the whole body is in and, where the
        # index states a PDF, it opens as one. A stream that dies midway,
        # or a page in place of the PDF, leaves no file. A retry restarts
        # from scratch (VIAC's CDN shows no range-resume support, and PDFs
        # are small enough that re-fetching is cheap).
        part = target.with_name(target.name + ".part")
        n = 0
        t0 = time.monotonic()
        try:
            with client.stream("GET", path) as resp:
                if resp.status_code != 200:
                    resp.read()
                    trace.record("GET", url, status=resp.status_code,
                                 elapsed_ms=(time.monotonic() - t0) * 1000,
                                 headers=resp.headers)
                    raise RuntimeError(
                        f"GET {path}: HTTP {resp.status_code} (expected 200)")
                with part.open("wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        fh.write(chunk)
                        n += len(chunk)
                trace.record("GET", url, status=resp.status_code,
                             elapsed_ms=(time.monotonic() - t0) * 1000,
                             bytes_=n, headers=resp.headers)
            if expects_pdf and not docdedup.is_pdf(part):
                raise RuntimeError(f"GET {path}: the answer is not a PDF")
            os.replace(part, target)
        except httpx.HTTPError as e:
            # A stream that died mid-body — the case the retry above exists
            # for, and the one a byte count alone cannot explain.
            trace.record("GET", url, elapsed_ms=(time.monotonic() - t0) * 1000,
                         error=f"{type(e).__name__}: {e}")
            raise
        finally:
            part.unlink(missing_ok=True)
        return n

    def _fetch() -> Path:
        # docdedup's fetch closure: stream the blob to `target` (with the
        # transient-error retry) and return its path. A non-transient error
        # (non-200, an answer that is no PDF, exhausted retries) propagates
        # to the walk, which tallies it as a document error.
        target.parent.mkdir(parents=True, exist_ok=True)
        log.debug("GET %s", path)
        with_retry(_stream_to_disk, label=f"GET {path}")
        return target

    return docdedup.process(
        skip, key=(docid,), doc_class=_document_class(doc),
        target_dir=target.parent, stem=docid,
        fetch=_fetch, force=force, usable=docdedup.is_pdf)


def walk(client: ViacClient, dest_root: Path, *,
         with_tx_docs: bool, dry_run: bool, documents_force: bool = False,
         debug: bool = False,
         since: date, until: date) -> tuple[bronze.Run, dict]:
    """Run the full bronze fetch. Returns the run and its manifest, which
    the caller finishes.

    The window [since, until] is recorded into run.json's `windows`
    block so the silver loader can re-apply it at insert time
    without taking its own CLI args. Per the fetch/load split:
    document PDFs are filtered AT FETCH (PDF binaries are big; don't
    download what load won't insert), but transactions are written
    full and filtered AT LOAD (the REST envelope is one small JSON;
    keeping it complete preserves bronze faithfulness).

    In-gate document PDFs run through the `collectorkit.docdedup`
    download-avoidance engine (link the immutable/unparsed docs, fetch-verify
    the parsed/tax/fusion ones); `documents_force` bypasses that index.

    `debug` gates the HTTP trace. A dry-run persists no run dir, so there
    is nowhere for a capture to land: the trace is built on None, which
    makes it an explicit no-op rather than a write against a directory
    that was never created."""
    ts = bronze.ts_slug()
    bronze_dir = dest_root / ts
    manifest: dict = {
        "timestamp": ts,
        "dry_run": dry_run,
        "with_transaction_documents": with_tx_docs,
        "windows": {
            "since": since.isoformat(),
            "until": until.isoformat(),
        },
        "endpoints": [],
        "portfolios": [],
        "documents": _empty_doc_counts(),
    }
    # Create the run dir with an "in-progress" manifest up front; main()
    # overwrites it with the terminal status once the walk returns. A
    # crash mid-walk leaves status="in-progress", which load skips (only
    # "complete" and statusless dumps load) and prune reclaims once
    # quiescent. Keying on the status rather than on run.json's mere
    # presence is what makes a partial manifest write legible.
    #
    # Export-nothing dry-run (root AGENTS.md §2): still walk every
    # endpoint (verify the session, enumerate the surfaces, log the
    # plan) but persist nothing under --bronze-dir — no run dir, no
    # in-progress marker, no JSON. A dry-run therefore leaves NO
    # bronze dump for load/prune to pick up.
    run = bronze.open_run(dest_root, ts, dry_run=dry_run, meta=manifest,
                          exist_ok=False)
    if dry_run:
        log.info("dry-run: walking endpoints, nothing written to bronze")
    else:
        log.info("bronze: %s", bronze_dir)

    # One trace for the whole walk; see the docstring on the dry-run case.
    trace = debugcap.HttpTrace(None if dry_run else bronze_dir, log=log,
                               enabled=debug)

    def get(path: str, rel: str) -> dict | list:
        manifest["endpoints"].append(path)
        return fetch_json(client, path, bronze_dir / rel, persist=not dry_run,
                          trace=trace)

    # Customer.
    get(f"/rest/web/customer/current/{ENDPOINT_SUFFIXES['customer/current']}",
        "customer.json")

    # Wealth-level.
    inventory = get("/rest/web/wealth/portfolio-inventory",
                    "wealth/portfolio-inventory.json")
    get("/rest/web/wealth/summary", "wealth/summary.json")
    get("/rest/web/wealth/allocation", "wealth/allocation.json")

    # Per-portfolio (Pillar-3a only; the Pillar-2 vested-benefits
    # surface is unmapped, DESIGN.md §9 Known limits).
    # A customer without a Pillar-3a portfolio may have no `p3a` list, as
    # load reads it. An answer of another shape fails the walk, as a
    # document index of another shape does.
    p3a_portfolios = (inventory.get("p3a") or []
                      if isinstance(inventory, dict) else None)
    if not isinstance(p3a_portfolios, list):
        raise RuntimeError(
            "portfolio inventory is not an object with a p3a list: got "
            f"{type(inventory).__name__}")
    for pf in p3a_portfolios:
        num = pf["number"]
        log.info("portfolio %s (%s)", bronze.log_id(num), pf.get("name", "?"))
        get(f"/rest/web/p3a/portfolio/{num}/strategySummary",
            f"positions/{num}/strategy.json")
        get(f"/rest/web/p3a/portfolio/{num}/assetsOverview",
            f"positions/{num}/assets.json")
        get(f"/rest/web/p3a/portfolio/{num}/fees-{PORTFOLIO_FEES_SUFFIX}",
            f"positions/{num}/fees.json")
        manifest["portfolios"].append({
            "number": num,
            "name": pf.get("name"),
            "state": pf.get("state"),
            "strategy": pf.get("strategy"),
        })

    # Transactions (one shot, all portfolios).
    get("/rest/web/p3a/portfolio/transactions", "transactions/all.json")

    # Documents.
    doc_index = get(
        f"/rest/web/document/{ENDPOINT_SUFFIXES['document']}",
        "documents/index.json")
    if not isinstance(doc_index, list):
        raise RuntimeError(
            f"document index is not a list: got {type(doc_index).__name__}")
    log.info("document index: %d entries", len(doc_index))
    manifest["documents"]["total"] = len(doc_index)

    # Download-avoidance index (documents only): rebuilt statelessly from the
    # COMPLETE prior runs' on-disk documents/<docid>.pdf files (extract_viac),
    # keyed (docid,). link-mode reuses an identical prior copy for the
    # immutable/unparsed docs; fetch-verify re-reads the parsed/tax/fusion
    # ones. The current run (still status="in-progress") is excluded, so it
    # never seeds itself. No freshness window: extract_viac has no reliable
    # pre-fetch doc_date, and the parsed docs are guarded by fetch-verify, not
    # by a window. Skipped on a dry-run (which fetches nothing).
    skip = None
    if not dry_run:
        skip = docdedup.SkipSet.derive(
            dest_root, extract_viac,
            freshness_days=None, exclude_run=bronze_dir)

    for doc in doc_index:
        docid = doc.get("documentNumber")
        if not docid:
            continue
        if not should_download_pdf(doc, with_tx_docs, since, until):
            manifest["documents"]["skipped"] += 1
            continue
        if dry_run:
            manifest["documents"]["skipped"] += 1
            continue
        target = bronze_dir / "documents" / f"{docid}.pdf"
        try:
            status = fetch_pdf(client, doc, docid, target, skip,
                               force=documents_force, trace=trace)
            docdedup.tally(manifest["documents"], status)
            log.debug("doc %s: %s", docid, status)
        except Exception as e:
            log.warning("doc %s: %s", docid, e)
            manifest["documents"]["errors"] += 1

    return run, manifest


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose)

    # Resolve the shared --lookback contract once into the concrete
    # [since..today] window; pass the dates into walk(). Documents are
    # filtered AT FETCH (avoid wasted PDF binaries); transactions
    # carry the window through bronze run.json so the silver loader
    # can re-apply it without taking its own CLI args.
    since, until = cli.resolve_lookback(args)

    if not args.state_path.is_file():
        log.error(
            "no session state at %s; run login.py first.", args.state_path)
        return cli.EXIT_NEEDS_PERSON

    try:
        client = ViacClient.from_state(args.state_path)
    except Exception as e:
        log.error("could not load %s: %s; run login.py to mint a new one.",
                  args.state_path, e)
        return cli.EXIT_NEEDS_PERSON

    # Probe session liveness before bronze-dir-create so a dead
    # session doesn't leave an empty timestamped dir.
    try:
        with client:
            resp = client.get("/rest/web/heartbeat")
            if resp.status_code != 204:
                log.error(
                    "heartbeat returned %d — session likely dead; "
                    "re-run login.py.", resp.status_code)
                # A session VIAC has ended needs a person; any other
                # answer (a 5xx in an outage) is a failed run.
                if resp.status_code in SESSION_REFUSED:
                    return cli.EXIT_NEEDS_PERSON
                return 1
            run, manifest = walk(
                client, args.bronze_dir,
                with_tx_docs=args.with_transaction_documents,
                dry_run=args.dry_run,
                documents_force=args.documents_force,
                debug=args.debug,
                since=since, until=until,
            )
    except httpx.HTTPError as e:
        log.error("HTTP error during walk: %s", e)
        return cli.EXIT_FAILED

    # Stamp the terminal status and atomically (tmp + rename) overwrite
    # the in-progress marker, so a prune racing the finalization never
    # reads a half-written manifest and the run's state is legible
    # throughout. status="complete" is the forward signal load and prune
    # key on. A --dry-run persists NOTHING under --bronze-dir (root AGENTS.md
    # §2 "export nothing"): the walk left no run dir, so there is no
    # in-progress marker to finalize — skip the terminal write entirely
    # rather than resurrect a "dry-run" shell that load/prune would then
    # have to reason about.
    if args.dry_run:
        log.info("dry-run complete: nothing written to bronze under %s",
                 args.bronze_dir)
        return 0
    run.finish(manifest)
    log.info("done. documents: %s",
             docdedup.audit_summary(manifest["documents"]))
    return cli.EXIT_SHORT if manifest["documents"]["errors"] else cli.EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
