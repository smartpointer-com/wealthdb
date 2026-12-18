#!/usr/bin/env python3
"""
UBS Switzerland e-banking bronze downloader.

Reuses the Playwright session minted by login.py to export:
  - per-portfolio positions CSV    — `button-csvExport`
  - per-account transactions CSV   — `button-csvExport`
  - per-account transactions MT940 — `button-swiftMt940Export`
  - per-portfolio securities transactions — the portfolio transaction
    list's own CSV export, reached through the header's switcher
  - bank-document PDFs             — `/api/v1/digital-banking/files/…`
  - the credit-card surface        — the SPA's own card API (cards.py):
    the roster, each card account's ledger, its billing periods and
    their statement PDFs
  - the cash accounts' interest conditions (rates.py): the SPA's own
    account API responses, and the legacy account pages the browser
    renders for the accounts they miss

Files land in <bronze-dir>/<UTC-timestamp>/<artifact>. Read-only — see
AGENTS.md §1. Per AGENTS.md §2, non-dry-run invocations must be
explicitly authorized.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from collectorkit import bronze, cli, debugcap, launch

import cards  # local module
import landmarks as ubs  # local module
import rates  # local module
# The loader's own reading of an export, which judges a file the walk saved.
from export_load import (  # local module
    LayoutChanged,
    _iter_positions_rows,
    is_cash_export,
)
# The SPA's URL helpers and the walk's pure name and text rules.
# Each name is bound here too, so an importer of download finds it.
from landmarks import (  # noqa: F401
    _href_to_route,
    _origin,
    _build_spa_url,
    _extract_query_param,
)
from names import (  # noqa: F401
    _windows,
    _fmt_dmy,
    _suggest_extension,
    _strip_apikey,
    _exported_portfolio,
    _export_window,
)
# The session login.py mints is the one this walk reuses: same state file,
# same UA (UBS's anti-bot heuristics must see a single session), same
# screenshot convention.
from login import (  # local module
    DEFAULT_STATE_PATH, USER_AGENT, maybe_screenshot,
)

log = logging.getLogger("ubs-web.download")

NAV_TIMEOUT_MS = 60_000
LANDMARK_TIMEOUT_MS = 30_000
DOWNLOAD_TIMEOUT_MS = 60_000
# UBS prepares a positions file on the server, which takes seconds or, at
# times, longer than DOWNLOAD_TIMEOUT_MS: the second try waits this long.
POSITIONS_RETRY_TIMEOUT_MS = 180_000
# The transaction list's chooser is behind two loads, not one: the SPA
# resolves the hash route, and the legacy application it hosts then
# builds its own frame and fetches the list into it. That is slower than
# any single landmark on the SPA's own pages, so it gets its own budget.
PORTFOLIO_SCOPE_TIMEOUT_MS = 90_000
# How long the list takes to come back after the filter is submitted.
PANEL_SETTLE_MS = 2_500
# How long the header's portfolio switcher takes to open or settle.
SWITCHER_SETTLE_MS = 1_000

# The --lookback window resolves through collectorkit.cli (default
# DEFAULT_LOOKBACK_DAYS = 90). Important context for UBS: every
# surface is driven to the resolved window rather than left on its
# own default, because those defaults disagree with each other and
# with the requested window.
# - transactions UI defaults to "Maximum (current year and last 2
#   years)" — left alone it would fetch ~3y on every cron-style run.
# - documents page defaults to last 3 months — left alone it would
#   miss older PDFs on a wider run.

# Minimum window when bisecting either the documents list (999-row
# cap) or the MT940 export (1000-trx cap). If a single day still
# exceeds the cap, give up and warn — manual intervention needed.
WINDOW_MIN_DAYS = 1

# Maximum recursion depth for window-bisect, as an additional safety
# net against infinite recursion if the cap detection logic is wrong.
WINDOW_MAX_DEPTH = 20

# Emit a heartbeat every N document rows inside a window. Without it a
# window of several hundred PDFs logs nothing between its start and its
# end, and a walk that is merely slow reads as a hung one.
PROGRESS_EVERY = 25

# UBS's hard cap on a transaction export, in either format. The MT940
# variant-chooser dialog shows this number explicitly in its info
# banner; exceeding it replaces the chooser with the "max 1000
# transactions" info-only dialog (no Export button). CSV binds to the
# same cap and answers an over-cap click with a dialog of its own
# rather than a file, so both formats bisect their window on it.
TRX_EXPORT_CAP = 1000


# ============================================================
# CLI
# ============================================================

def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--state-path", type=Path, default=DEFAULT_STATE_PATH,
                   help="Path to the Playwright storageState.json minted by "
                        "login.py (default: %(default)s).")
    p.add_argument("--bronze-dir", type=Path, default=Path("/data"),
                   help="Bronze tree root (default: %(default)s, the wrapper's "
                        "/data mount); a UTC-timestamped subdir is created per run.")
    # Shared date-window contract: a single --lookback naming the
    # start of the [start..today] window. The transaction export is
    # clamped to the floor its period popover states (the current month
    # and the last 24 months), so a wider --lookback widens the
    # documents walk, while older cash history comes from the statement
    # PDFs.
    cli.add_standard_args(p, verb="download")
    # Heavy passes are on by default and opted OUT of, per the fleet's
    # CLI contract: a bare `download` pulls everything there is.
    p.add_argument("--no-cards", action="store_true",
                   help="Skip the credit-card surface (roster, ledgers, "
                        "invoices and statement PDFs). Cards are fetched "
                        "by default.")
    p.add_argument("--no-card-statements", action="store_true",
                   help="Fetch the card invoices' figures but not their "
                        "statement PDFs. Narrower than --no-cards: the "
                        "periods and their balances still land, only the "
                        "rendered documents are skipped.")
    p.add_argument("--only", choices=sorted(PASSES), default=None,
                   metavar="PASS",
                   help=(f"Run one pass and skip the rest ({', '.join(sorted(PASSES))}). "
                         "The dump it writes is a partial one and is marked as "
                         "such, so `load` and `prune` treat it as the fragment "
                         "it is; it is for working on a single surface without "
                         "paying for the whole walk."))
    p.add_argument("--dry-run", action="store_true",
                   help="Validate session and selectors; do not export "
                        "anything. Use to confirm the UI hasn't shifted "
                        "before triggering a real run.")
    p.add_argument("--screenshot-dir", default=None, type=Path,
                   help="If set, write a screenshot at each landmark.")
    p.add_argument("--trace", action="store_true",
                   help="Capture a Playwright trace bundle. Requires "
                        "--screenshot-dir; the bundle lands there alongside "
                        "screenshots.")
    p.add_argument("--debug", action="store_true",
                   help="Save opt-in debug captures (DOM + screenshot) INSIDE "
                        "the bronze run dir under <run>/screenshots/: the "
                        "homepage the account and portfolio anchors are "
                        "scraped from, a positions view or an account's "
                        "transactions page that gave no CSV file, the "
                        "documents list once its filters render, and the "
                        "page any account's transaction export or the "
                        "portfolio-transaction pass failed on. Off by default — the captures are "
                        "never read by `load`, and `prune` reclaims "
                        "<run>/screenshots/ from the dumps it keeps. No-op "
                        "under --dry-run, which persists nothing to bronze. "
                        "Distinct "
                        "from --screenshot-dir / --trace, whose per-landmark "
                        "screenshots and trace bundle land in the /debug "
                        "mount, outside bronze.")
    return p.parse_args(argv)


# ============================================================
# Playwright plumbing
# ============================================================

def _new_context(p, state_path: Path):
    if not state_path.is_file():
        raise SystemExit(
            f"No state file at {state_path}. Run login.py first."
        )
    browser = p.chromium.launch(
        headless=True,
        args=launch.chromium_args(
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-blink-features=AutomationControlled",
        ),
    )
    context = browser.new_context(
        storage_state=str(state_path), user_agent=USER_AGENT,
        accept_downloads=True,
    )
    return browser, context


def _verify_session(page) -> None:
    """Navigate to the post-auth landing page and assert the session is
    signed in."""
    page.goto(ubs.LOGIN_ENTRY_URL, wait_until="domcontentloaded")
    # Wait for either the post-auth SPA URL to settle OR the login
    # form to appear. Either way the answer comes in <= 30s.
    try:
        page.wait_for_function(
            "() => /\\/app\\/.*\\/ebanking\\/spa\\.html/.test(location.href) || "
            "      !!document.querySelector('input[name=\"loginalias\"]')",
            timeout=LANDMARK_TIMEOUT_MS,
        )
    except Exception:
        pass
    url = page.url
    if not ubs.is_post_auth_url(url):
        raise SystemExit(
            f"Session is dead (landed at {url}). Re-run login.py."
        )
    log.info("session OK, landed at %s", url)


# ============================================================
# Account enumeration (homepage scrape)
# ============================================================

def enumerate_accounts(page, screenshot_dir: Path | None) -> list[dict]:
    """Return a list of {account_id, kind, route, label} dicts.

    The homepage tile widget renders one anchor per account with a
    `target=…-transactions&accountId=<token>` query in its hash
    route. These are scraped and paired with the visible row text
    (account display string), which UBS partially redacts but is
    enough to confirm correctness in run.json.
    """
    home_url = _build_spa_url(page.url, ubs.ROUTE_HOME)
    page.goto(home_url, wait_until="domcontentloaded")
    # Homepage is busy; wait for at least one transactions anchor
    # to be present rather than relying on networkidle.
    try:
        page.wait_for_selector(ubs.HOME_CASH_ACCOUNT_LINK_SELECTOR,
                               timeout=LANDMARK_TIMEOUT_MS)
    except Exception as e:
        maybe_screenshot(page, screenshot_dir, "home-no-cash-anchors")
        raise SystemExit(
            f"Could not find any cash-account links on the homepage. "
            f"UBS may have redesigned the tile widget. ({e})"
        ) from e
    maybe_screenshot(page, screenshot_dir, "home-rendered")

    # Cash accounts only: the card area is read from its own API
    # (`cards.py`), not from homepage anchors.
    accounts: dict[str, dict] = {}
    rows = page.evaluate(
        """(sel) => Array.from(document.querySelectorAll(sel))
             .map(a => ({
                 href: a.getAttribute('href'),
                 label: (a.closest('[role="region"], section, div') || a.parentElement)
                          ?.innerText?.trim()?.replace(/\\s+/g, ' ')?.slice(0, 200) || '',
             }))""",
        ubs.HOME_CASH_ACCOUNT_LINK_SELECTOR,
    )
    for row in rows:
        href = row["href"] or ""
        account_id = _extract_query_param(href, "accountId")
        if not account_id or account_id in accounts:
            continue
        accounts[account_id] = {
            "account_id": account_id,
            "kind": "cash",
            "route": _href_to_route(href),
            "label": row["label"],
        }
    log.info("discovered %d cash account(s)", len(accounts))
    return list(accounts.values())


# ============================================================
# Per-account transactions export
# ============================================================

def _log_id(account: dict) -> str:
    """An account as a log line names it: the start of its short token.
    The account tokens share a long per-customer prefix, so a slice of
    the token itself tells them apart least."""
    return bronze.short_token(account["account_id"], 8)


def export_transactions(page, account: dict, since: date, until: date,
                        run_dir: Path, screenshot_dir: Path | None, *,
                        capture=lambda _page, _name: None) -> dict:
    """Download CSV + MT940 for one account: one file per format per
    window, and more than one window where the period exceeds the
    1000-transaction export cap. ``capture`` is the run's landmark
    capture, for a CSV export that gives no file."""
    route = account["route"]
    url = _build_spa_url(page.url, route)
    log.info("navigating to transactions for %s account %s",
             account["kind"], _log_id(account))
    # Dismiss any lingering overlay before navigating. A leftover
    # MT940 confirmation dialog (or notification popup, KYC survey,
    # etc.) intercepts clicks on the next page's filter buttons.
    _dismiss_open_overlays(page)
    page.goto(url, wait_until="domcontentloaded")
    _dismiss_open_overlays(page)
    try:
        page.wait_for_selector(ubs.TXN_COUNT_SELECTOR,
                               timeout=LANDMARK_TIMEOUT_MS)
    except Exception:
        maybe_screenshot(page, screenshot_dir, f"txn-no-count-{_log_id(account)}")
        log.warning("transactions count selector did not appear; "
                    "proceeding without explicit readiness")

    out_dir = run_dir / "transactions"
    out_dir.mkdir(parents=True, exist_ok=True)

    # The count over the whole requested window, for run.json and the
    # filtered-view capture. Each export below re-reads it per window.
    _set_transaction_period_custom(
        page, since, until, screenshot_dir, _log_id(account),
    )
    full_count = _read_transaction_count(page)
    maybe_screenshot(page, screenshot_dir, f"txn-filtered-{_log_id(account)}")

    # Both formats bisect on the same export cap.
    csv_paths, _, csv_gaps = _export_with_split(
        page, account, since, until, out_dir, screenshot_dir,
        depth=0, fmt="CSV", export=partial(_export_csv, capture=capture),
    )
    # Nothing reads the MT940 files, so a fault in their half costs that
    # format alone: the CSV files are on disk already.
    try:
        mt940_paths, _, mt940_gaps = _export_with_split(
            page, account, since, until, out_dir, screenshot_dir,
            depth=0, fmt="MT940", export=_export_mt940,
        )
    except Exception as e:  # noqa: BLE001 — one format, not the account
        log.warning("MT940 export failed for %s account %s: %s",
                    account["kind"], _log_id(account), debugcap.safe_error(e))
        mt940_paths, mt940_gaps = [], [(since, until)]

    log.info("exported %s account %s: %s transactions; "
             "csv chunks=%d; mt940 chunks=%d",
             account["kind"], _log_id(account),
             full_count if full_count is not None else "?",
             len(csv_paths), len(mt940_paths))
    if csv_gaps or mt940_gaps:
        log.error("incomplete transaction export for %s account %s: "
                  "csv missing %s; mt940 missing %s. The statement PDFs "
                  "are the only record of those windows, and they carry "
                  "a poorer narrative than the export does.",
                  account["kind"], _log_id(account),
                  _windows(csv_gaps) or "nothing",
                  _windows(mt940_gaps) or "nothing")
    return {
        **account,
        "since": since.isoformat(),
        "until": until.isoformat(),
        "transaction_count": full_count,
        "csv_filenames": [p.name for p in csv_paths],
        "csv_gaps": _windows(csv_gaps),
        "mt940_filenames": [p.name for p in mt940_paths],
        "mt940_gaps": _windows(mt940_gaps),
    }


def _export_with_split(page, account: dict, since: date, until: date,
                       out_dir: Path,
                       screenshot_dir: Path | None,
                       depth: int, fmt: str,
                       export) -> tuple[list[Path], int | None,
                                        list[tuple[date, date]]]:
    """Export one account's transactions, bisecting the window on the
    1000-trx cap. Returns the files written, the transaction count of
    the whole window this call was given, and the windows it could not
    export at all.

    That third value is why this function reports rather than warns.
    An export that yields nothing leaves the account's history to the
    statement-PDF reconstruction, which is a strictly poorer record of
    the same bookings — it prints upper-case and drops every accent a
    payee's name carries. The loss is invisible in the row count, so
    the gap is carried out to the manifest instead of ending in a log
    line nobody reads.

    The count is read from the filtered table BEFORE the export is
    attempted, because over the cap UBS answers the click with an
    info dialog instead of a file: waiting for a download that is
    never produced costs DOWNLOAD_TIMEOUT_MS and yields nothing. The
    format differ only in how they are driven, so `export` is the
    per-window exporter and `fmt` names it in the log.

    Each window goes to the account's address first
    (`_navigate_to_account_fresh`) and then sets its period through the
    popover.
    """
    if depth > WINDOW_MAX_DEPTH:
        log.warning("%s max bisect depth at [%s..%s]; chunk skipped",
                    fmt, since, until)
        return [], None, [(since, until)]
    _navigate_to_account_fresh(page, account)
    applied_since, applied_until = _set_transaction_period_custom(
        page, since, until, screenshot_dir, _log_id(account),
    )
    count = _read_transaction_count(page)
    log.debug("%s window [%s..%s] (applied [%s..%s]) trx count: %s",
              fmt, since, until, applied_since, applied_until, count)
    if count is not None and count > TRX_EXPORT_CAP:
        if (applied_until - applied_since).days < WINDOW_MIN_DAYS:
            log.error("%s cap exceeded in 1-day window [%s..%s] "
                      "(%d trx). Apply additional filters manually.",
                      fmt, applied_since, applied_until, count)
            return [], count, [(applied_since, applied_until)]
        # Bisect within the APPLIED window — UBS may have clamped
        # `since` (or `until`) due to its retention limit, and
        # bisecting the original window would just keep hitting the
        # same clamp on every recursion.
        mid = applied_since + (applied_until - applied_since) // 2
        left, _, left_gaps = _export_with_split(
            page, account, applied_since, mid, out_dir, screenshot_dir,
            depth + 1, fmt, export)
        right, _, right_gaps = _export_with_split(
            page, account, mid + timedelta(days=1), applied_until, out_dir,
            screenshot_dir, depth + 1, fmt, export)
        return left + right, count, left_gaps + right_gaps
    path = export(page, account, out_dir, applied_since, applied_until)
    if path is None:
        return [], count, [(applied_since, applied_until)]
    return [path], count, []


def _navigate_to_docs_fresh(page) -> None:
    """Fresh navigation to the documents page, closing any open
    dialog and waiting for the filter row to render."""
    _dismiss_open_overlays(page)
    url = _build_spa_url(page.url, ubs.ROUTE_DOCUMENTS)
    page.goto(url, wait_until="domcontentloaded")
    _dismiss_open_overlays(page)
    try:
        page.wait_for_selector(ubs.DOC_FILTER_BUTTON_SELECTOR,
                               timeout=LANDMARK_TIMEOUT_MS)
    except Exception:
        pass


def _navigate_to_account_fresh(page, account: dict) -> None:
    """Navigate to the account's transactions URL and wait for the
    count selector to render. Always closes any open dialog first so
    a leftover MT940 confirm doesn't intercept the navigation."""
    _dismiss_open_overlays(page)
    url = _build_spa_url(page.url, account["route"])
    page.goto(url, wait_until="domcontentloaded")
    _dismiss_open_overlays(page)
    try:
        page.wait_for_selector(ubs.TXN_COUNT_SELECTOR,
                               timeout=LANDMARK_TIMEOUT_MS)
    except Exception:
        # Count selector isn't required for the export to work; let
        # the period-set code raise if anything's truly broken.
        pass


