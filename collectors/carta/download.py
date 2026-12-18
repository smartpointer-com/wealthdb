#!/usr/bin/env python3
"""carta bronze fetcher (read-only) — authenticated REST/JSON walk.

Reuses the Camoufox session minted by login.py (the persistent profile dir),
lands in the app to establish the Cloudflare-clearance + session cookies,
then replays Carta's internal holder REST API with the browser context's
authenticated request API and writes every raw response to a UTC-timestamped
bronze run dir. All reads (GET); never a write — even the documents archive
is pulled per-PDF via each document's own download URL, so the bulk-download
POST is not used.

Discovery chain (all ids learned at runtime — none hardcoded):
  1. Land on app.carta.com. The settled URL carries the individual id
     (IID) when the app lands on the portfolio:
     /investors/individual/<IID>/portfolio/...  When it lands elsewhere
     (a tasks page), the portfolio route /portfolio/ and the account
     switcher's landing-page redirect settle there instead.
  2. navigation-config → organizationPk = firm id (fallback: account-switcher
     accounts[].id = "organization_pk:<firm>").
  3. list_individual_portfolio_investments(firm, IID) → the held entities,
     each {corporation_id, legal_name, is_fund_investment, entity_type}.

Per entity (corporation_id):
  * cap-table side (always attempted): holdings-dashboard + one list per
    security type (shares / options / rsu / rsa / warrants / convertibles /
    sar / piu / equity-grants) + overview-captable summary + post-money
    list; then per option grant with vesting, the vesting-data endpoint.
  * fund-LP side (when is_fund_investment): the fund entity tabs, the
    fund's look-through company list, active capital calls, and the
    fund-admin partner metrics (best-effort — some need uuids and may 404).

Documents (the archive — covers K-1, 1042-S, capital-account statements,
quarterly financials, capital-call / distribution notices):
  * get-all-received-documents (paginated) → one metadata row per PDF.
  * each row's document_url GET → JSON { url: signed-CDN }; that url GET →
    the PDF bytes, saved by document id.

  Document fetches carry two orthogonal dedup layers. The within-run guard
  (a doc already on disk this run is not re-fetched) collapses the same PDF
  appearing on multiple index pages. The cross-run layer is the shared
  ``collectorkit.docdedup`` engine, chosen per document class:
    - parsed / restatement-prone documents — capital-account statements and
      capital-call / distribution notices (load.py parses their NAV, lines and
      dated flows) and tax documents (K-1, 1042-S) — can be re-issued/corrected
      under a stable Carta doc id, so they are ALWAYS fetched and
      content-compared against the prior copy: an unchanged (byte-identical)
      one is hardlinked (disk reclaimed), a changed one keeps its fresh bytes
      (a re-issue is never missed). This is the correctness-safe default for
      anything load.py reads for figures;
    - executed-once archival reports — quarterly & annual financials — are
      immutable under their doc id and are not parsed, so an identical copy
      from a prior complete run is HARDLINKED into the new run dir and the
      fetch is skipped (any hardlink error falls through to a real fetch — a
      document degrades to a fetch, never to a miss);
    - any other / unrecognized document_type is fetch-verified too (the safe
      default — always fetched, a byte-identical copy still deduped).
  Every run dir stays self-contained (a hardlink is a real in-run file), so the
  loader needs no cross-run fallback. --documents-force bypasses the cross-run
  index entirely.

Output layout (collectorkit.bronze; ids appear only in the gitignored
bronze tree, never the repo):

    $XDG_DATA_HOME/wealthdb/carta/<UTC-ts>/
      run.json                          manifest (ids, entities, counts, errors)
      bootstrap/{navigation-config,account-switcher,investments}.json
      entities/<corp|fund>_<id>/
        meta.json                       {corporation_id, legal_name, is_fund_investment, ...}
        holdings-dashboard.json shares.json options.json rsu.json rsa.json
        warrants.json convertibles.json sar.json piu.json equity-grants.json
        overview-captable-summary.json post-money-list.json
        vesting/grant_<id>.json
        fund-tabs.json fund-companies.json fund-cap-calls.json
        fund-admin/{app-init,partner-metrics}.json
      documents/
        index.json                      merged get-all-received-documents
        doc_<id>.pdf                    one per document_url

--dry-run does bootstrap + the investments list, logs the work-list, and
writes nothing. Per-endpoint failures are recorded in run.json and never
abort the run.

Read-only (AGENTS.md): GET endpoints on the portfolio holder's own holdings only. Never
the issuer/company-admin or fund-admin GP console, never an exercise / sell /
transfer / accept action.
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import time
from pathlib import Path

from collectorkit import bronze, cli, debugcap, docdedup, launch

log = logging.getLogger("carta.download")

APP = "https://app.carta.com"
FUND_ADMIN = "https://fund-admin.app.carta.com"
LOGIN_HOST = "login.app.carta.com"

DEFAULT_PROFILE_DIR = Path("/secrets/carta-profile")
DEFAULT_BRONZE_DIR = Path("/data")

# Per-corporation security-type lists, each returning {rows:[…], totals:{…}}.
# The holdings-dashboard summary is fetched separately (it isn't a
# {rows, totals} list).
SECURITY_TYPES = (
    "shares", "options", "rsu", "rsa", "warrants",
    "convertibles", "sar", "piu", "equity-grants",
)

# Browser-class headers, so the Django views treat each call like one of the
# SPA's own XHRs.
API_HEADERS = {
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "application/json, text/plain, */*",
    "Referer": f"{APP}/",
}

REQUEST_TIMEOUT_MS = 60_000


def slug_entity(entity: dict) -> str:
    """Readable, name-free dir slug for an entity: `fund_<id>` / `corp_<id>`.
    The numeric Carta id is a surrogate key (not a name / account number) and
    the bronze tree is gitignored, so this leaks nothing into the repo while
    staying greppable. Legal names live inside meta.json only."""
    eid = entity.get("corporation_id") or entity.get("entity_id") or "x"
    kind = "fund" if entity.get("is_fund_investment") else "corp"
    return f"{kind}_{eid}"


class Api:
    """Thin wrapper over the browser context's authenticated request API.
    Records every failed call (url, status or error) so the manifest can
    report failures without aborting the run on a single 404/403. A
    recorded URL keeps its query only on Carta's own API hosts: the signed
    document URLs carry their token there. A recorded error is
    debugcap.safe_error's rendering, which drops the request headers (the
    session cookie) a Playwright error appends."""

    def __init__(self, context):
        self._rc = context.request
        self.errors: list[dict] = []

    def get(self, url: str, *, expect="json"):
        """GET `url` with the SPA headers. Returns (status, body) where body
        is parsed JSON (expect='json'), raw bytes (expect='bytes'), or None on
        a non-2xx / parse failure. Failures are logged + recorded, not raised."""
        try:
            resp = self._rc.get(url, headers=API_HEADERS,
                                 timeout=REQUEST_TIMEOUT_MS)
        except Exception as exc:  # network / browser error
            error = debugcap.safe_error(exc)
            log.warning("GET %s failed: %s", _short(url), error)
            self.errors.append({"url": _recorded_url(url), "error": error})
            return None, None
        if resp.status // 100 != 2:
            log.warning("GET %s -> HTTP %d", _short(url), resp.status)
            self.errors.append({"url": _recorded_url(url),
                                "status": resp.status})
            return resp.status, None
        if expect == "bytes":
            return resp.status, resp.body()
        try:
            return resp.status, resp.json()
        except Exception:
            # Some endpoints read as JSON return HTML on edge cases; the
            # text is kept so the manifest/loader can see what happened.
            return resp.status, {"_non_json_text": resp.text()[:2000]}


def _short(url: str) -> str:
    """URL with the query string dropped — keeps logs free of tokens."""
    return url.split("?", 1)[0]


def _recorded_url(url: str) -> str:
    """`url` as run.json records a failure: whole on Carta's own API hosts,
    whose query carries only ids and page numbers; without its query
    anywhere else, such as a signed document URL."""
    if url.startswith((f"{APP}/", f"{FUND_ADMIN}/")):
        return url
    return _short(url)


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

# The app's own route to the holder's portfolio. It settles on
# /investors/individual/<id>/portfolio/, which names the individual id.
PORTFOLIO_ROUTE = f"{APP}/portfolio/"


class NotSignedIn(RuntimeError):
    """The session bounced to the login host: a person has to sign in."""


def _settle_for_individual_id(page, url: str) -> str | None:
    """Open `url` and poll the settled URL for the individual id. Returns
    the id, or None when the URL settles without one. Raises NotSignedIn
    when the session bounced to the Cloudflare-fronted login host."""
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    for _ in range(30):
        settled = page.url
        if LOGIN_HOST in settled or "/accounts/login" in settled:
            raise NotSignedIn(
                "session is not authenticated — run "
                f"`{os.environ.get('WEALTHDB_COLLECT', 'wealthdb collect')} carta login` first")
        m = re.search(r"/investors/individual/(\d+)/", settled)
        if m:
            return m.group(1)
        page.wait_for_timeout(500)
    return None


def land_and_get_individual_id(page, api: Api) -> str:
    """Load the app and read the individual id from a settled URL.

    The app lands wherever it chooses: the portfolio, or a page under
    /tasks/, whose URL names no id. When the landing URL
    carries none, the portfolio route is opened, then the account
    switcher's landing-page redirect for each portfolio account; each
    settles on the individual portfolio. Raises when the session bounced
    to the login host, or no route settled on an id."""
    landing = None
    iid = _settle_for_individual_id(page, APP)
    if iid:
        return iid
    landing = page.url
    log.info("landing settled on %s, which names no individual id; "
             "opening the portfolio route", _short(landing))
    iid = _settle_for_individual_id(page, PORTFOLIO_ROUTE)
    if iid:
        return iid
    _, acct = api.get(f"{APP}/api/fe-platform/account-switcher/")
    for a in (acct or {}).get("accounts", []) if isinstance(acct, dict) else []:
        url = str(a.get("url") or "")
        if a.get("accountType") != "portfolio" or not url.startswith("/"):
            continue
        iid = _settle_for_individual_id(page, APP + url)
        if iid:
            return iid
    raise RuntimeError(
        f"could not read the individual id from the landing URL "
        f"({_short(landing)}) or the portfolio routes; the app routing may "
        f"have changed — re-run "
        f"`{os.environ.get('WEALTHDB_COLLECT', 'wealthdb collect')} carta explore`")


def discover_firm_id(api: Api, iid: str) -> tuple[str | None, dict, dict]:
    """Return (firm_id, navigation_config, account_switcher). firm_id is the
    org PK from navigation-config, falling back to account-switcher."""
    _, nav = api.get(f"{APP}/api/investors/portfolio/{iid}/navigation-config/")
    _, acct = api.get(f"{APP}/api/fe-platform/account-switcher/")
    firm_id = None
    if isinstance(nav, dict) and nav.get("organizationPk") is not None:
        firm_id = str(nav["organizationPk"])
    if firm_id is None and isinstance(acct, dict):
        for a in acct.get("accounts") or []:
            m = re.match(r"organization_pk:(\d+)", str(a.get("id", "")))
            if m:
                firm_id = m.group(1)
                break
    return firm_id, (nav or {}), (acct or {})


def list_investments(api: Api, firm_id: str, iid: str) -> list[dict]:
    """The held entities (corporations + fund investments)."""
    _, body = api.get(
        f"{APP}/api/investors/portfolio/firm/{firm_id}"
        f"/list_individual_portfolio_investments/{iid}/list/")
    if isinstance(body, list):
        return body
    if isinstance(body, dict) and isinstance(body.get("results"), list):
        return body["results"]
    return []


# --------------------------------------------------------------------------
# Per-entity capture
# --------------------------------------------------------------------------

def capture_exercises(api: Api, grant_ids: set[str], edir: Path) -> int:
    """For each option grant, read its modal HTML, enumerate the exercise
    requests, and download each one's exercise-detail (`edr`) attachment — an
    xlsx carrying the exercise date, shares, exercise price, and
    fair-market-value-on-exercise (the 409A at exercise). Saved under
    exercises/. Best-effort; records errors, never raises. Returns the number
    of xlsx written."""
    n = 0
    for gid in sorted(grant_ids):
        _, modal = api.get(f"{APP}/options/modal/?grant_pk={gid}")
        html = modal.get("html") if isinstance(modal, dict) else None
        if not html:
            continue
        erids = sorted(set(re.findall(r"exercise_request/(\d+)/attachment",
                                      html)))
        for erid in erids:
            _, data = api.get(
                f"{APP}/options/{gid}/exercise_request/{erid}"
                f"/attachment?file_type=edr", expect="bytes")
            if data and data[:2] == b"PK":   # xlsx is a zip archive
                bronze.atomic_write_bytes(
                    edir / "exercises" / f"grant_{gid}_er_{erid}.xlsx", data)
                n += 1
    if n:
        log.info("  %d exercise-detail xlsx", n)
    return n


def _captable_accessible(hd) -> bool:
    """Whether the holder can read the corporation's cap-table endpoints
    (post-money-list, overview-captable summary). The holdings dashboard
    reports `captable_access_level`; the explicit "no access" value (e.g. a
    SAFE-only stake without cap-table visibility) means those endpoints
    return a permanent 403 — an authorization boundary, not an error, so
    the walk skips them. Any other value, a missing key, or an unreadable
    dashboard keeps the fetch-and-see behavior."""
    return not (isinstance(hd, dict)
                and hd.get("captable_access_level") == "no access")


def capture_captable(api: Api, iid: str, corp_id: str, edir: Path,
                     *, is_fund: bool = False) -> tuple[int, bool]:
    """Fetch the per-corporation holdings dashboard + every security-type
    list, then the vesting schedule for each grant that has one. Returns
    (number of grant vesting files written, cap-table accessible). The
    cap-table-only endpoints are skipped when they can only 403: for fund
    entities (is_fund) and for holders the dashboard reports as having no
    cap-table access (_captable_accessible)."""
    # Per-corporation summary (held_since / ownership / cost) — distinct from
    # the {rows, totals} security lists below.
    _, hd = api.get(
        f"{APP}/api/investors/holdings/portfolio/{iid}"
        f"/corporation/{corp_id}/holdings-dashboard/")
    if hd is not None:
        bronze.atomic_write_json(edir / "holdings-dashboard.json", hd)
    captable_ok = _captable_accessible(hd)
    if not captable_ok:
        log.info("  no cap-table access — skipping post-money-list + "
                 "captable summary (they 403 for this holder)")

    grant_ids: set[str] = set()
    for kind in SECURITY_TYPES:
        _, body = api.get(
            f"{APP}/api/investors/holdings/portfolio/{iid}"
            f"/corporation/{corp_id}/{kind}/")
        if body is None:
            continue
        bronze.atomic_write_json(edir / f"{kind}.json", body)
        # Collect grant ids (with vesting) from the option-bearing lists.
        if kind in ("options", "equity-grants", "rsu", "sar"):
            for row in (body.get("rows") if isinstance(body, dict) else None) or []:
                if row.get("has_vesting") and row.get("id") is not None:
                    grant_ids.add(str(row["id"]))

    if not is_fund and captable_ok:
        _, pml = api.get(f"{APP}/api/corporations/{corp_id}/post-money-list/")
        if pml is not None:
            bronze.atomic_write_json(edir / "post-money-list.json", pml)

    n_vest = 0
    for gid in sorted(grant_ids):
        _, vest = api.get(
            f"{APP}/api/corporations/{corp_id}/option_grant/{gid}/vesting-data/")
        if vest is not None:
            bronze.atomic_write_json(edir / "vesting" / f"grant_{gid}.json", vest)
            n_vest += 1
    if not is_fund:
        capture_exercises(api, grant_ids, edir)
    return n_vest, captable_ok


def capture_captable_summary(api: Api, firm_id: str, entity_id: str,
                             edir: Path) -> None:
    _, summary = api.get(
        f"{APP}/api/investors/firm/{firm_id}/entity/{entity_id}"
        f"/overview-captable/summary")
    if summary is not None:
        bronze.atomic_write_json(edir / "overview-captable-summary.json", summary)


def capture_fund(api: Api, iid: str, entity_id: str, edir: Path) -> None:
    """Fund-LP structured capture. Best-effort: the fund-admin metrics need
    org/fund uuids that discovery finds only in part, so missing pieces are
    recorded (in api.errors) rather than fatal. The fund's substance —
    statements, K-1s, capital calls — is captured comprehensively as
    documents elsewhere."""
    _, tabs = api.get(
        f"{APP}/api/investors/portfolio/fund/{iid}/entity/{entity_id}/tabs/")
    if tabs is not None:
        bronze.atomic_write_json(edir / "fund-tabs.json", tabs)

    _, companies = api.get(f"{APP}/api/investors/portfolio/fund/{iid}/list/")
    if companies is not None:
        bronze.atomic_write_json(edir / "fund-companies.json", companies)

    _, calls = api.get(
        f"{APP}/api/investors/portfolio/{iid}/list/individual_lp_active_cap_calls/")
    if calls is not None:
        bronze.atomic_write_json(edir / "fund-cap-calls.json", calls)

    # fund-admin partner dashboard bootstrap → portfolio_uuid → partner metrics.
    _, init = api.get(f"{FUND_ADMIN}/partner-portfolios/{iid}/app/init")
    if init is not None:
        bronze.atomic_write_json(edir / "fund-admin" / "app-init.json", init)
        puuid = init.get("portfolio_uuid") if isinstance(init, dict) else None
        if puuid:
            _, metrics = api.get(f"{FUND_ADMIN}/v2/partners/{puuid}/metrics/")
            if metrics is not None:
                bronze.atomic_write_json(
                    edir / "fund-admin" / "partner-metrics.json", metrics)


# --------------------------------------------------------------------------
# Documents
# --------------------------------------------------------------------------

# --- document_type → docdedup class (mode selection) ----------------------
#
# Carta's `document_type` is a free-text source label (e.g. 'Tax - Schedule
# K-1', 'Capital account statement', 'Annual and quarterly report',
# 'Distributions'), not a pinned enum, so the class is chosen by case-folded
# substring — the same matching load.py already uses to find the statements it
# parses ("apital account"). Matching is fetch-verify-first: a document is only
# ever routed to link-mode once it is BOTH unparsed AND immutable under its id.
#
# The document inventory (DESIGN.md §3): K-1, 1042-S, capital-account
# statements, quarterly/annual (unaudited) financials, capital-call &
# distribution activity notices.

# fetch-verify (always re-read + content-compare). TAX documents — K-1, 1042-S,
# 1099, and the generic Tax category — can be re-issued / corrected under a
# stable Carta doc id, so link-mode would risk serving a superseded copy;
# ALWAYS fetched (a byte-identical one is still hardlinked to reclaim disk).
_TAX_KEYWORDS = frozenset({"k-1", "k1", "1042", "1099", "tax"})

# fetch-verify. Capital-account statements and capital-call / distribution
# notices are PARSED by load.py (a statement's ending balance → quarterly NAV,
# its inception-to-date lines → fund_metrics and fund cash flows; a notice's
# due date and amount → a dated fund cash flow) and are restatement-prone under
# a stable id, so they must always be fetched and byte-compared — link-mode
# would risk feeding a superseded figure into the silver replay. These
# case-folded matches are a deliberate SUPERSET of load.py's case-sensitive
# "apital account" / "apital call" / "istribution" triggers (a match there
# implies one here once lower-cased), so every document load.py parses is
# classified fetch-verify here and can never fall into the link set below —
# the safe direction (a stray non-parsed document fetch-verified only costs a
# fetch, never a stale figure).
_STATEMENT_KEYWORDS = frozenset({"capital account", "capital call",
                                 "distribution"})

# link (fetch-avoidance): executed-once archival reports — quarterly & annual
# financials — immutable once issued under their doc id and NOT parsed by
# load.py for any figure. An identical copy from a prior complete run is
# hardlinked in and the fetch skipped; any hardlink error falls through to a
# real fetch.
_LINK_KEYWORDS = frozenset({"quarterly", "annual", "financial"})


def _document_class(doc: dict) -> str | None:
    """Map a received-document index row to a docdedup class (mode selection).

    Chosen by case-folded substring on `document_type`, fetch-verify-first so a
    parsed or tax document can never fall through to link-mode:

      * a TAX document (``_TAX_KEYWORDS``) → `tax` → fetch-verify (a corrected /
        re-issued form under a stable id is caught, never linked stale);
      * a capital-account STATEMENT or a capital-call / distribution NOTICE
        (``_STATEMENT_KEYWORDS`` — the figures load.py parses) → `mutable` →
        fetch-verify (a restatement is never missed);
      * an executed-once archival report (``_LINK_KEYWORDS``: quarterly and
        annual financials) → `immutable` → link-mode (hardlink the prior
        identical copy, skip the fetch) — safe because these are immutable
        under their id and never parsed;
      * anything else / an absent type → unclassified → fetch-verify (the safe
        default: always fetched, a byte-identical copy still deduped).
    """
    return docdedup.classify(
        (doc.get("document_type") or "").lower(),
        ((docdedup.CLASS_TAX, _TAX_KEYWORDS),
         (docdedup.CLASS_MUTABLE, _STATEMENT_KEYWORDS),
         (docdedup.CLASS_IMMUTABLE, _LINK_KEYWORDS)),
        substring=True)


def extract_carta(run_dir: Path, manifest):
    """docdedup extract hook (disk-driven): recover a prior run's document
    identities from disk. Key = ``(doc_id,)`` parsed from each ``doc_<id>.pdf``
    filename — the same surrogate id capture writes and the loader recomputes, so
    the same logical document lands at the same path every run (multiplicity 1).
    No reliable pre-fetch issue date exists on disk (document_date lives in
    index.json, not the filename), so doc_date is None and the freshness window
    does not apply. Enumerating on-disk files means a key naturally counts only
    while its blob still exists (pruned bronze self-heals)."""
    docs_dir = run_dir / "documents"
    if not docs_dir.is_dir():
        return
    for f in docs_dir.glob("doc_*.pdf"):
        if not f.is_file() or f.is_symlink():
            continue
        doc_id = f.stem[len("doc_"):]
        if not doc_id:
            continue
        yield docdedup.DocRef(key=(doc_id,), doc_date=None,
                              relpath=str(f.relative_to(run_dir)))


def _fetch_document(api: Api, url: str, out: Path) -> Path | None:
    """Follow a document_url envelope to its signed CDN url and write the PDF
    bytes to `out`. Returns `out` on success, or None on any failure (no signed
    url in the envelope, or a body that is not a PDF, such as an empty one or a
    JSON/HTML error page) — which docdedup treats as a fetch failure.
    document_url returns a JSON envelope { "url": <signed CDN url> }, NOT the
    PDF bytes, so it is followed to documents.carta.com for the binary. A body
    must start with the PDF magic number, the rule `docdedup.is_pdf` and the
    loader apply to a blob on disk."""
    _, env = api.get(url)
    signed = env.get("url") if isinstance(env, dict) else None
    if not signed:
        log.warning("doc fetch: no signed url in envelope for %s", _short(url))
        return None
    _, data = api.get(signed, expect="bytes")
    if not data or data[:5] != b"%PDF-":
        log.warning("doc fetch: signed-url body is not a PDF for %s",
                    _short(url))
        return None
    bronze.atomic_write_bytes(out, data)
    return out


def _process_document(skip, api: Api, row: dict, docs_dir: Path, *,
                      force: bool) -> str:
    """Decide + execute one received-document's cross-run download-avoidance
    outcome, returning a status code for :func:`docdedup.tally`.

    A row with no document_url or no id was never going to yield a blob, so it
    returns :data:`docdedup.NO_BLOB` (no blob by design, NOT a fetch failure;
    the loader records nothing for it) without touching the fetch/dedup path. Otherwise it dispatches to
    :func:`docdedup.process` by the document's class: link-mode for the
    executed-once archival reports, fetch-verify for the parsed statements and
    notices / tax docs / unknown types. ``force`` bypasses the cross-run index. The fetch
    closure is :func:`_fetch_document`, so any hardlink failure falls straight
    through to a real fetch."""
    url = row.get("document_url")
    doc_id = row.get("id") or row.get("uuid")
    if not url or doc_id is None:
        return docdedup.NO_BLOB
    doc_id = str(doc_id)
    if not url.startswith("http"):
        url = APP + url if url.startswith("/") else f"{APP}/{url}"
    out = docs_dir / f"doc_{doc_id}.pdf"
    return docdedup.process(
        skip, key=(doc_id,), doc_class=_document_class(row),
        target_dir=docs_dir, stem=f"doc_{doc_id}",
        fetch=(lambda: _fetch_document(api, url, out)), force=force,
        usable=docdedup.is_pdf)


class DocumentsIndexFailed(Exception):
    """The received-documents index could not be read whole."""


# The most index pages one run reads.
MAX_INDEX_PAGES = 100


def _documents_index(api: Api, iid: str) -> list[dict]:
    """Every row of the received-documents index, page by page. Raises
    DocumentsIndexFailed when a page does not answer with an object, or
    the index runs past MAX_INDEX_PAGES: the rows read so far are no
    index, and a loader that took them for one would drop the calls and
    distributions of the documents they leave out."""
    all_rows: list[dict] = []
    for page_no in range(1, MAX_INDEX_PAGES + 1):
        _, body = api.get(
            f"{APP}/api/investors/individual/{iid}/get-all-received-documents/"
            f"?page={page_no}")
        if not isinstance(body, dict) or "_non_json_text" in body:
            raise DocumentsIndexFailed(f"page {page_no} did not answer")
        all_rows.extend(body.get("results") or [])
        if not body.get("has_next"):
            return all_rows
    raise DocumentsIndexFailed(f"more than {MAX_INDEX_PAGES} pages")


def capture_documents(api: Api, iid: str, docs_dir: Path, *,
                      skip, force: bool) -> tuple[int, int, dict]:
    """Fetch the received-documents index (all pages) and download each PDF by
    its document_url. Returns (n_index, n_pdf, doc_counts). An index that
    cannot be read whole raises DocumentsIndexFailed before anything is
    written.

    Two dedup layers stack here. The within-run guard (a ``seen`` set of doc
    ids) collapses the same document appearing on multiple index pages in ONE
    run — it is processed once. The orthogonal cross-run layer is ``collectorkit.docdedup``
    (via :func:`_process_document`): a document identical to a prior COMPLETE run
    is deduped — an immutable, unparsed archival report is hardlinked in and the
    fetch avoided; a parsed statement, notice or tax doc is always re-fetched
    and byte-compared, so a re-issue is never missed. ``force`` bypasses the
    cross-run index. ``doc_counts`` is the per-outcome audit block."""
    all_rows = _documents_index(api, iid)
    bronze.atomic_write_json(docs_dir / "index.json",
               {"count": len(all_rows), "results": all_rows})

    counts = docdedup.empty_audit(docdedup.NO_BLOB_BUCKET)
    n_pdf = 0
    seen: set[str] = set()
    for row in all_rows:
        doc_id = row.get("id") or row.get("uuid")
        # Within-run guard: the same document can appear on multiple index
        # pages; process each logical doc (by id) at most once per run — so a
        # recurring no-url or failed row is not re-tallied. Orthogonal to the
        # cross-run docdedup layer in _process_document. A row with no id can't
        # be keyed (rare); it passes through and resolves to no_blob.
        key = str(doc_id) if doc_id is not None else None
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        counts["total"] += 1
        status = _process_document(skip, api, row, docs_dir, force=force)
        docdedup.tally(counts, status)
        if status in (docdedup.LINKED, docdedup.FETCHED,
                      docdedup.VERIFIED, docdedup.CHANGED):
            n_pdf += 1
    log.info("documents: %d indexed, %d PDF(s) on disk (%s)",
             len(all_rows), n_pdf, docdedup.audit_summary(counts))
    return len(all_rows), n_pdf, counts


# --------------------------------------------------------------------------
# Driver
# --------------------------------------------------------------------------

def run(context, args, bronze_run: bronze.Run, snapshot_at: int,
        debug_dir: Path | None = None) -> int:
    page = context.new_page()
    api = Api(context)
    # The run's own credential. This walk is handed no password — it is
    # handed a lifted session — so the jar is what a capture could leak,
    # and an SPA that echoes its session into a meta tag or a bootstrap
    # script puts it in the markup a capture serializes.
    # The session lives in the persistent profile, so the jar is the
    # browser's and is read at the capture below rather than here.
    mask = debugcap.SessionMask()

    try:
        iid = land_and_get_individual_id(page, api)
    finally:
        # The landing page is carta's only rendered surface — every later
        # fetch is JSON replay through Api, whose failures already land in
        # run.json's `errors`. So this one capture carries the whole
        # browser-side diagnostic: whether the session landed in the app or
        # bounced to the login host, and what the URL the individual id is
        # read out of actually looked like. Captured on the raise path too:
        # a landing that never resolved an id is the failure worth seeing.
        if debug_dir is not None:
            debugcap.capture_page(page, debug_dir, "10-landing", log=log,
                                  redact=mask.for_page(page))
    log.info("individual id discovered")
    firm_id, nav, acct = discover_firm_id(api, iid)
    if not firm_id:
        raise RuntimeError(
            "could not determine the firm/organization id from "
            "navigation-config or account-switcher; re-run "
            f"`{os.environ.get('WEALTHDB_COLLECT', 'wealthdb collect')} carta explore`")
    investments = list_investments(api, firm_id, iid)
    log.info("found %d investment entit(ies)", len(investments))

    if args.dry_run:
        for e in investments:
            log.info("  entity %s fund=%s",
                     slug_entity(e), bool(e.get("is_fund_investment")))
        log.info("(dry-run) bootstrap + investments verified; nothing written. "
                 "Skipping holdings, fund, documents.")
        return 0

    run_dir = bronze_run.dir
    boot = run_dir / "bootstrap"
    bronze.atomic_write_json(boot / "navigation-config.json", nav)
    bronze.atomic_write_json(boot / "account-switcher.json", acct)
    bronze.atomic_write_json(boot / "investments.json", investments)

    for e in investments:
        edir = run_dir / "entities" / slug_entity(e)
        bronze.atomic_write_json(edir / "meta.json", e)
        corp_id = e.get("corporation_id")
        is_fund = bool(e.get("is_fund_investment"))
        log.info("→ entity %s", slug_entity(e))
        if corp_id is None:
            continue
        # Holdings dashboard + security-type lists. Works for both families;
        # a fund just returns empty security lists. The cap-table-only
        # endpoints (post-money / captable summary) are skipped where they
        # can only 403: fund entities, and holders without cap-table access.
        n_vest, captable_ok = capture_captable(api, iid, str(corp_id), edir,
                                               is_fund=is_fund)
        if n_vest:
            log.info("  %d grant vesting schedule(s)", n_vest)
        if is_fund:
            capture_fund(api, iid, str(corp_id), edir)
        elif captable_ok:
            capture_captable_summary(api, firm_id, str(corp_id), edir)

    # Cross-run document download-avoidance index: rebuilt statelessly from the
    # COMPLETE prior runs' on-disk PDFs (extract_carta), keyed (doc_id,). Built
    # AFTER main() dropped this run's in-progress marker and excluding this run,
    # so the in-flight dump never seeds itself. link-mode reuses an identical
    # prior copy for immutable archival reports; fetch-verify re-reads statements
    # / notices / tax / unknown docs. See _document_class. --documents-force bypasses it.
    n_docs, n_pdf = 0, 0
    doc_counts = docdedup.empty_audit(docdedup.NO_BLOB_BUCKET)
    index_failed = False
    if args.no_documents:
        log.info("--no-documents: skipping the documents pass")
    else:
        skip = docdedup.SkipSet.derive(
            run_dir.parent, extract_carta,
            freshness_days=None,   # no reliable pre-fetch doc_date (extract_carta)
            exclude_run=run_dir)
        try:
            n_docs, n_pdf, doc_counts = capture_documents(
                api, iid, run_dir / "documents",
                skip=skip, force=args.documents_force)
        except DocumentsIndexFailed as exc:
            # The run keeps no index, as under --no-documents, so load
            # leaves the documents and each fund's ledger as they were.
            log.error("documents: the index could not be read (%s); this "
                      "run keeps no documents", exc)
            index_failed = True

    # The terminal status="complete" the prune/load lifecycle keys on. This
    # atomic write (tmp + rename) overwrites the in-progress marker main()
    # dropped at run-dir creation in one step. Reached only on a successful
    # walk; a crash leaves status="in-progress".
    bronze_run.finish({
        "schema": 1,
        "snapshot_at": snapshot_at,
        "utc": run_dir.name,
        "dry_run": args.dry_run,
        "individual_id": iid,
        "firm_id": firm_id,
        "entities": [
            {"slug": slug_entity(e),
             "corporation_id": e.get("corporation_id"),
             "is_fund_investment": bool(e.get("is_fund_investment")),
             "entity_type": e.get("entity_type")}
            for e in investments
        ],
        # `indexed`/`pdf_on_disk` are the top-level counts (load.py reads
        # `indexed`); the merged docdedup audit block adds the per-outcome
        # breakdown (total/fetched/linked/verified/changed/errors/no_blob/other).
        # `skipped` distinguishes --no-documents (counts are zero because
        # the pass never ran) from a real walk that found nothing, and
        # `index_failed` a pass whose index could not be read.
        "documents": {"indexed": n_docs, "pdf_on_disk": n_pdf,
                      **doc_counts, "skipped": args.no_documents,
                      "index_failed": index_failed},
        "errors": api.errors,
    })
    log.info("done → %s (%d entit(ies), %d doc(s) indexed, %d PDF(s) on disk, "
             "%d endpoint error(s))",
             run_dir, len(investments), n_docs, n_pdf, len(api.errors))
    # The documents pass came back short: no index, or a document that
    # could not be fetched. Other endpoint errors stay in the manifest
    # alone: an entity's optional endpoints may refuse on any run.
    if index_failed or doc_counts["errors"]:
        return cli.EXIT_SHORT
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--profile-dir", type=Path, default=DEFAULT_PROFILE_DIR,
        help="Persistent Camoufox profile from login.py. Default: %(default)s.",
    )
    p.add_argument(
        "--bronze-dir", type=Path, default=DEFAULT_BRONZE_DIR,
        help=("A UTC-timestamped run dir is created here per invocation. "
              "Default: %(default)s."),
    )
    p.add_argument(
        "--dry-run", action="store_true",
        help=("Bootstrap + list investments only and log the work-list; "
              "writes nothing. No holdings/fund/document fetch."),
    )
    p.add_argument(
        "--documents-force", action="store_true",
        help=("Bypass the cross-run document download-avoidance index: fetch "
              "every PDF even when a byte-identical copy exists in a prior "
              "bronze run (no hardlink reuse). Documents are always captured; "
              "this only forces re-fetch. Use to re-establish ground truth or "
              "as a first-run confidence check (run once with, once without, "
              "then diff silver under `load --force`)."),
    )
    p.add_argument(
        # The fleet-wide document opt-out. Skips the whole documents pass
        # (index walk + PDF fetches), which is the run's dominant cost —
        # so one iteration on the entities pass needn't pay for it.
        "--no-documents", dest="no_documents", action="store_true",
        help=("Skip document capture. The run still writes entities + "
              "run.json; the documents block records skipped=true so a "
              "partial run is not mistaken for one that found no "
              "documents."),
    )
    p.add_argument(
        "--debug", action="store_true",
        help=("Save opt-in debug captures INSIDE the bronze run dir under "
              "<run>/screenshots/ (the app landing page's DOM + screenshot, "
              "the one rendered surface behind every later JSON fetch). Off "
              "by default — the captures are never read by load, and `prune` "
              "reclaims <run>/screenshots/ from complete dumps. No-op under "
              "--dry-run, which creates no run dir to write into. Distinct "
              # argparse reads a % in a help text as a format, so one in
              # the command's words is doubled.
              "from `"
              + os.environ.get("WEALTHDB_COLLECT", "wealthdb collect").replace("%", "%%")
              + " carta explore`, whose HAR / trace / click log land "
              "OUTSIDE bronze under /debug."),
    )
    cli.add_standard_args(p, verb="download", full_history=True)
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose)
    cli.warn_lookback_ignored(args.lookback, log,
                              what="the full holdings snapshot")

    # Stamp the run dir in-progress from birth so its lifecycle is
    # legible while the walk runs: a crash (a RuntimeError from
    # land_and_get_individual_id / discover_firm_id, caught below)
    # leaves status="in-progress", which `prune` reclaims once the dir
    # goes quiescent and `load` skips. run() atomically overwrites this
    # marker with the terminal status="complete" manifest when the walk
    # finishes. --dry-run creates no run dir, so it leaves no marker.
    bronze_run = bronze.open_run(args.bronze_dir, dry_run=args.dry_run)
    snapshot_at = int(time.time())

    # Captures live inside the run dir, and --dry-run deliberately creates
    # none (prune's contract: no dry-run shell to reclaim). Rather than
    # materialize a dir for diagnostics alone, --debug --dry-run degrades to
    # a warning — the landing page is reachable, but there is nowhere it
    # belongs.
    debug_dir: Path | None = bronze_run.dir if args.debug else None
    if args.debug and args.dry_run:
        log.warning("--debug: --dry-run creates no run dir; "
                    "no captures will be written")
        debug_dir = None

    # Relocate the profile's regenerable startupCache out of the secrets
    # tree (idempotent; also migrates a profile last touched before the
    # relocation) before launching against it.
    launch.prepare_profile_dir(args.profile_dir)

    # Headed under the entrypoint's Xvfb: that is what clears Cloudflare.
    with launch.headed_camoufox(args.profile_dir) as context:
        try:
            return run(context, args, bronze_run, snapshot_at, debug_dir)
        except NotSignedIn as exc:
            log.error("%s", exc)
            return cli.EXIT_NEEDS_PERSON
        except RuntimeError as exc:
            log.error("%s", exc)
            return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
