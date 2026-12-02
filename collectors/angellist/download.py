#!/usr/bin/env python3
"""angellist bronze fetcher — browser-based, BYO-cookie authenticated.

Why a browser (not a plain HTTP client): AngelList's venture login is
bot-walled (invisible Turnstile/reCAPTCHA flags the automation stack) and
its GraphQL endpoint requires a per-request `x-al-gql` signature computed
by obfuscated venture-web JS (not a plain hash — see DESIGN.md). So the
collector can neither log in headlessly nor replay queries browserlessly.
Instead it injects the BYO session cookies that `login` /
extract_cookies.py lifted from a real Firefox, lets the venture-web SPA
fetch and *sign* its own GraphQL requests, and captures the responses off
the wire.

The injected session lands on the authenticated portal with no
re-challenge. The walk navigates the LP read-only surfaces and captures
the venture GraphQL the SPA fires:

  Viewer               currentUser: identity + invest accounts
  PortfolioDashboard   portfolio summary
  PositionsTable       funded holdings per SPV / fund
  Activity             activity feed (unstructured VenturePosts)
  OpenInvestments      unfunded commitments
  AccountDocuments     tax-document list (K-1 + financial-statement URLs)
  InvestmentEntity     the dated funding-account cash ledger + balance
  (+ PositionFilters, InvestAccountInvestmentEntities as fired)

The portal spells each operation with or without a `Query` suffix; every
comparison goes through graphql_ops.op_name, which drops it.

URL shape (slugs derived from Viewer, never hardcoded):
  /v/<userSlug>/i/<investAccountSlug>/portfolio/dashboard
  /v/<userSlug>/i/<investAccountSlug>/commitments
  /v/<userSlug>/i/<investAccountSlug>/taxes-and-documents
  /v/<userSlug>/i/<investAccountSlug>/funding-accounts
where userSlug = currentUser.slug and investAccountSlug =
currentUser.investAccounts[i].slugName.

Bronze layout (collectorkit.bronze conventions):
  $XDG_DATA_HOME/wealthdb/angellist/<UTC-ts>/
    viewer.json        currentUser (identity; PII stays out of the repo)
    captures.jsonl     one line per captured GraphQL exchange:
                       {"op","variables","data"}
    run.json           manifest (status, ops + counts), written LAST —
                       "in-progress" while artefacts serialise, atomically
                       overwritten with "complete" at the end. That
                       terminal status is the signal `prune` keys on to
                       tell a finished dump from a crashed one.

Read-only (AGENTS.md): navigation + passive capture only. The walk never
clicks an invest/commit/fund/settings control, and stays off any
lead/admin surface. `--dry-run` walks the navigation but writes no bronze.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

from collectorkit import bronze, cli, debugcap, launch

from graphql_ops import (COMMITMENT_OPS, DOCS_OPS, FUNDING_OPS, PORTFOLIO_OPS,
                         VIEWER_OP, op_name)

log = logging.getLogger("angellist.download")

VENTURE = "https://venture.angellist.com"
GRAPHQL_RE = re.compile(r"/venture/graphql")

# The login form's password field: a stale session's /v/login shows it.
LOGIN_FORM_SELECTOR = "input[type='password']"

DEFAULT_COOKIES = Path("/secrets/angellist-cookies.json")
DEFAULT_BRONZE_DIR = Path("/data")

# The ops wanted per invest account live in graphql_ops (PORTFOLIO_OPS and
# friends); every captured name is compared through op_name.

# The positions table is infinite-scroll paginated (~20/page). Scroll
# every scrollable element to the bottom to trigger the next page until
# the captures hold all of totalCount.
SCROLL_JS = """() => {
  window.scrollTo(0, document.body.scrollHeight);
  document.querySelectorAll('*').forEach(el => {
    if (el.scrollHeight > el.clientHeight + 80) el.scrollTop = el.scrollHeight;
  });
}"""


def _abs_url(u):
    from urllib.parse import urljoin
    return urljoin(VENTURE, u) if u and u.startswith("/") else u


def _is_incomplete(taxdoc):
    """A tax year is incomplete — its copy on disk is replaced every run
    until it settles — when AngelList hasn't marked it 'complete', or fewer
    K-1s have arrived than are expected (k1Count < totalK1Count). This runs
    through ~Aug of the following tax year, after which the year goes
    'complete' and its copy on disk is kept."""
    if taxdoc.get("documentType") != "complete":
        return True
    k1, total = taxdoc.get("k1Count"), taxdoc.get("totalK1Count")
    return isinstance(k1, int) and isinstance(total, int) and k1 < total


def _exchanges(body, payload) -> list[dict]:
    """The capture entries for one venture GraphQL POST: one per named
    operation in the request `body`, each with its result from `payload`.
    A batched request (a list body) is answered with a list of results in
    the same order; a single request with one result object."""
    items = body if isinstance(body, list) else [body]
    results = payload if isinstance(payload, list) else [payload] * len(items)
    entries = []
    for item, result in zip(items, results, strict=False):
        op = item.get("operationName") if isinstance(item, dict) else None
        if not op:
            continue
        result = result if isinstance(result, dict) else {}
        entries.append({
            "op": op,
            "variables": item.get("variables", {}),
            "data": result.get("data"),
            "errors": result.get("errors"),
        })
    return entries


def _signed_out(viewer, page) -> bool:
    """Whether the portal turned the session away: its Viewer answer
    names no user, or the page shows the login form."""
    if (isinstance(viewer, dict) and "currentUser" in viewer
            and not viewer["currentUser"]):
        return True
    try:
        return page.locator(LOGIN_FORM_SELECTOR).count() > 0
    except Exception:
        return False


def _resolve_documents_dir(documents_dir: Path | None, bronze_dir: Path) -> Path:
    """The documents dir is a bronze-ROOT sibling of the run dirs, so its
    default derives from --bronze-dir — scoping one scopes the other. The
    sibling name must stay in lockstep with the default `load` parses, or
    documents land where the loader never looks. An explicit
    --documents-dir wins."""
    return (documents_dir if documents_dir is not None
            else bronze_dir / "angellist-documents")


def download_documents(cookies, captures, docs_dir, dry_run):
    """Download the tax documents AccountDocumentsQuery lists — the K-1 PDF +
    structured CSV and the quarterly financial statements — into docs_dir,
    saved with the server's own filename (the same names `login`
    produces). Every listed document is fetched, since only the response
    names its file. A copy of a complete year already on disk is kept as it
    is; an incomplete year's copy (documentType != 'complete', or k1Count <
    totalK1Count, which runs through ~Aug of the following tax year) is
    replaced. Each file is written atomically, so a crash mid-write leaves
    no truncated copy for a later run to keep.

    Browserless cookie GET — the file endpoints accept it but need a fresher
    session than GraphQL does; if the cookie is too stale they return the
    login page, which is detected and reported without failing the run."""
    import gzip
    import urllib.error
    import urllib.request
    from urllib.parse import unquote

    ad = None
    for c in captures:
        if op_name(c.get("op")) == "AccountDocuments":
            ad = ((c.get("data") or {}).get("invest") or {}).get("accountDocuments")
    if not ad:
        log.info("documents: no AccountDocuments query captured — skipping")
        return

    targets = []  # (url, incomplete)
    for t in ad.get("taxDocuments", []):
        incomplete = _is_incomplete(t)
        for key in ("csvUrl", "pdfUrl"):
            if t.get(key):
                targets.append((_abs_url(t[key]), incomplete))
    for f in ad.get("financialDocuments", []):
        if f.get("pdfUrl"):
            targets.append((_abs_url(f["pdfUrl"]), False))

    if dry_run:
        log.info("--dry-run: %d document(s) listed (%d in incomplete years); "
                 "none downloaded", len(targets),
                 sum(1 for _, inc in targets if inc))
        return

    docs_dir = Path(docs_dir)
    docs_dir.mkdir(parents=True, exist_ok=True)
    headers = {
        "cookie": "; ".join(f"{c['name']}={c['value']}" for c in cookies),
        "accept": "*/*", "accept-encoding": "gzip",
        "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:135.0) "
                      "Gecko/20100101 Firefox/135.0",
        "referer": f"{VENTURE}/v/",
    }
    written = kept = 0
    for url, incomplete in targets:
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(url, headers=headers),
                    timeout=120) as resp:
                raw = resp.read()
            if resp.headers.get("content-encoding") == "gzip":
                try:
                    raw = gzip.decompress(raw)
                except Exception:
                    pass
            ct = resp.headers.get("content-type", "")
        except urllib.error.HTTPError as e:
            log.warning("doc fetch failed (HTTP %s): %s", e.code, url)
            continue
        except Exception as e:
            log.warning("doc fetch failed (%r): %s", e, url)
            continue
        if "html" in ct.lower():
            log.warning("tax-doc download hit the login wall — the cookie is too "
                        "stale for the file endpoints (GraphQL still worked). Re-run "
                        "`%s angellist login` to refresh, then download again. "
                        "(%d written before this.)",
                        os.environ.get("WEALTHDB_COLLECT", "wealthdb-collect"), written)
            return
        cd = resp.headers.get("content-disposition", "")
        m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)\"?", cd)
        fname = (unquote(m.group(1)).strip() if m
                 else url.rstrip("/").rsplit("/", 1)[-1])
        dest = docs_dir / fname.replace("/", "_")
        if dest.exists() and not incomplete:
            kept += 1
            continue
        bronze.atomic_write_bytes(dest, raw)
        written += 1
    log.info("documents: %d fetched and written, %d complete copies kept -> %s",
             written, kept, docs_dir)


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--cookies", type=Path, default=DEFAULT_COOKIES,
                   help="BYO cookie JSON from extract_cookies.py. Default: %(default)s.")
    p.add_argument("--bronze-dir", type=Path, default=DEFAULT_BRONZE_DIR,
                   help="A UTC-timestamped run dir is created here per invocation. "
                        "Default: %(default)s.")
    p.add_argument("--documents-dir", type=Path, default=None,
                   help="Where to save downloaded tax documents (K-1 CSV/PDF, "
                        "financial statements). DEFAULT: "
                        "<bronze-dir>/angellist-documents — the bronze-root "
                        "sibling `load` parses.")
    p.add_argument("--settle", type=int, default=8,
                   help="Seconds to wait after each navigation for the SPA's "
                        "GraphQL to fire. Default: %(default)s.")
    p.add_argument("--dry-run", action="store_true",
                   help="Navigate + capture but write no bronze (smoke test).")
    p.add_argument("--debug", action="store_true",
                   help="Save opt-in debug captures INSIDE the bronze run dir "
                        "under <run>/screenshots/: the DOM + screenshot of the "
                        "bootstrap landing and of each LP route (portfolio, "
                        "commitments, taxes, funding) as it settles. These say "
                        "what the SPA rendered when an expected GraphQL op "
                        "never fired — captures.jsonl can only show the ops "
                        "that did. Off by default; never read by load, and "
                        "`prune` reclaims <run>/screenshots/. No-op under "
                        "--dry-run / --check, which write no bronze. Distinct "
                        "from the `explore` verb, whose HAR / trace / click log "
                        "land OUTSIDE bronze under /debug.")
    p.add_argument("--check", action="store_true",
                   help="Probe only whether the BYO session is still accepted by "
                        "the server (bootstrap identity, navigate nothing else, "
                        "write nothing); exit 0 if valid, 1 if stale, 3 if the "
                        "probe cannot tell (no browser, no network, a page that "
                        "is neither the portal nor its login). "
                        "`login` uses this to decide whether a fresh sign-in is "
                        "needed — a cookie can be unexpired yet server-rejected.")
    p.add_argument(
        # The fleet-wide document opt-out. Skips the tax-document fetches,
        # which dominate the run, so one iteration on the captures needn't
        # pay for them.
        "--no-documents", dest="no_documents", action="store_true",
        help="Skip tax-document capture. The captures and run.json are "
             "still written.")
    cli.add_standard_args(p, verb="download", full_history=True)
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose)

    if not args.check:
        cli.warn_lookback_ignored(args.lookback, log,
                                  what="the full AngelList portfolio snapshot")

    if not args.cookies.is_file():
        log.error("cookie jar not found: %s — run `%s angellist login` "
                  "first to lift a session.", args.cookies,
                  os.environ.get("WEALTHDB_COLLECT", "wealthdb-collect"))
        # --check reads a missing jar as a dead session (1); a download
        # that finds none needs a person to sign in first (6).
        return cli.EXIT_FAILED if args.check else cli.EXIT_NEEDS_PERSON
    cookies = json.loads(args.cookies.read_text(encoding="utf-8"))
    log.info("loaded %d BYO cookie(s) from %s", len(cookies), args.cookies)

    # The run dir's slug is fixed here rather than after the walk: --debug
    # captures are written while the browser is still open, and they must
    # land in the same dir the artefacts below eventually do.
    run_dir = bronze.run_dir(args.bronze_dir)

    # --dry-run and --check both write no bronze, so neither has a run dir
    # to capture into; --debug degrades to a warning rather than
    # materialising one for diagnostics alone. Otherwise the dir is created
    # up front: a run that captures nothing (a stale session) is exactly the
    # one worth having screenshots of, and it would never reach the write
    # below. Such a dir holds screenshots and no captures.jsonl, so `load`
    # finds nothing to ingest, and its missing terminal run.json makes it
    # non-complete for `prune` — the same lifecycle as a crash.
    debug_dir: Path | None = None
    if args.debug:
        if args.dry_run or args.check:
            log.warning("--debug: --dry-run / --check write no bronze; "
                        "no captures will be written")
        else:
            run_dir.mkdir(parents=True, exist_ok=True)
            debug_dir = run_dir

    import tempfile
    import shutil
    from camoufox.sync_api import Camoufox

    # Every captured venture/graphql exchange, in arrival order.
    captures: list[dict] = []
    latest_by_op: dict[str, dict] = {}

    def on_response(response) -> None:
        try:
            if not GRAPHQL_RE.search(response.url):
                return
            req = response.request
            if req.method != "POST":
                return
            pd = req.post_data
            if not pd:
                return
            for entry in _exchanges(json.loads(pd), response.json()):
                captures.append(entry)
                latest_by_op[op_name(entry["op"])] = entry
        except Exception as exc:
            log.debug("on_response capture error: %r", exc)

    def wait_for_ops(page, expected: set[str], timeout: int) -> None:
        """Poll until the expected ops are captured or timeout elapses."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if expected <= set(latest_by_op):
                return
            page.wait_for_timeout(500)
        missing = expected - set(latest_by_op)
        if missing:
            log.warning("did not observe op(s) %s within %ds (continuing)",
                        sorted(missing), timeout)

    # The run's own credential. This walk is handed no password — it is
    # handed the lifted session in the BYO cookie file — so the jar is what
    # a capture could leak, and a SPA that echoes its session into a meta
    # tag or a bootstrap script puts it in the markup a capture serialises.
    redact = debugcap.session_redactor(cookies)

    def capture(page, name: str) -> None:
        """Snapshot a route once it has settled. Named so the capture dir
        reads in walk order; a no-op unless --debug supplied a dir."""
        if debug_dir is not None:
            debugcap.capture_page(page, debug_dir, name, log=log,
                                  redact=redact)

    launch.require_browser(Camoufox)
    profile = Path(tempfile.mkdtemp(prefix="angellist-dl-"))
    launched = False
    try:
        with Camoufox(
            persistent_context=True,
            user_data_dir=str(profile),
            os="macos",
            headless=True,
            humanize=False,
            geoip=True,
            block_webrtc=True,
            firefox_user_prefs=launch.firefox_prefs(),
        ) as context:
            launched = True
            context.add_cookies(cookies)
            context.on("response", on_response)
            page = context.new_page()

            # Bootstrap: authenticated /v/login redirects to the venture
            # home and fires ViewerQuery. Derive the slugs from it.
            log.info("bootstrapping identity via %s/v/login", VENTURE)
            try:
                page.goto(f"{VENTURE}/v/login",
                          wait_until="domcontentloaded", timeout=45_000)
            except Exception as exc:
                log.warning("bootstrap goto failed: %s", exc)
            wait_for_ops(page, {VIEWER_OP}, args.settle + 12)
            # The identity gate: an expired cookie or a bot wall renders
            # here, and every later route depends on the slugs this page
            # yields, so it is the first thing worth seeing.
            capture(page, "10-bootstrap")

            viewer = latest_by_op.get(VIEWER_OP, {}).get("data")
            cu = (viewer or {}).get("currentUser") if viewer else None
            if not cu:
                # Fallback: the SPA may have redirected straight onto a
                # slug URL even if ViewerQuery wasn't seen.
                m = re.search(r"/v/([^/]+)/i/([^/]+)", page.url)
                if not m and args.check:
                    if _signed_out(viewer, page):
                        log.error("session stale — the portal turned the saved "
                                  "cookie away; re-run `%s angellist login`.",
                                  os.environ.get("WEALTHDB_COLLECT",
                                                 "wealthdb-collect"))
                        return cli.EXIT_FAILED
                    log.warning("no verdict: neither an identity nor the login "
                                "form appeared (landed on %s). No network, a "
                                "bot wall, or the site is down?", page.url)
                    return cli.EXIT_NO_VERDICT
                if not m:
                    log.error("could not establish identity (no ViewerQuery, "
                              "no slug URL — landed on %s). The session may be "
                              "stale; re-run `%s angellist login`.", page.url,
                              os.environ.get("WEALTHDB_COLLECT", "wealthdb-collect"))
                    return cli.EXIT_NEEDS_PERSON
                user_slug, accounts = m.group(1), [{"slugName": m.group(2)}]
            else:
                user_slug = cu.get("slug")
                accounts = cu.get("investAccounts") or []
            log.info("identity established: %d invest account(s)",
                     len(accounts))

            if args.check:
                # The server accepted the cookie (identity established) — the
                # session is live. Nothing to capture or write.
                log.info("session valid — the saved cookie is still accepted; "
                         "no fresh login needed")
                return cli.EXIT_OK

            # Capture names and log lines carry the account's ordinal, never
            # its slug, which can carry a name: the walk order is what makes
            # the dir and the log legible.
            for n, acct in enumerate(accounts, start=1):
                aslug = acct.get("slugName")
                if not aslug:
                    log.warning("account %d: no slugName, skipping", n)
                    continue
                base = f"{VENTURE}/v/{user_slug}/i/{aslug}"
                log.info("account %d: capturing portfolio", n)
                try:
                    page.goto(f"{base}/portfolio/dashboard",
                              wait_until="domcontentloaded", timeout=45_000)
                except Exception as exc:
                    log.warning("portfolio goto failed for account %d: %s",
                                n, exc)
                wait_for_ops(page, PORTFOLIO_OPS, args.settle + 14)

                # Positions are infinite-scroll paginated; scroll until every
                # page (up to totalCount) has been captured.
                def pos_state():
                    ids, total, more = set(), None, True
                    for c in captures:
                        if op_name(c["op"]) != "PositionsTable":
                            continue
                        conn = (((c.get("data") or {}).get("invest") or {})
                                .get("portfolio", {}) or {}).get("positions") or {}
                        total = conn.get("totalCount", total)
                        more = conn.get("pageInfo", {}).get("hasNextPage", more)
                        for e in conn.get("edges", []):
                            nid = (e.get("node") or {}).get("id")
                            if nid:
                                ids.add(nid)
                    return len(ids), total, more

                last, stale = 0, 0
                for _ in range(60):
                    got, total, more = pos_state()
                    if (total and got >= total) or (not more and got > 0):
                        break
                    if got == last:
                        stale += 1
                        if stale >= 5:
                            break
                    else:
                        stale, last = 0, got
                    try:
                        page.evaluate(SCROLL_JS)
                    except Exception:
                        pass
                    page.wait_for_timeout(1300)
                got, total, more = pos_state()
                log.info("account %d: positions captured %d/%s (hasNextPage=%s)",
                         n, got, total, more)
                # Taken after the scroll loop, so the DOM shows the table as
                # it finally settled — the evidence for a stall that stopped
                # short of totalCount.
                capture(page, f"20-acct{n}-portfolio")

                log.info("account %d: capturing commitments", n)
                try:
                    page.goto(f"{base}/commitments",
                              wait_until="domcontentloaded", timeout=45_000)
                except Exception as exc:
                    log.warning("commitments goto failed for account %d: %s",
                                n, exc)
                wait_for_ops(page, COMMITMENT_OPS, args.settle + 8)
                capture(page, f"30-acct{n}-commitments")

                log.info("account %d: capturing tax-document list", n)
                try:
                    page.goto(f"{base}/taxes-and-documents",
                              wait_until="domcontentloaded", timeout=45_000)
                except Exception as exc:
                    log.warning("taxes goto failed for account %d: %s", n, exc)
                wait_for_ops(page, DOCS_OPS, args.settle + 8)
                capture(page, f"40-acct{n}-taxes")

                log.info("account %d: capturing funding ledger", n)
                try:
                    page.goto(f"{base}/funding-accounts",
                              wait_until="domcontentloaded", timeout=45_000)
                except Exception as exc:
                    log.warning("funding goto failed for account %d: %s", n, exc)
                # The funding-accounts route loads the funding account detail
                # (InvestmentEntity), whose `transactions` is the full
                # dated cash ledger (deposits / withdrawals / investments /
                # disbursements / refunds) — the source of dated cash flows.
                wait_for_ops(page, FUNDING_OPS, args.settle + 10)
                capture(page, f"50-acct{n}-funding")
    except Exception as exc:
        if args.check:
            # A probe that broke off, or a browser that cannot even start,
            # is no session verdict. Exiting 1 here would read as "stale"
            # to the entrypoint and burn a needless by-hand 2FA login;
            # exit 3 (no verdict) so the probe caller can tell the two apart.
            log.error("--check aborted: %s (%s) — not a session verdict",
                      "the probe failed" if launched
                      else "browser failed to launch",
                      debugcap.safe_error(exc))
            return cli.EXIT_NO_VERDICT
        raise
    finally:
        shutil.rmtree(profile, ignore_errors=True)

    # Summary
    import collections
    counts = collections.Counter(c["op"] for c in captures)
    errs = [c for c in captures if c.get("errors")]
    log.info("captured %d GraphQL exchange(s): %s", len(captures), dict(counts))
    if errs:
        log.warning("%d exchange(s) returned GraphQL errors: %s",
                    len(errs), sorted({e["op"] for e in errs}))
    if not captures:
        log.error("nothing captured — session likely invalid. Re-run "
                  "`%s angellist login`.",
                  os.environ.get("WEALTHDB_COLLECT", "wealthdb-collect"))
        return cli.EXIT_NEEDS_PERSON

    if args.no_documents:
        log.info("--no-documents: skipping the tax-document fetches")
    else:
        docs_dir = _resolve_documents_dir(args.documents_dir, args.bronze_dir)
        download_documents(cookies, captures, docs_dir, args.dry_run)

    if args.dry_run:
        log.info("--dry-run: not writing bronze")
        return 0

    # run_dir's slug was fixed before the walk (--debug may already have
    # created it and written captures into it), so this only ensures it
    # exists.
    run_dir.mkdir(parents=True, exist_ok=True)
    # Drop an "in-progress" marker before serialising artefacts, to be
    # atomically overwritten with the terminal manifest below. All GraphQL
    # capture completes in-memory (the `captures` list) before this point,
    # so the in-progress window is brief — it guards a crash during the
    # captures.jsonl write loop: such a dir carries status="in-progress",
    # which `prune` reclaims once quiescent instead of `load` re-ingesting
    # a partial dump. (--dry-run returned above, so it never reaches here
    # and leaves no prunable shell — no status="dry-run" is needed.)
    bronze.atomic_write_json(run_dir / "run.json", {"status": "in-progress"})
    # viewer.json for identity convenience
    if VIEWER_OP in latest_by_op:
        bronze.atomic_write_json(run_dir / "viewer.json",
                                 latest_by_op[VIEWER_OP]["data"])
    # captures.jsonl: every exchange, append-only
    with open(run_dir / "captures.jsonl", "w", encoding="utf-8") as fp:
        for c in captures:
            fp.write(bronze.canonical_json(c) + "\n")
    # Terminal manifest: written LAST, atomically overwriting the
    # in-progress marker in a single rename. status="complete" is the
    # forward signal `prune` keys on. `had_errors` does NOT gate
    # completeness — a dump with GraphQL errors still finished capturing
    # and is a complete dump.
    bronze.atomic_write_json(run_dir / "run.json", {
        "status": "complete",
        "source": "angellist",
        "venture_host": VENTURE,
        "captured_at": run_dir.name,
        "ops": dict(counts),
        "had_errors": bool(errs),
    })
    log.info("bronze written: %s", run_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