def _read_transaction_count(page) -> int | None:
    """Parse the '(NNNN)' count rendered next to the table heading."""
    try:
        text = page.locator(ubs.TXN_COUNT_SELECTOR).first.inner_text(
            timeout=LANDMARK_TIMEOUT_MS,
        )
    except Exception:
        return None
    m = re.search(r"(\d+)", text)
    return int(m.group(1)) if m else None


def _set_transaction_period_custom(page, since: date, until: date,
                                   screenshot_dir: Path | None,
                                   short_id: str) -> tuple[date, date]:
    """Open the Period combobox, switch to Custom, fill from/to.

    Returns the actually-applied (since, until) window. UBS may
    clamp `since` (or `until`) to its accepted range — the
    transactions UI reaches back over the current month and the last 24
    months — and the caller
    needs the clamped values to bisect correctly.
    `short_id` names the account in a screenshot's name (`_log_id`).
    """
    _dismiss_open_overlays(page)
    page.locator(ubs.TXN_PERIOD_FILTER_SELECTOR).first.click()
    _click_custom_radio(page, screenshot_dir, f"txn-custom-radio-missing-{short_id}")
    applied_since, applied_until, _ = _fill_custom_dates(
        page, since, until, screenshot_dir,
        f"txn-date-inputs-missing-{short_id}",
    )
    # Give the table a moment to re-render with the new window.
    page.wait_for_timeout(1500)
    return applied_since, applied_until


def _clamp_dates_to_popover_limit(page, since: date,
                                  until: date) -> tuple[date, date] | None:
    """Inspect the open Period popover for inline date-range errors
    and return clamped `(since, until)` if any are found.

    Returns None if no error is visible (dates are accepted as-is)."""
    try:
        text = page.locator("dialog[open]").first.inner_text(timeout=2000)
    except Exception:
        return None
    new_since, new_until = since, until
    changed = False
    m = ubs.PERIOD_POPOVER_MIN_DATE_RE.search(text)
    if m:
        min_date = datetime.strptime(m.group(1), "%d.%m.%Y").date()
        # "must be LATER than" → first allowed day is min_date + 1.
        candidate = min_date + timedelta(days=1)
        if candidate > new_since:
            new_since = candidate
            changed = True
    m = ubs.PERIOD_POPOVER_MAX_DATE_RE.search(text)
    if m:
        max_date = datetime.strptime(m.group(1), "%d.%m.%Y").date()
        candidate = max_date - timedelta(days=1)
        if candidate < new_until:
            new_until = candidate
            changed = True
    if not changed:
        return None
    if new_since > new_until:
        return None
    return (new_since, new_until)


def _react_fill(locator, value: str) -> None:
    """Set the value of a React-controlled input so React state
    actually updates.

    React tracks its own copy of an input's value via an internal
    `_valueTracker`. Plain DOM `value=...` (which Playwright's
    `fill()` ultimately calls) writes to the element but doesn't
    update the tracker, so React's onChange handler short-circuits
    and the form submits the previous value. The standard fix is to
    call the prototype's native value setter — which bypasses React's
    own descriptor — and then dispatch a bubbling `input` event."""
    locator.evaluate(
        """(el, value) => {
            const proto = Object.getPrototypeOf(el);
            const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
            setter.call(el, '');
            el.dispatchEvent(new Event('input', { bubbles: true }));
            setter.call(el, value);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
        }""",
        value,
    )


def _click_custom_radio(page, screenshot_dir: Path | None,
                        screenshot_label: str) -> None:
    """Click the 'Custom' radio in the open Period popover.

    Scoped to `dialog[open]` so it never picks a `[role="radio"]`
    elsewhere on the page. The Predefined radio is deliberately NOT
    pre-clicked: that auto-stages Maximum (the first predefined
    preset) and Apply then submits Maximum, silently overriding the
    Custom dates typed afterwards.

    Each bisect window goes to its page's address before it opens the
    popover (`_export_with_split`, `_walk_window`).
    """
    try:
        page.locator(
            f'dialog[open] {ubs.PERIOD_POPOVER_CUSTOM_RADIO}'
        ).first.click(timeout=LANDMARK_TIMEOUT_MS)
    except Exception:
        maybe_screenshot(page, screenshot_dir, screenshot_label)
        raise SystemExit(
            "Could not click the 'Custom' radio in the Period popover."
        ) from None
    page.wait_for_timeout(200)


def _fill_custom_dates(page, since: date, until: date,
                       screenshot_dir: Path | None,
                       screenshot_label: str) -> tuple[date, date, bool]:
    """Fill the From/To date inputs in an open Period popover and
    click Apply. Returns the actually-applied (since, until) — which
    may differ from the input if UBS clamps the dates — and whether
    Apply was clicked.

    UBS's Apply button only enables when the form values actually
    differ from the currently-applied filter. If a previous call
    already set the same period, Apply stays disabled — that means
    "no change needed", so the popover is closed instead of waiting
    forever on Apply. A fill the form ignored looks the same; the
    documents walk logs it when the filter's label then does not show
    the period (`_walk_window`).

    Both surfaces render two text inputs with placeholder
    "DD.MM.YYYY"; they are located by placeholder and filled .nth(0) /
    .nth(1). The Apply button is `[data-name="filter-item-submit-
    button"]` on the transactions surface and a plain
    `<button type="submit">` on the documents surface — the data-name
    is preferred, with the submit button as the fallback.
    """
    inputs = page.locator(ubs.PERIOD_POPOVER_DATE_INPUTS)
    try:
        inputs.nth(0).wait_for(state="visible", timeout=LANDMARK_TIMEOUT_MS)
    except Exception:
        maybe_screenshot(page, screenshot_dir, screenshot_label)
        raise SystemExit(
            "Could not find the date inputs in the Period popover."
        ) from None
    n = inputs.count()
    if n < 2:
        maybe_screenshot(page, screenshot_dir, screenshot_label)
        raise SystemExit(
            f"Expected two date inputs in the Period popover, found {n}."
        )
    # UBS's date inputs are React-controlled. Plain Playwright
    # `fill()` updates the DOM value but does NOT trigger React's
    # internal `_valueTracker`, so the DatePicker treats the value
    # as unchanged and Apply stays disabled. This uses the
    # React-native-setter trick (set DOM value via the native
    # property setter, then dispatch input + change events) which
    # is the canonical workaround for React-controlled inputs.
    _react_fill(inputs.nth(0), _fmt_dmy(since))
    _react_fill(inputs.nth(1), _fmt_dmy(until))
    inputs.nth(1).press("Tab")

    # If the popover validation rejects `since` for being too old
    # (UBS caps transactions at the current month and the last 24
    # months), it shows an inline
    # error like "The start date must be later than DD.MM.YYYY".
    # Clamp `since` to the offered minimum and retry — once.
    applied_since, applied_until = since, until
    clamped = _clamp_dates_to_popover_limit(page, since, until)
    if clamped is not None:
        new_since, new_until = clamped
        log.info("popover rejected dates; clamping to [%s..%s]",
                 new_since, new_until)
        _react_fill(inputs.nth(0), _fmt_dmy(new_since))
        _react_fill(inputs.nth(1), _fmt_dmy(new_until))
        inputs.nth(1).press("Tab")
        applied_since, applied_until = new_since, new_until

    # Pick the Apply button. Try the explicit data-name first; fall
    # back to the submit button inside the popover form.
    primary = page.locator(ubs.PERIOD_POPOVER_APPLY_BUTTON_PRIMARY).first
    apply_btn = primary if primary.count() > 0 else \
        page.locator(ubs.PERIOD_POPOVER_APPLY_BUTTON_FALLBACK).first
    # Wait up to a short window for Apply to enable. If it never
    # enables, the popover already shows the requested range — close
    # it and return without erroring.
    try:
        page.wait_for_function(
            "([primarySel, fallbackSel]) => {"
            "  const b = document.querySelector(primarySel)"
            "        || document.querySelector(fallbackSel);"
            "  return b && !b.disabled;"
            "}",
            arg=[ubs.PERIOD_POPOVER_APPLY_BUTTON_PRIMARY,
                 ubs.PERIOD_POPOVER_APPLY_BUTTON_FALLBACK],
            timeout=3000,
        )
    except Exception:
        log.debug("Apply button never enabled — period already set; "
                  "closing popover without applying")
        # Send Escape to close the dialog without applying.
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        return applied_since, applied_until, False
    apply_btn.click(timeout=LANDMARK_TIMEOUT_MS)
    return applied_since, applied_until, True


def _export_csv(page, account: dict, out_dir: Path,
                since: date, until: date, *,
                capture=lambda _page, _name: None) -> Path | None:
    """CSV export — a click downloads the file directly, as long as
    the period is within the export cap. Over it, UBS answers with an
    info dialog and no download ever arrives; the caller bisects the
    window to stay under, and the dialog handling here is the net for
    a cap this code failed to predict. An export that gives no file is
    captured as the page stands, before any dialog is closed.

    The saved file counts only when it is a transactions export: its
    head has an `IBAN:` line. Another file is deleted, and the window
    is a gap. The head's `From:` and `Until:` lines are not compared
    with the window."""
    no_file = f"20-txn-{bronze.short_token(account['account_id'])}-no-csv"
    button = page.locator(ubs.TXN_BUTTON_CSV_SELECTOR).first
    try:
        button.wait_for(state="visible", timeout=LANDMARK_TIMEOUT_MS)
    except Exception:
        log.warning("no CSV export button for %s account %s",
                    account["kind"], _log_id(account))
        capture(page, no_file)
        return None
    try:
        with page.expect_download(timeout=DOWNLOAD_TIMEOUT_MS) as dl_info:
            button.click()
        download = dl_info.value
    except Exception as e:
        log.warning("CSV export click did not produce a download for "
                    "%s account %s over [%s..%s] — likely the "
                    "%d-transaction cap: %s",
                    account["kind"], _log_id(account),
                    since, until, TRX_EXPORT_CAP, e)
        capture(page, no_file)
        # Whatever it opened instead of downloading would intercept
        # the next click, so clear it before handing the page back.
        _dismiss_open_overlays(page)
        return None
    path = _save_download(download, account, out_dir, since, until,
                          default_ext="csv")
    if path is None:
        return None
    if is_cash_export(path.read_text(encoding="utf-8-sig",
                                     errors="replace")):
        return path
    log.warning("the CSV export of %s account %s over [%s..%s] is no "
                "transactions export; it counts as no file",
                account["kind"], _log_id(account), since, until)
    path.unlink()
    return None


def _export_mt940(page, account: dict, out_dir: Path,
                  since: date, until: date) -> Path | None:
    """MT940 export — clicks the button, handles the modal dialog,
    selects the enriched variant, and saves the resulting download.

    UBS opens a `<dialog>` titled "Select the file variant to export"
    with two radios (light / enriched) and an Export button. When
    the period contains more than 1000 transactions, UBS replaces
    the variant chooser with an "A maximum of 1000 transactions can
    be exported" info dialog (Close only); that is detected by the
    Export button being absent, and skipped cleanly.
    """
    _dismiss_open_overlays(page)
    button = page.locator(ubs.TXN_BUTTON_MT940_SELECTOR).first
    if button.count() == 0:
        # MT940 button absent — account doesn't support the format.
        # Should not happen for cash accounts in normal use; bail
        # cleanly so the surrounding flow can record the omission.
        return None
    try:
        button.wait_for(state="visible", timeout=LANDMARK_TIMEOUT_MS)
    except Exception:
        return None
    button.click()
    # Wait for either Export button OR the cap-exceeded info dialog.
    export_btn = page.locator(ubs.MT940_DIALOG_EXPORT_BUTTON).first
    try:
        # The Export button starts disabled; just wait for the
        # element to render (visible state is True even when disabled).
        export_btn.wait_for(state="attached", timeout=LANDMARK_TIMEOUT_MS)
    except Exception:
        # Variant dialog never appeared — most likely the 1000-cap
        # info-only dialog. Try to close it and bail.
        log.warning("MT940 dialog did not show an Export button for "
                    "%s account %s — likely the 1000-transaction cap; "
                    "narrow the period and re-run",
                    account["kind"], _log_id(account))
        _close_mt940_dialog(page)
        return None
    # Select the enriched variant (more fields than the light one).
    # Click the label rather than the native radio — the radio
    # itself is visually hidden, so Playwright's strict visibility
    # check rejects it.
    label = page.locator(ubs.MT940_DIALOG_RADIO_ENRICHED_LABEL).first
    label.wait_for(state="visible", timeout=LANDMARK_TIMEOUT_MS)
    label.click()
    # Wait for Export to become enabled.
    try:
        page.wait_for_function(
            "(sel) => { const b = document.querySelector(sel); "
            "  return b && !b.disabled; }",
            arg=ubs.MT940_DIALOG_EXPORT_BUTTON,
            timeout=LANDMARK_TIMEOUT_MS,
        )
    except Exception:
        log.warning("MT940 Export button did not enable after radio click")
        _close_mt940_dialog(page)
        return None
    # Now Export becomes enabled; click + capture the download.
    try:
        with page.expect_download(timeout=DOWNLOAD_TIMEOUT_MS) as dl_info:
            export_btn.click()
        download = dl_info.value
    except Exception as e:
        log.warning("MT940 Export click did not produce a download: %s", e)
        _close_mt940_dialog(page)
        return None
    return _save_download(download, account, out_dir, since, until,
                          default_ext="mt940")


def _close_mt940_dialog(page) -> None:
    """Best-effort close of an open MT940 modal dialog."""
    for sel in (ubs.MT940_DIALOG_CANCEL_BUTTON, ubs.MT940_DIALOG_CLOSE_BUTTON):
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=2000)
                page.wait_for_timeout(300)
                return
        except Exception:
            continue


def _dismiss_open_overlays(page, max_attempts: int = 3) -> None:
    """Close any open `<dialog>` overlay. Idempotent — silently no-op
    when nothing is open. Used before navigating between accounts so
    a lingering MT940 / KYC / notification popup from the previous
    surface doesn't intercept clicks on the next one."""
    for _ in range(max_attempts):
        try:
            open_count = page.evaluate(
                "() => document.querySelectorAll('dialog[open]').length",
            )
        except Exception:
            return
        if open_count == 0:
            return
        # Try Escape first (closes most native and ARIA-modal dialogs).
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
        except Exception:
            pass
        # If still open, click any Close / Cancel button inside.
        for sel in (
            ubs.MT940_DIALOG_CLOSE_BUTTON,
            f"dialog[open] {ubs.MT940_DIALOG_CANCEL_BUTTON}",
            'dialog[open] button:has-text("Cancel")',
            'dialog[open] button:has-text("Close")',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    loc.click(timeout=1000)
                    page.wait_for_timeout(200)
                    break
            except Exception:
                continue


def _save_download(download, account: dict, out_dir: Path,
                   since: date, until: date, default_ext: str) -> Path | None:
    """Persist a Playwright Download to bronze.

    UBS suggests filenames that may embed the account number; the file
    is renamed to use a hash of the full opaque account-id token plus
    the window bounds. Hashing avoids the long-common-prefix
    collision: UBS account tokens all start with the same ~12-char
    customer prefix, plus a ~22-char depot prefix shared by multiple
    accounts of the same customer, so simple slice-based shortening
    collides silently.

    Returns None, with a warning, when the download was canceled or
    failed before it was saved."""
    short_id = bronze.short_token(account["account_id"])
    ext = _suggest_extension(download.suggested_filename, default_ext)
    window = f"{since:%Y%m%d}_{until:%Y%m%d}"
    out_path = out_dir / f"{account['kind']}_{short_id}_{window}.{ext}"
    try:
        download.save_as(str(out_path))
    except Exception as e:  # noqa: BLE001 — a download that broke off
        log.warning("the %s download of %s account %s could not be saved: "
                    "%s", default_ext, account["kind"], _log_id(account),
                    debugcap.safe_error(e))
        out_path.unlink(missing_ok=True)
        return None
    return out_path


# ============================================================
# Bank documents harvest
# ============================================================

def harvest_documents(page, since: date, until: date, run_dir: Path,
                      context, screenshot_dir: Path | None,
                      capture=lambda _page, _name: None,
                      missing: list[str] | None = None) -> list[dict]:
    """Scrape document URLs across [since, until], paginating
    through the 999-row UBS cap by bisecting the window.

    ``capture(page, name)`` is the run's landmark capture (a no-op without
    ``--debug``): it records the settled documents page, the DOM the
    window-bisect walk reads its counts and rows out of. Documents that
    could not be fetched are counted in ``missing``, and the windows the
    walk could not list are named there (`_walk_window`)."""
    docs_dir = run_dir / "documents"
    docs_dir.mkdir(parents=True, exist_ok=True)
    _dismiss_open_overlays(page)
    docs_url = _build_spa_url(page.url, ubs.ROUTE_DOCUMENTS)
    page.goto(docs_url, wait_until="domcontentloaded")
    _dismiss_open_overlays(page)
    try:
        page.wait_for_selector(ubs.DOC_FILTER_BUTTON_SELECTOR,
                               timeout=LANDMARK_TIMEOUT_MS)
    except Exception:
        maybe_screenshot(page, screenshot_dir, "docs-no-filters")
        capture(page, "30-documents")
        raise SystemExit(
            "Documents page filter buttons did not appear. Session "
            "may have expired, or UBS may have redesigned the page."
        ) from None
    maybe_screenshot(page, screenshot_dir, "docs-rendered")
    capture(page, "30-documents")

    seen_tokens: set[str] = set()
    harvested: list[dict] = []
    gaps: list[str] = []
    _walk_window(page, context, since, until,
                 seen_tokens, harvested, docs_dir, screenshot_dir, depth=0,
                 gaps=gaps)
    log.info("harvested %d documents across [%s..%s]",
             len(harvested), since.isoformat(), until.isoformat())
    failed = len(seen_tokens) - len(harvested)
    if missing is not None:
        if failed:
            missing.append(f"documents: {failed}")
        missing.extend(f"documents: {gap}" for gap in gaps)
    return harvested


def _walk_window(page, context, since: date, until: date,
                 seen_tokens: set[str], harvested: list[dict],
                 docs_dir: Path, screenshot_dir: Path | None,
                 depth: int, *, gaps: list[str]) -> None:
    """Recursive window-bisect against UBS's 999-doc cap.

    Each bisect window goes to the documents address first
    (`_navigate_to_docs_fresh`) and then applies its period filter.

    A window whose documents cannot all be listed is added to `gaps` as
    `<since>..<until>`: one at the cap that cannot be split further,
    and one past the depth limit. Logged only: a period the filter
    neither took nor shows on its label, and, below the cap, a heading
    count that differs from the documents the list shows.
    """
    if depth > WINDOW_MAX_DEPTH:
        log.warning("max window depth reached at [%s..%s]; some "
                    "documents in this window may be missed",
                    since, until)
        gaps.append(f"{since}..{until}")
        return
    log.info("docs window: [%s..%s] depth=%d", since, until, depth)
    _navigate_to_docs_fresh(page)
    applied_since, applied_until, submitted = _apply_docs_period_custom(
        page, since, until, screenshot_dir,
    )
    if (applied_since, applied_until) != (since, until):
        log.info("docs popover clamped to [%s..%s]",
                 applied_since, applied_until)
    if not submitted and not _docs_period_shown(page, applied_since,
                                                applied_until):
        # The list may show a period of its own. Its rows are harvested
        # all the same. The label's form was never seen live, so this
        # does not make the run short.
        log.warning("docs window [%s..%s]: the period filter took no "
                    "change and its label does not show the window",
                    applied_since, applied_until)
    count = _read_doc_count(page)
    log.info("docs window [%s..%s] reports %s rows",
             applied_since, applied_until, count)
    if count is not None and count >= ubs.DOC_LIST_CAP:
        if (applied_until - applied_since).days < WINDOW_MIN_DAYS:
            log.error("999-cap hit at a 1-day window [%s..%s] — UBS is "
                      "returning more than %d docs in a single day. "
                      "Apply additional filters manually.",
                      applied_since, applied_until, ubs.DOC_LIST_CAP)
            gaps.append(f"{applied_since}..{applied_until}")
            return
        mid = applied_since + (applied_until - applied_since) // 2
        _walk_window(page, context, applied_since, mid,
                     seen_tokens, harvested, docs_dir,
                     screenshot_dir, depth + 1, gaps=gaps)
        _walk_window(page, context, mid + timedelta(days=1), applied_until,
                     seen_tokens, harvested, docs_dir,
                     screenshot_dir, depth + 1, gaps=gaps)
        return

    # Below the cap → harvest. Pull every <a href*="/api/v1/digital-
    # banking/files/…">; UBS renders both the document-name link and
    # the trailing download icon as anchors pointing at the same URL,
    # so they are deduplicated by token.
    rows = page.evaluate(
        """(sel) => Array.from(document.querySelectorAll(sel))
             .map(a => ({
                 href: a.getAttribute('href'),
                 label: (a.closest('[role="row"], li, tr, .UWR_ListItem_listItem_VfPXY') || a)
                          ?.innerText?.trim()?.replace(/\\s+/g, ' ')?.slice(0, 240) || '',
             }))""",
        ubs.DOC_LINK_SELECTOR,
    )
    listed = {m.group(1) for row in rows
              if (m := ubs.DOC_FILES_API_URL_RE.match(row["href"] or ""))}
    if count is not None and count != len(listed):
        log.warning("docs window [%s..%s]: the heading counts %d "
                    "document(s), the list shows %d",
                    applied_since, applied_until, count, len(listed))
    page_origin = _origin(page.url)
    new_in_window = 0
    total_rows = len(rows)
    for n, row in enumerate(rows, start=1):
        # A window can hold hundreds of PDFs, each one its own request.
        # Logging only at the window boundary leaves the walk silent for
        # minutes at a stretch, which is indistinguishable from a hang.
        if total_rows >= PROGRESS_EVERY and n % PROGRESS_EVERY == 0:
            log.info("docs window [%s..%s]: %d/%d rows examined",
                     since, until, n, total_rows)
        href = row["href"] or ""
        m = ubs.DOC_FILES_API_URL_RE.match(href)
        if not m:
            continue
        token = m.group(1)
        if token in seen_tokens:
            continue
        seen_tokens.add(token)
        # Resolve relative hrefs against the page's origin.
        abs_url = href if href.startswith("http") else page_origin + href
        meta = _fetch_document(context, abs_url, token, row["label"], docs_dir)
        if meta:
            harvested.append(meta)
            new_in_window += 1
    log.info("docs window [%s..%s] harvested %d new (%d total)",
             since, until, new_in_window, len(harvested))


def _apply_docs_period_custom(page, since: date, until: date,
                              screenshot_dir: Path | None,
                              ) -> tuple[date, date, bool]:
    """Open the docs Period filter, switch to Custom, fill from/to.

    Returns the actually-applied (since, until) — UBS may clamp if
    the dates fall outside the docs retention horizon — and whether
    Apply was clicked (`_fill_custom_dates`)."""
    _dismiss_open_overlays(page)
    page.locator(ubs.DOC_FILTER_BUTTON_SELECTOR).nth(
        ubs.DOC_FILTER_INDEX_PERIOD,
    ).click()
    _click_custom_radio(page, screenshot_dir, "docs-custom-radio-missing")
    applied = _fill_custom_dates(page, since, until, screenshot_dir,
                                 "docs-date-inputs-missing")
    # Give the list a moment to re-render before the scrape.
    page.wait_for_timeout(2000)
    return applied


def _docs_period_shown(page, since: date, until: date) -> bool:
    """Whether the docs Period filter's label shows both dates, in the
    DD.MM.YYYY form the popover takes them in. A label that cannot be
    read reads as not shown."""
    try:
        text = page.locator(ubs.DOC_FILTER_BUTTON_SELECTOR).nth(
            ubs.DOC_FILTER_INDEX_PERIOD).inner_text(timeout=5000)
    except Exception:  # noqa: BLE001 — no label reads as not shown
        return False
    return _fmt_dmy(since) in text and _fmt_dmy(until) in text


def _read_doc_count(page) -> int | None:
    """Parse 'Bank documents (NNN)' — the count rendered next to
    the section heading on the documents page. Returns None if the
    counter has not yet rendered."""
    try:
        node = page.locator("h2,h3").filter(
            has_text=re.compile(r"\(\s*\d+\s*\)"),
        ).first
        text = node.inner_text(timeout=5000)
    except Exception:
        return None
    m = re.search(r"\((\s*\d+)\s*\)", text)
    return int(m.group(1)) if m else None


def _fetch_document(context, href: str, token: str,
                    label: str, docs_dir: Path) -> dict | None:
    """Fetch one PDF and persist it to bronze. Returns metadata or
    None on failure. The PDF is stored under a content-addressed name
    (`<sha256>.pdf`), so an unchanged document lands at the same filename
    every run instead of accreting a fresh per-session-token name each
    re-download. Its logical identity (`content_sha256` + `label`) is
    recorded in the returned metadata for later dedup/skip tooling. The
    caller already dedups by token before calling, and each run writes a
    fresh dir, so there is no pre-fetch skip to preserve.

    The href is the per-row download URL, including a query
    `apikey=<tenant-key>` and `Accept=application/pdf`. Cookies are
    inherited from the Playwright context, so no auth gymnastics."""
    try:
        resp = context.request.get(href, timeout=DOWNLOAD_TIMEOUT_MS)
    except Exception as e:
        # The href carries an apikey in its query and a request error
        # reproduces the whole call log; neither belongs in a log line.
        log.warning("doc fetch failed for token %s: %s",
                    bronze.log_id(token), debugcap.safe_error(e))
        return None
    if not resp.ok:
        log.warning("doc fetch HTTP %d for token %s", resp.status,
                    bronze.log_id(token))
        return None
    body = resp.body()
    if not body or not body.startswith(b"%PDF-"):
        log.warning("doc fetch returned non-PDF for token %s (%d bytes, "
                    "first 8: %r)", bronze.log_id(token), len(body or b""),
                    body[:8])
        return None
    sha = hashlib.sha256(body).hexdigest()
    out_path = docs_dir / f"{sha}.pdf"
    # Two rows in one run can resolve to identical bytes (the same
    # statement reachable under two tokens): same bytes, same path, so a
    # redundant write is a no-op and is skipped.
    if not (out_path.exists() and out_path.stat().st_size == len(body)):
        out_path.write_bytes(body)
    log.debug("wrote %s (%d bytes)", out_path.name, len(body))
    return {
        "token": token,
        "filename": out_path.name,
        "content_sha256": sha,
        "label": label,
        "url": _strip_apikey(href),
        "size_bytes": len(body),
    }


# ============================================================
# Card surface
# ============================================================

def _capture_cards(context, page, apikey_holder: dict, run_dir: Path,
                   since: date, until: date, *, statements: bool) -> dict | None:
    """Capture the card roster, ledgers, invoices and statements.

    Returns the manifest block, or None when the surface could not be
    reached. A card failure never ends the run: the cash exports and the
    document archive are already on disk by this point, and a dump that
    is short one facet and says so beats a dump that does not exist.
    """
    apikey = cards.pick_apikey(apikey_holder)
    if not apikey:
        log.warning("no apikey observed on the SPA's own API calls; "
                    "skipping the card surface. (It is a request header, "
                    "harvested from live traffic — a session that served "
                    "no API call cannot yield one.)")
        return None
    api = cards.CardApi(context, _origin(page.url), apikey)
    try:
        return cards.capture(api, run_dir, since, until, statements=statements)
    except Exception as e:  # noqa: BLE001 — one facet, not the run
        # Not log.exception: a request client's traceback re-renders its
        # call log, which carries the api key and the session cookie.
        log.warning("card capture failed: %s", debugcap.safe_error(e))
        return {"error": debugcap.safe_error(e)}


# ============================================================
# Interest conditions
# ============================================================

def _capture_rates(page, run_dir: Path, accounts: list[dict],
                   screenshot_dir: Path | None) -> dict:
    """Capture each cash account's interest conditions.

    Returns the manifest block. A failure is recorded in it and never
    ends the run, as with the card pass: the passes before it are on
    disk already.
    """
    try:
        surface = rates.Surface(
            page=page, origin=_origin(page.url),
            spa_url=lambda route: _build_spa_url(page.url, route),
            open_legacy=lambda: open_legacy_rates(page),
            shot=lambda name: maybe_screenshot(page, screenshot_dir, name))
        return rates.capture(surface, run_dir, accounts)
    except Exception as e:  # noqa: BLE001 — one facet, not the run
        msg = rates.error_text(e)
        log.warning("rate capture failed: %s", msg)
        return {"error": msg}


def open_legacy_rates(page):
    """Open the legacy asset view as the SPA does; return the frame it
    renders the legacy entry in.

    The portfolio overview's "Structure" menu opens "Account balances",
    which frames the entry. The SPA resolves the portfolio from the
    fixed route itself; the frame's `src` is checked, never built.
    """
    page.goto(_build_spa_url(page.url, ubs.ROUTE_ASSET_VIEW),
              wait_until="domcontentloaded")
    page.locator(ubs.ASSET_VIEW_STRUCTURE_MENU_SELECTOR).first.click(
        timeout=LANDMARK_TIMEOUT_MS)
    page.locator(ubs.ASSET_VIEW_ACCOUNT_BALANCES_SELECTOR).first.click(
        timeout=LANDMARK_TIMEOUT_MS)
    el = page.locator(ubs.ASSET_VIEW_LEGACY_FRAME_SELECTOR).first
    src = el.get_attribute("src", timeout=LANDMARK_TIMEOUT_MS)
    if not src:
        raise RuntimeError("the account balances view frames no entry")
    if rates.refuse_request("GET", src) is not None:
        raise RuntimeError("the account balances view frames another page")
    frame = el.element_handle(timeout=LANDMARK_TIMEOUT_MS).content_frame()
    if frame is None:
        raise RuntimeError("the account balances view frames no entry")
    # The frame starts blank; it is the entry once it has navigated.
    frame.wait_for_url(
        lambda url: urlsplit(url).path == ubs.LEGACY_DISPATCHER_PATH,
        timeout=LANDMARK_TIMEOUT_MS)
    frame.wait_for_load_state("load", timeout=LANDMARK_TIMEOUT_MS)
    return frame


# ============================================================
# run.json writing
# ============================================================

def write_run_json(run: bronze.Run, since: date, until: date,
                   results: dict, only: str | None = None,
                   missing: list[str] | None = None) -> None:
    """Write the terminal manifest from each pass's result, keyed by the
    pass's run.json key (`Pass.key`). A pass that did not run, or failed
    in isolation, leaves its key out of `results`, and its list reads as
    empty. The card and rate blocks are written only when their pass
    returned one, and `missing` only when the walk missed something
    (`_Walk.missing`).

    The terminal status: this function is only reached at the end of a
    real walk (--dry-run writes no bronze at all — see _open_run). The
    atomic write overwrites the "in-progress" marker dropped at run-dir
    creation. A walk that ran one pass covers one surface, and saying
    "complete" of it would tell every reader the others were looked at
    and found empty, so it finalizes as "partial"; `load` reads it and
    `prune` keeps it (load.PARTIAL_STATUS)."""
    accounts = results.get("transactions", [])
    documents = results.get("documents", [])
    positions = results.get("positions", [])
    portfolio_transactions = results.get("portfolio_transactions")
    cards_meta = results.get("cards")
    rates_meta = results.get("rates")
    payload = {
        "dump_started_at": run.dir.name,
        **({"partial_pass": only} if only is not None else {}),
        # The `dry_run` bool is kept because the statusless-manifest
        # fallback classifies on it (load.legacy_manifest_is_complete).
        "dry_run": False,
        # One window for the whole run: transactions, documents and
        # positions are all fetched over it. (Dumps predating the single
        # --lookback flag carry a separate since/until on each block.)
        "window": {
            "since": since.isoformat(),
            "until": until.isoformat(),
        },
        "transactions": {
            "accounts": accounts,
        },
        # The managed portfolios' own movements, one export per
        # portfolio scope. Absent when the pass did not run or failed.
        **({"portfolio_transactions": {
            "count": len(portfolio_transactions),
            "items": portfolio_transactions,
        }} if portfolio_transactions is not None else {}),
        "documents": {
            "count": len(documents),
            "items": documents,
        },
        "positions": {
            "captured_at": bronze.ts_slug(),
            "count": len(positions),
            "items": positions,
        },
        # None when --no-cards was passed or the surface was unreachable;
        # a reader tells "not fetched" from "fetched and empty" by the
        # key being absent rather than by an empty account list.
        **({"cards": cards_meta} if cards_meta is not None else {}),
        # The rate pass: which accounts each surface was asked for, which
        # answered, and which legacy rows the account API already
        # covered. Absent when the pass did not run.
        **({"rates": rates_meta} if rates_meta is not None else {}),
        **({"missing": missing} if missing else {}),
    }
    run.finish(payload,
               status=bronze.COMPLETE_STATUS if only is None else "partial")


def _open_run(bronze_dir: Path, dry_run: bool) -> bronze.Run:
    """Open the bronze run and drop the "in-progress" marker.

    Real run: create a fresh UTC-timestamped run dir under `bronze_dir`
    (made if missing), and atomically write ``run.json`` with
    ``status="in-progress"`` up front — so a walk that crashes before
    ``write_run_json`` leaves a non-complete dump that `load` skips and
    `prune` reclaims.

    Dry-run: create NOTHING under `bronze_dir`; the run's ``dir`` is
    ``None``. A dry-run is the read-only walk (AGENTS.md §2) and must
    persist nothing to bronze, not even a `run.json` shell.
    """
    if dry_run:
        log.info(
            "dry-run: nothing written to bronze (--bronze-dir %s untouched)",
            bronze_dir)
        return bronze.open_run(bronze_dir, dry_run=True)
    run = bronze.open_run(bronze_dir, exist_ok=False)
    log.info("bronze dir: %s", run.dir)
    return run


# ============================================================
# Positions snapshot
# ============================================================

def export_positions(page, run_dir: Path,
                     screenshot_dir: Path | None, *,
                     capture=lambda _page, _name: None,
                     missing: list[str] | None = None) -> list[dict]:
    """Download positions.csv per portfolio.

    UBS's positions page renders ONE portfolio at a time, or the
    default view (`preselectFirstPortfolio=true`). The walk enumerates
    (portfolioUid, bankingRelationId) pairs from the homepage and
    downloads one CSV per portfolio.

    The default view is pulled even when portfolioUids are known: UBS
    may file a number of customer-facing cash accounts under a synthetic
    catch-all portfolio code there rather than under a named portfolio,
    and skipping it leaves those accounts entirely out of silver.

    A view's file counts only when it is a positions export, and, for a
    portfolio's own view, when it names other portfolios than every
    other portfolio view's file (`_positions_identity`). A file that
    fails either check is deleted. After a view without a file, the
    document is loaded anew (`_reload_document`), so an export still
    under way cannot arrive at the next view. Such a view is captured
    (``capture``, the run's landmark capture) and tried once more after
    the others, with a longer wait. One that gives none then either is
    named in ``missing``. So is a homepage without portfolio links whose
    default view holds a security."""
    out_dir = run_dir / "positions"
    out_dir.mkdir(parents=True, exist_ok=True)
    portfolios = _enumerate_portfolios(page, screenshot_dir)
    # Each view: its label in the log, its route, its file, its ids.
    views = [("default", ubs.ROUTE_POSITIONS_DEFAULT, "positions.csv", {})]
    for p in portfolios:
        short = bronze.short_token(p["portfolio_uid"])
        views.append((short, ubs.positions_url_for_portfolio(
            p["portfolio_uid"], p["banking_relation_id"]),
            f"positions_{short}.csv", p))
    if portfolios:
        log.info("discovered %d portfolio(s) on homepage", len(portfolios))
    else:
        log.warning("no portfolioUid anchors found on homepage — "
                    "default view is the only positions snapshot")
    got: dict[str, dict] = {}
    identities: dict[str, frozenset[str] | str] = {}
    holds_a_security = False
    for timeout_ms in (DOWNLOAD_TIMEOUT_MS, POSITIONS_RETRY_TIMEOUT_MS):
        for label, route, filename, ids in views:
            if label in got:
                continue
            meta = _download_positions_csv(
                page, route, out_dir, filename=filename, label=label,
                screenshot_dir=screenshot_dir, capture=capture,
                timeout_ms=timeout_ms)
            rows = _positions_rows(out_dir / filename) if meta else None
            if meta and rows is None:
                log.warning("positions %s: the file is no positions "
                            "export; deleted", label)
            elif meta and ids:
                identity = _positions_identity(out_dir / filename, rows)
                if identity in identities.values():
                    log.warning("positions %s: the file names the "
                                "portfolios of another view; deleted",
                                label)
                    rows = None
                else:
                    identities[label] = identity
            if rows is None:
                if meta:
                    (out_dir / filename).unlink(missing_ok=True)
                _reload_document(page)
                continue
            got[label] = {**meta, **ids}
            holds_a_security |= any(row["ISIN"] for row in rows)
        # With no portfolio on the homepage there may be no positions.
        if len(got) == len(views) or not portfolios:
            break
        log.info("trying %d positions view(s) again, for up to %d s each",
                 len(views) - len(got), POSITIONS_RETRY_TIMEOUT_MS // 1000)
    if missing is not None:
        if portfolios:
            missing.extend(f"positions: {label}" for label, *_ in views
                           if label not in got)
        elif holds_a_security:
            # A login whose default view holds a security has a
            # portfolio, so the homepage's links were not found.
            missing.append("positions: no portfolio links on the homepage")
    return [got[label] for label, *_ in views if label in got]


def _positions_rows(path: Path) -> list[dict] | None:
    """The holding rows of a saved positions export, or None when the
    file is no positions export: empty, or opening with another head."""
    if path.stat().st_size == 0:
        return None
    try:
        return list(_iter_positions_rows(path))
    except (LayoutChanged, UnicodeDecodeError):
        return None


def _positions_identity(path: Path,
                        rows: list[dict]) -> frozenset[str] | str:
    """What tells one portfolio's positions export from another's: the
    portfolios its rows name, or, when no row names one, the hash of
    its bytes."""
    named = frozenset(row["Portfolio"] for row in rows if row["Portfolio"])
    return named or hashlib.sha256(path.read_bytes()).hexdigest()


def _reload_document(page) -> None:
    """Load the app anew at its homepage, by way of a blank page. The
    views are routes of one document, so leaving it is what ends an
    export the last view started."""
    home_url = _build_spa_url(page.url, ubs.ROUTE_HOME)
    page.goto("about:blank")
    page.goto(home_url, wait_until="domcontentloaded")


def _enumerate_portfolios(page,
                          screenshot_dir: Path | None) -> list[dict]:
    """Scrape (portfolioUid, bankingRelationId) pairs from homepage."""
    _dismiss_open_overlays(page)
    home_url = _build_spa_url(page.url, ubs.ROUTE_HOME)
    page.goto(home_url, wait_until="domcontentloaded")
    try:
        page.wait_for_selector(ubs.HOME_PORTFOLIO_LINK_SELECTOR,
                               timeout=LANDMARK_TIMEOUT_MS)
    except Exception:
        maybe_screenshot(page, screenshot_dir, "home-no-portfolio-anchors")
        return []
    rows = page.evaluate(
        """(sel) => Array.from(document.querySelectorAll(sel))
             .map(a => a.getAttribute('href'))
             .filter(h => h)""",
        ubs.HOME_PORTFOLIO_LINK_SELECTOR,
    )
    seen: set[tuple[str, str]] = set()
    portfolios: list[dict] = []
    for href in rows:
        uid = _extract_query_param(href, "portfolioUid")
        rel = _extract_query_param(href, "bankingRelationId")
        if not uid or not rel:
            continue
        key = (uid, rel)
        if key in seen:
            continue
        seen.add(key)
        portfolios.append({"portfolio_uid": uid, "banking_relation_id": rel})
    return portfolios


def _download_positions_csv(page, hash_route: str, out_dir: Path,
                            filename: str, label: str,
                            screenshot_dir: Path | None, *,
                            capture, timeout_ms: int) -> dict | None:
    """Navigate to a positions page (default or per-portfolio) and
    save its CSV to `out_dir/filename`. The button stays disabled, with a
    spinner, while UBS prepares the file: `timeout_ms` is the wait."""
    _dismiss_open_overlays(page)
    url = _build_spa_url(page.url, hash_route)
    log.info("navigating to positions: %s", label)
    page.goto(url, wait_until="domcontentloaded")
    _dismiss_open_overlays(page)
    csv_btn = page.locator(ubs.POSITIONS_BUTTON_CSV_SELECTOR).first
    try:
        csv_btn.wait_for(state="visible", timeout=LANDMARK_TIMEOUT_MS)
    except Exception:
        maybe_screenshot(page, screenshot_dir, f"positions-{label}-no-csv-button")
        log.warning("positions CSV button did not appear for %s; skipping", label)
        capture(page, f"15-positions-{label}-no-csv")
        return None
    maybe_screenshot(page, screenshot_dir, f"positions-{label}-rendered")
    out_path = out_dir / filename
    try:
        with page.expect_download(timeout=timeout_ms) as dl_info:
            csv_btn.click()
        dl_info.value.save_as(str(out_path))
    except Exception as e:
        log.warning("positions CSV click did not produce a download (%s): %s",
                    label, debugcap.safe_error(e))
        out_path.unlink(missing_ok=True)
        capture(page, f"15-positions-{label}-no-csv")
        return None
    log.info("positions CSV saved: %s (%d bytes)",
             out_path.name, out_path.stat().st_size)
    return {
        "filename": out_path.name,
        "size_bytes": out_path.stat().st_size,
        "captured_at": bronze.ts_slug(),
    }


# ============================================================
# Portfolio securities transactions
# ============================================================

def export_portfolio_transactions(page, run_dir: Path,
                                  since: date, until: date,
                                  screenshot_dir: Path | None, *,
                                  missing: list[str] | None = None,
                                  ) -> list[dict]:
    """Download every managed portfolio's securities transactions.

    The cash pass above reaches only the accounts the homepage files as
    cash tiles. A managed portfolio's own movements — its trades, and
    the corporate actions against its holdings — are on the separate
    surface `landmarks.securities_transactions_url_for_portfolio` names,
    a legacy application the SPA hosts in child frames.

    It is reached THROUGH the portfolio overview rather than directly:
    both are hash routes on the same bundle, but arriving at the list
    cold leaves those frames unbuilt, and the walk sees a route that
    rendered with nothing in it.

    The route carries one `portfolioUid`. The homepage does not link
    every portfolio, so the pass reaches them all through the switcher
    in the SPA's header. Each is exported under the window this walk
    asks for, and a portfolio already harvested is not kept twice: the
    switcher also lists consolidated views, which report the same
    bookings under an id of their own. Which portfolio an export holds
    is read off the export itself, so the decision is made before
    anything is written.

    Named in ``missing``: a homepage without portfolio links, unless
    the run's default positions view holds no security; and the views
    whose switch or export failed. So are the repeats when the homepage
    links more than one portfolio and every export named the same one:
    the switch then did not take."""
    out_dir = run_dir / "portfolio_transactions"
    out_dir.mkdir(parents=True, exist_ok=True)
    portfolios = _enumerate_portfolios(page, screenshot_dir)
    if not portfolios:
        log.warning("no portfolioUid anchors on the homepage; the portfolio "
                    "transaction surface cannot be opened")
        if missing is not None and not _holds_no_security(run_dir):
            missing.append("portfolio-transactions: no portfolio")
        return []
    anchor = portfolios[0]
    _dismiss_open_overlays(page)
    page.goto(_build_spa_url(page.url, ubs.portfolio_overview_url_for_portfolio(
        anchor["portfolio_uid"], anchor["banking_relation_id"])),
        wait_until="domcontentloaded")
    route = ubs.securities_transactions_url_for_portfolio(
        anchor["portfolio_uid"], anchor["banking_relation_id"])
    page.goto(_build_spa_url(page.url, route), wait_until="domcontentloaded")

    titles = _portfolio_switcher_options(page)
    if not titles:
        log.warning("the portfolio switcher offered nothing; only the "
                    "portfolio this route names is harvested")
        titles = [None]
    else:
        log.info("the switcher offers %d portfolio(s)", len(titles))
    results: list[dict] = []
    harvested: set[str] = set()
    failed = repeats = 0
    for title in titles:
        if title is not None and not _switch_portfolio(page, title):
            failed += 1
            continue
        fetched = _fetch_portfolio_transactions_csv(page, since, until)
        if fetched is None:
            failed += 1
            continue
        body, portfolio, covered = fetched
        # The switcher lists the relationship and the consolidated views
        # beside the real portfolios, and those answer for a portfolio
        # already fetched. What came back says which it was; the copy
        # already kept stays as it is.
        if portfolio and portfolio in harvested:
            log.info("the export names a portfolio already fetched")
            repeats += 1
            continue
        if portfolio:
            harvested.add(portfolio)
        # An export that names no portfolio is filed under the route and
        # the switcher entry it came from, so two of them cannot collide.
        scope = portfolio or "|".join(p for p in (route, title) if p)
        results.append(_save_portfolio_transactions(
            out_dir, body, portfolio, covered, scope))
    # A repeat is normal for a consolidated view. Every export naming
    # one portfolio while the homepage links more is not.
    if not (repeats and len(results) == 1 and harvested
            and len({p["portfolio_uid"] for p in portfolios}) > 1):
        repeats = 0
    if missing is not None and failed + repeats:
        missing.append(f"portfolio-transactions: {failed + repeats} of "
                       f"{len(titles)} views")
    return results


def _holds_no_security(run_dir: Path) -> bool:
    """Whether the run's default positions view was saved and holds no
    security: a login with cash accounts alone."""
    path = run_dir / "positions" / "positions.csv"
    rows = _positions_rows(path) if path.is_file() else None
    return rows is not None and not any(row["ISIN"] for row in rows)


def _portfolio_switcher_options(page) -> list[str]:
    """The portfolios the header's switcher offers, by their titles.

    They exist only while it is open, so it is opened to read them and
    closed again — leaving it open would cover the list underneath."""
    try:
        page.click(ubs.PORTFOLIO_SWITCHER_BUTTON, timeout=LANDMARK_TIMEOUT_MS)
        page.wait_for_timeout(SWITCHER_SETTLE_MS)
        titles = page.eval_on_selector_all(
            ubs.PORTFOLIO_SWITCHER_ITEM,
            "els => els.map(e => (e.innerText || '').trim()).filter(Boolean)")
        page.keyboard.press("Escape")
        page.wait_for_timeout(SWITCHER_SETTLE_MS)
    except Exception as e:  # noqa: BLE001
        log.warning("could not read the portfolio switcher (%s)",
                    debugcap.safe_error(e))
        return []
    # The first option is the banking relationship the portfolios hang
    # from, which is not one of them.
    return list(dict.fromkeys(titles))[1:]


def _switch_portfolio(page, title: str) -> bool:
    """Put the SPA on one portfolio, through the header's switcher."""
    try:
        page.click(ubs.PORTFOLIO_SWITCHER_BUTTON, timeout=LANDMARK_TIMEOUT_MS)
        page.wait_for_timeout(SWITCHER_SETTLE_MS)
        page.click(f'{ubs.PORTFOLIO_SWITCHER_ITEM}:text-is("{title}")',
                   timeout=LANDMARK_TIMEOUT_MS)
        # Switching rebuilds the legacy frames under the route, which is
        # what the filter panel and the export are then found in.
        page.wait_for_timeout(PANEL_SETTLE_MS)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("could not switch to a portfolio (%s)",
                    debugcap.safe_error(e))
        return False


def _fetch_portfolio_transactions_csv(
        page, since: date, until: date,
) -> tuple[bytes, str | None, tuple[str, str] | None] | None:
    """The loaded portfolio's transactions over [since..until], as
    `(body, portfolio, covered)`: the CSV, the portfolio its first row
    names, and the period its footer states. None when nothing usable
    came back.

    The window is set through the filter panel and the file taken from
    the list's own CSV button, because the surface answers an export
    from the list it is showing rather than from anything a request
    restates — a reconstructed request is answered with the rendered
    page however faithfully it is built.

    The answer states the period it covers, and that is checked: a
    window that was not applied comes back as the list's own default,
    which would otherwise be stored as though it were the answer. A
    start later than asked for is different — that is the archive's
    floor, and what it returns is real."""
    if not _apply_portfolio_window(page, since, until):
        return None
    body = _click_portfolio_export(page)
    if body is None:
        return None
    text = body.decode("utf-8-sig", errors="replace")
    if not text.lstrip().startswith("Valuation date;"):
        log.warning("the portfolio export produced %d bytes that are not the "
                    "CSV header; skipping", len(body))
        return None
    covered = _export_window(text)
    if covered and covered[1] != _fmt_dmy(until):
        log.warning("portfolio export covers %s..%s but %s..%s was requested; "
                    "the period was not applied, so the file is not kept",
                    covered[0], covered[1], _fmt_dmy(since), _fmt_dmy(until))
        return None
    if covered and covered[0] != _fmt_dmy(since):
        log.info("portfolio archive begins %s; requested %s",
                 covered[0], _fmt_dmy(since))
    return body, _exported_portfolio(text), covered


def _save_portfolio_transactions(out_dir: Path, body: bytes,
                                 portfolio: str | None,
                                 covered: tuple[str, str] | None,
                                 scope: str) -> dict:
    """Write one portfolio export as `transactions_<short_token(scope)>.csv`
    and return its run.json entry."""
    out_path = out_dir / f"transactions_{bronze.short_token(scope)}.csv"
    out_path.write_bytes(body)
    log.info("portfolio transactions saved: %s (%d bytes)",
             out_path.name, len(body))
    return {
        "filename": out_path.name,
        "portfolio": portfolio,
        "size_bytes": len(body),
        "covered_from": covered[0] if covered else None,
        "covered_to": covered[1] if covered else None,
        "captured_at": bronze.ts_slug(),
    }


def _apply_portfolio_window(page, since: date, until: date) -> bool:
    """Put the transaction list on a window, through its own panel.

    The panel is a form in a frame of its own, and the fields carrying
    the window exist only there — so the window is set by filling them
    and submitting, and the page's own script builds the post. The
    surface then keeps that period for the portfolio until it is set
    again, which is also why an export never has to restate it.

    Works on the list the page is already showing. Re-navigating to the
    route here would undo the switch that put it on this portfolio: the
    route carries one `portfolioUid`. The homepage does not link every
    portfolio, so the pass reaches them all through the switcher."""
    deadline = time.monotonic() + PORTFOLIO_SCOPE_TIMEOUT_MS / 1000
    panel = None
    while time.monotonic() < deadline and panel is None:
        for frame in page.frames:
            try:
                if frame.query_selector(ubs.TXN_FILTER_DATE_FROM):
                    panel = frame
                    break
            except Exception:  # noqa: BLE001 — a frame can navigate mid-read
                continue
        if panel is None:
            page.wait_for_timeout(500)
    if panel is None:
        log.warning("the filter panel never appeared; the window cannot be set")
        return False
    try:
        # Manual mode, which is what makes the dates count at all. The
        # radio is styled invisible, so it can be neither clicked nor
        # checked: it is set directly, and the panel's own transition —
        # which only reveals the fields — is run around it.
        panel.evaluate(_PANEL_MANUAL_MODE, ubs.TXN_FILTER_MANUAL_RADIO)
        # The panel is rendered twice, in the header and the sidebar,
        # and the button submits the FIRST form in the document. So the
        # fields filled are that form's own: filling the other copy
        # submits dates nobody touched, which the surface reads as no
        # period at all.
        if not panel.evaluate(_PANEL_MARK_DATE_FIELDS):
            log.warning("the submitted filter form carries no date fields")
            return False
        # Typed, not assigned: these are date-picker widgets that keep
        # their own value, and a value written onto the element changes
        # what the page shows and nothing the submission reads.
        panel.fill(_PANEL_FROM_MARK, _fmt_dmy(since))
        panel.fill(_PANEL_TO_MARK, _fmt_dmy(until))
        # Filling can clear the radio, so it is re-asserted at the last
        # moment before the form goes.
        panel.evaluate(_PANEL_MANUAL_MODE, ubs.TXN_FILTER_MANUAL_RADIO)
        panel.evaluate(_PANEL_SUBMIT)
    except Exception as e:  # noqa: BLE001
        log.warning("could not set the window (%s)", debugcap.safe_error(e))
        return False
    # The submit navigates the list frame in place; the export that
    # follows is answered from what it then holds.
    page.wait_for_timeout(PANEL_SETTLE_MS)
    return True


# Attributes the walk puts on the two date fields of the form that will
# actually be submitted, so they can be typed into by selector.
_PANEL_FROM_MARK = "[data-wdb-from]"
_PANEL_TO_MARK = "[data-wdb-to]"

_PANEL_MANUAL_MODE = """(sel) => {
    const radio = document.querySelector(sel);
    if (radio) radio.checked = true;
    if (typeof setToManual === 'function') setToManual();
    if (radio) radio.checked = true;
}"""

_PANEL_MARK_DATE_FIELDS = """() => {
    const submit = document.getElementsByName('filterSubmitButton')[0];
    const form = submit && submit.closest('form');
    if (!form) return false;
    const dates = form.querySelectorAll('input[data-date-format]');
    if (dates.length < 2) return false;
    dates[0].setAttribute('data-wdb-from', '1');
    dates[1].setAttribute('data-wdb-to', '1');
    return true;
}"""

_PANEL_SUBMIT = """() => {
    document.getElementsByName('filterSubmitButton')[0].click();
}"""


def _click_portfolio_export(page) -> bytes | None:
    """The list's own CSV export, as the file it produces."""
    frame = None
    deadline = time.monotonic() + LANDMARK_TIMEOUT_MS / 1000
    while time.monotonic() < deadline and frame is None:
        for candidate in page.frames:
            try:
                if candidate.query_selector(ubs.TXN_EXPORT_CSV_BUTTON):
                    frame = candidate
                    break
            except Exception:  # noqa: BLE001 — a frame can navigate mid-read
                continue
        if frame is None:
            page.wait_for_timeout(500)
    if frame is None:
        log.warning("the transaction list offered no CSV export")
        return None
    try:
        with page.expect_download(timeout=DOWNLOAD_TIMEOUT_MS) as info:
            frame.click(ubs.TXN_EXPORT_CSV_BUTTON)
        return Path(info.value.path()).read_bytes()
    except Exception as e:  # noqa: BLE001
        log.warning("the export produced no download (%s)",
                    debugcap.safe_error(e))
        return None


# ============================================================
# Main
# ============================================================

@dataclass(frozen=True)
class Pass:
    """One pass of the walk.

    `plan` gives the dry-run sentence for a real run with these flags and
    this many cash accounts, or None when the flags skip the pass. `run`
    makes the export, and write_run_json writes its result as the block
    under `key`. A failure of an `isolated` pass is
    logged and captured as `failure_capture`, and the walk goes on. Any
    other failure ends the walk, and no manifest is written.
    """

    name: str       # the --only word
    key: str        # its run.json block (write_run_json)
    plan: Callable[[argparse.Namespace, int], str | None]
    run: Callable[[_Walk], object]
    isolated: bool = False
    failure_capture: str = ""


@dataclass(frozen=True)
class _Walk:
    """What the passes of one real run share."""

    args: argparse.Namespace
    page: object
    context: object
    run_dir: Path
    since: date
    until: date
    accounts: list[dict]
    apikey_holder: dict
    capture: Callable
    # What a pass asked for and did not get: a positions view, a cash
    # account, a portfolio's transactions, documents.
    missing: list[str] = field(default_factory=list)


def _run_transactions(w: _Walk) -> list[dict]:
    """Each cash account's transaction export. One account's failure is
    logged, captured and named in the walk's `missing`, and the walk
    goes on to the next."""
    txn_results: list[dict] = []
    for account in w.accounts:
        try:
            meta = export_transactions(
                w.page, account, w.since, w.until, w.run_dir,
                w.args.screenshot_dir, capture=w.capture,
            )
            txn_results.append(meta)
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("transactions export failed for %s "
                          "account %s: %s",
                          account["kind"],
                          _log_id(account), e)
            # Failure path only: the page is still on the
            # surface that raised, so this is the DOM the
            # failing step saw. One capture per account
            # would bury it. Named by the sha256 prefix the
            # export filenames already use.
            short = bronze.short_token(account["account_id"])
            w.capture(w.page, f"20-txn-{short}-failed")
            w.missing.append(f"transactions: {short}")
    return txn_results


# The walk's passes, in the order it runs them. `--only` names one.
# A lambda looks its export up when it runs, so a test can replace it.
PASS_TABLE = (
    Pass("positions", "positions",
         plan=lambda args, n: "the positions of each portfolio",
         run=lambda w: export_positions(
             w.page, w.run_dir, w.args.screenshot_dir,
             capture=w.capture, missing=w.missing,
         ),
         isolated=True, failure_capture="15-positions-failed"),
    Pass("transactions", "transactions",
         plan=lambda args, n: f"the transactions of {n} cash account(s)",
         run=_run_transactions),
    Pass("rates", "rates",
         plan=lambda args, n: f"the interest conditions of {n} cash "
                              "account(s), and of the legacy list's other "
                              "accounts",
         run=lambda w: _capture_rates(
             w.page, w.run_dir, w.accounts, w.args.screenshot_dir)),
    Pass("portfolio-transactions", "portfolio_transactions",
         plan=lambda args, n: "one securities-transaction export per "
                              "managed portfolio",
         run=lambda w: export_portfolio_transactions(
             w.page, w.run_dir, w.since, w.until,
             w.args.screenshot_dir, missing=w.missing,
         ),
         isolated=True, failure_capture="25-portfolio-txn-failed"),
    Pass("documents", "documents",
         plan=lambda args, n: "the documents archive",
         run=lambda w: harvest_documents(
             w.page, w.since, w.until, w.run_dir,
             w.context, w.args.screenshot_dir, capture=w.capture,
             missing=w.missing,
         )),
    Pass("cards", "cards",
         plan=lambda args, n: None if args.no_cards else (
             "the card roster, each card's ledger and its invoices"
             + ("" if args.no_card_statements else " and statement PDFs")),
         run=lambda w: None if w.args.no_cards else _capture_cards(
             w.context, w.page, w.apikey_holder, w.run_dir,
             w.since, w.until,
             statements=not w.args.no_card_statements,
         )),
)
PASSES = tuple(p.name for p in PASS_TABLE)


def dry_run_plan(args: argparse.Namespace, cash_accounts: int) -> str:
    """What a real run with these flags would export, for the dry-run log:
    the passes `--only` selects, without the card pass under
    `--no-cards`."""
    what = [s for p in PASS_TABLE if args.only in (None, p.name)
            and (s := p.plan(args, cash_accounts)) is not None]
    if not what:
        return "nothing"
    return "would export " + "; ".join(what)


def _run_passes(w: _Walk) -> dict:
    """Run the passes `--only` selects, in table order; return each
    result under its run.json key."""
    results: dict = {}
    for p in PASS_TABLE:
        if w.args.only not in (None, p.name):
            continue
        if not p.isolated:
            results[p.key] = p.run(w)
            continue
        try:
            results[p.key] = p.run(w)
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("%s export failed: %s",
                          p.name.replace("-", " "), e)
            w.capture(w.page, p.failure_capture)
    return results


def came_back_short(args: argparse.Namespace, cash_accounts: int,
                    results: dict, missing: list[str]) -> bool:
    """Did a pass that ran bring less than it was asked for: a pass that
    failed, anything the walk named in `missing`, a cash account with no
    CSV export or a window missing from it, or a part of the card
    ledger? The MT940 files do not count, as nothing reads them, nor do
    the interest conditions: they are no history, and the next run reads
    them again."""
    if missing:
        return True
    for p in PASS_TABLE:
        if args.only in (None, p.name) and p.key not in results:
            return True
    exports = results.get("transactions")
    if exports is not None and (
            len(exports) < cash_accounts
            or any(a["csv_gaps"] for a in exports)):
        return True
    if "cards" not in results or args.no_cards:
        return False
    ledger = results["cards"]
    return ledger is None or bool(ledger.get("error") or ledger.get("errors"))


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose)

    if args.trace and args.screenshot_dir is None:
        raise SystemExit("--trace requires --screenshot-dir.")

    since, until = cli.resolve_lookback(args)
    log.info("window: [%s..%s]", since, until)

    # A real run gets a bronze run dir plus an "in-progress" manifest,
    # atomically overwritten with the terminal status by write_run_json.
    # This makes a crashed walk — which never reaches write_run_json —
    # legible to `load` and `prune` (status="in-progress" ⇒ skipped by
    # load, reclaimed whole once quiescent) instead of leaving an empty run
    # dir, and closes the window where a run dir carries no run.json at
    # all. A --dry-run persists nothing to bronze, so run_dir is None and
    # every export (and write_run_json) is skipped below.
    run = _open_run(args.bronze_dir, args.dry_run)
    run_dir = run.dir

    # Captures live inside the run dir, so a --dry-run (run_dir is None,
    # by design — see _open_run) has nowhere to put them and the
    # gate degrades to a warning rather than materializing a dir the walk
    # promised not to write.
    debug_dir = run_dir if args.debug else None
    if args.debug and run_dir is None:
        log.warning("--debug: --dry-run persists nothing to bronze; "
                    "no captures will be written")

    # Snapshots a landmark into the run dir, masked by the session jar;
    # a no-op unless --debug.
    capture = debugcap.page_capturer(debug_dir, log=log)

    from playwright.sync_api import sync_playwright

    rc = 0
    try:
        with sync_playwright() as pw:
            browser, context = _new_context(pw, args.state_path)
            if args.trace:
                context.tracing.start(screenshots=True, snapshots=True, sources=True)
            # The card and account APIs authenticate with a header the SPA
            # attaches to its own calls; recording starts before any
            # navigation so the session-verify and homepage loads below
            # supply it.
            apikey_holder = cards.sniff_apikey(context)
            page = context.new_page()
            page.set_default_navigation_timeout(NAV_TIMEOUT_MS)
            try:
                _verify_session(page)
                accounts = enumerate_accounts(page, args.screenshot_dir)
                # The homepage is scraped twice for anchors it may simply
                # not have — the cash accounts here, the portfolioUids a
                # moment later in export_positions — and both misses only
                # warn. This DOM is what says whether the anchors moved or
                # were genuinely absent.
                capture(page, "10-home")
                if args.dry_run:
                    # Read-only walk: session verified and accounts
                    # enumerated above. Log the plan (what a real run
                    # would fetch) but write nothing — run_dir is None,
                    # so there is no bronze dump and load never sees one.
                    log.info("--dry-run set; skipping exports")
                    log.info("dry-run plan: %s, in [%s..%s]",
                             dry_run_plan(args, len(accounts)), since, until)
                else:
                    w = _Walk(
                        args=args, page=page, context=context,
                        run_dir=run_dir, since=since, until=until,
                        accounts=accounts, apikey_holder=apikey_holder,
                        capture=capture)
                    results = _run_passes(w)
                    write_run_json(run, since, until, results, args.only,
                                   w.missing)
                    if came_back_short(args, len(accounts), results,
                                       w.missing):
                        rc = cli.EXIT_SHORT
            finally:
                debugcap.stop_trace_if_active(context, args.trace,
                                              args.screenshot_dir,
                                              "download", log=log)
                context.close()
                browser.close()
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        log.exception("download failed: %s", e)
        rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
