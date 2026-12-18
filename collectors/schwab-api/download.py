#!/usr/bin/env python3
"""
Schwab Trader API portfolio downloader (read-only).

Fetches account metadata, positions, and transactions from the Schwab
Trader API and writes the raw JSON responses to disk, organized by UTC
timestamp. Performs no write operations against the API.

Each bronze DATA artifact is zstd-compressed in place as it lands
(`accounts_positions.json` → `accounts_positions.json.zst`, and likewise
for account_numbers / user_preference / transactions_NNN / open_orders /
instruments), via `collectorkit.compress` with a decompress-and-verify
pass before the plain file is removed. Compression is best-effort: on
failure the plain file stays and the run still succeeds — `load`
resolves either form. The `run.json` status-lifecycle manifest is
NEVER compressed (it is the forward completeness signal `prune` and
`load` read directly and must stay greppable).

OAuth tokens are loaded from a local token file. Schwab refresh tokens
expire 7 days after issue and cannot be renewed without an interactive
browser login; run `wealthdb collect schwab-api login` to mint a fresh token when this
script reports refresh failure.

Usage:
    download.py --token-path <file> --bronze-dir <dir> \\
                [--client-id <id>] \\
                [--lookback PRESET|YYYY-MM-DD] \\
                [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import _tokenclient
import _txartifacts
from collectorkit import bronze, cli, compress, debugcap, envfile

# schwab-py is a thin wrapper over the Schwab Trader API. _tokenclient
# imports it lazily, so --help works on a fresh checkout without the
# dependency installed.

log = logging.getLogger("schwab-api")

# Read-only artifact names. Filenames never contain account numbers (plain
# or hashed) so that ls'ing a bronze dir does not leak identifiers.
ARTIFACT_ACCOUNT_NUMBERS = "account_numbers.json"
ARTIFACT_USER_PREFERENCE = "user_preference.json"
ARTIFACT_ACCOUNTS_POSITIONS = "accounts_positions.json"
ARTIFACT_TRANSACTIONS_TEMPLATE = "transactions_{n:03d}.json"
ARTIFACT_OPEN_ORDERS = "open_orders.json"
ARTIFACT_INSTRUMENTS = "instruments.json"

# Schwab caps the transactions endpoint window at 1 year per request.
# Longer ranges are chunked into successive sub-ranges to stay within it.
TRANSACTION_WINDOW_DAYS = 365
# The pause between two windows of one account. `--lookback all` is thirty
# of them, and an HTTP status error, a rate limit included, ends the run.
TRANSACTION_WINDOW_PAUSE_S = 0.5

# The terminal order statuses: such an order can no longer execute, be
# canceled or be replaced. Every other order is kept as open, one with a
# status this list does not know included.
CLOSED_ORDER_STATUSES = {
    "FILLED",
    "CANCELED",
    "REJECTED",
    "EXPIRED",
    "REPLACED",
}

# Schwab's orders endpoint caps the entered-datetime window at "not more
# than a year". The span sent is `start@midnight_UTC -> end@end_of_day_UTC`,
# so 365 lookback days yields ~366 elapsed-day units, which Schwab rejects
# with HTTP 400. 364 days plus end-of-day gives just under 365 elapsed days
# and passes the validator. Limit/stop orders rarely live longer than that
# in practice (Schwab GTC is capped at 60 days), so this still reliably
# surfaces every open order.
OPEN_ORDERS_LOOKBACK_DAYS = 364

# Transaction types requested. The Schwab enum (per schwab-py) is the
# union of all activity categories; all of them are requested so the
# silver layer can classify on its own terms rather than relying on the
# API to pre-filter.
TRANSACTION_TYPES_ALL = [
    "TRADE",
    "RECEIVE_AND_DELIVER",
    "DIVIDEND_OR_INTEREST",
    "ACH_RECEIPT",
    "ACH_DISBURSEMENT",
    "CASH_RECEIPT",
    "CASH_DISBURSEMENT",
    "ELECTRONIC_FUND",
    "WIRE_OUT",
    "WIRE_IN",
    "JOURNAL",
    "MEMORANDUM",
    "MARGIN_CALL",
    "MONEY_MARKET",
    "SMA_ADJUSTMENT",
]

# HTTP resilience. schwab-py sets a flat 30s timeout on its httpx client;
# Schwab's /transactions and /instruments endpoints regularly take longer,
# so the read timeout is raised and transient transport faults
# (read/connect timeouts, dropped connections) are retried with
# exponential backoff.
# HTTP *status* errors are never retried — see schwab_get_json.
DEFAULT_READ_TIMEOUT_S = 60.0
MAX_TRANSIENT_RETRIES = 4
RETRY_BASE_DELAY_S = 2.0


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.strip())
    p.add_argument(
        "--token-path",
        type=Path,
        default=Path.home() / ".secrets" / "schwab-api-token.json",
        # argparse reads a % in a help text as a format, so one in the
        # command's words is doubled.
        help="Path to the schwab-py token JSON file. The file must already "
             "exist (mint it with `"
             + os.environ.get("WEALTHDB_COLLECT", "wealthdb collect").replace("%", "%%")
             + " schwab-api login` first). Default: "
             "~/.secrets/schwab-api-token.json.",
    )
    p.add_argument(
        "--bronze-dir",
        type=Path,
        default=cli.default_data_root() / "schwab-api",
        help="Bronze tree root (default: %(default)s). Each run "
             "creates a <UTC-timestamp> subdirectory under this path.",
    )
    p.add_argument(
        "--client-id",
        default=None,
        help="Schwab OAuth Client ID. Falls back to the SCHWAB_CLIENT_ID "
             "environment variable if omitted.",
    )
    # --lookback — the shared contract's one window flag; it names a
    # start and the window runs from there to today. Schwab caps each
    # transactions call at 1 year; run() chunks longer ranges via
    # TRANSACTION_WINDOW_DAYS.
    cli.add_standard_args(p, verb="download")
    p.add_argument(
        "--no-instruments",
        dest="with_instruments",
        action="store_false",
        help="Skip the instrument-metadata lookup. By DEFAULT, after "
             "fetching positions and transactions, metadata (symbol, cusip, "
             "description, exchange, type, assetType) is looked up for every "
             "instrument that appeared in either, via "
             "/marketdata/v1/instruments, and written to a separate "
             "instruments.json artifact. Pass this to skip that lookup.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Connect, refresh tokens, list account hashes via "
             "/accounts/accountNumbers, and exit. Does not fetch positions "
             "or transactions and does not write artifacts.",
    )
    p.add_argument(
        "--read-timeout", type=float, default=DEFAULT_READ_TIMEOUT_S,
        metavar="SECONDS",
        help="Per-request read timeout in seconds (default: %(default)s). "
             "schwab-py defaults to a flat 30s; Schwab's /transactions and "
             "/instruments endpoints are often slower, so it is raised and "
             "transient timeouts are retried. Bump this if downloads keep "
             "hitting read timeouts.",
    )
    p.add_argument(
        "--debug", action="store_true",
        help="Capture debug artifacts into the bronze run dir (default "
             "off): an HTTP trace at <run>/screenshots/http-trace.jsonl, "
             "one line per Schwab request with its status, timing, size "
             "and rate-limit headers — including every transient retry, "
             "which the artifacts beside it do not record. Bodies are not "
             "duplicated and no credential is written. `prune` reclaims "
             "the trace; `load` never reads it. (The browser-flow page "
             "captures / traces belong to login.py and land outside "
             "bronze. Use --verbose for DEBUG-level logging.)",
    )
    return p.parse_args(argv)


def write_json(path: Path, payload) -> None:
    """Write payload to path as pretty-printed JSON (tmp file + rename, so an
    interruption never leaves a partial file), creating parents."""
    bronze.atomic_write_json(path, payload)
    log.info("Wrote %s (%d bytes)", path, path.stat().st_size)


def write_data_artifact(path: Path, payload) -> Path:
    """Write a bronze DATA artifact as JSON, then zstd-compress it in
    place (best-effort). Returns the on-disk path.

    The `run.json` manifest is written by the run itself
    (`bronze.open_run`) and so is never compressed, while every data
    artifact goes through here — the separation makes the run.json
    exclusion self-evident rather than a per-call omission."""
    write_json(path, payload)
    return compress.compress_best_effort(path, log)


class BadRequest(SystemExit):
    """Schwab answered a request with HTTP 400."""


def schwab_get_json(response):
    """Validate a schwab-py HTTPX response and return its parsed JSON.

    Raises a SystemExit on non-2xx; HTTP *status* errors are deliberately
    not retried here (rate-limit / 5xx handling belongs in a scheduler).
    Transient *transport* faults are retried a level up in
    _request_json."""
    if response.status_code // 100 != 2:
        kind = BadRequest if response.status_code == 400 else SystemExit
        raise kind(
            f"Schwab API returned HTTP {response.status_code}: "
            f"{response.text[:500]}"
        )
    return response.json()


def configure_timeout(client, read_timeout: float) -> None:
    """Raise the schwab-py client's HTTP timeouts above its flat 30s
    default. Reads get a generous window (Schwab's /transactions and
    /instruments endpoints are slow); connect / pool stay short so an
    unreachable host still fails fast rather than hanging."""
    import httpx  # transitive schwab-py dep; import lazily like the rest
    client.set_timeout(httpx.Timeout(
        connect=10.0, read=read_timeout, write=30.0, pool=10.0,
    ))


# Stands in for callers with no run dir to write into. A disabled trace
# swallows every record(), so the request path needs no None-guard.
_NO_TRACE = debugcap.HttpTrace(None, log=log, enabled=False)


def _request_url(exc, what: str) -> str:
    """The URL an in-flight failure was aimed at.

    httpx attaches the request to the errors it raises through a client, but
    an un-mapped httpcore fault carries none and httpx's own `.request`
    raises when it was never set — so both cases fall back to the request's
    label. A traced attempt with a coarse target still beats no line for it.
    """
    try:
        return str(exc.request.url)
    except (AttributeError, RuntimeError):
        return what


def _request_json(what: str, call, max_retries: int = MAX_TRANSIENT_RETRIES, *,
                  trace: debugcap.HttpTrace = _NO_TRACE):
    """Run a schwab-py request (`call` returns the HTTPX response), then
    validate + parse it. Transient transport faults — read/connect
    timeouts and dropped connections — are retried with exponential
    backoff; every GET here is idempotent so a retry is safe. HTTP status
    errors surface immediately via schwab_get_json (not retried).

    Every Schwab request funnels through here, so this is where `trace`
    records one line per ATTEMPT — not per call. A timeout that was retried
    into a success is exactly the shape of the exchange `--debug` exists to
    show, and tracing only the attempt that finally worked would hide it."""
    import httpx
    import httpcore
    # Catch both layers: httpx normally maps httpcore faults to its own
    # exceptions, but an un-mapped httpcore.ReadTimeout can still leak out.
    retryable = (
        httpx.TransportError,          # incl. httpx.TimeoutException
        httpcore.TimeoutException,
        httpcore.NetworkError,
    )
    for attempt in range(1, max_retries + 1):
        t0 = time.monotonic()
        try:
            response = call()
        except retryable as e:
            # No status: nothing came back to carry one.
            trace.record("GET", _request_url(e, what),
                         elapsed_ms=(time.monotonic() - t0) * 1000,
                         error=f"{type(e).__name__}: {e}")
            if attempt >= max_retries:
                raise SystemExit(
                    f"Schwab API {what} failed after {max_retries} attempt(s) "
                    f"({type(e).__name__}: {e}). Schwab was slow or "
                    f"unreachable — retry, or raise --read-timeout."
                ) from e
            delay = RETRY_BASE_DELAY_S * (2 ** (attempt - 1))
            log.warning(
                "Schwab API %s: %s (attempt %d/%d); retrying in %.0fs",
                what, type(e).__name__, attempt, max_retries, delay,
            )
            time.sleep(delay)
        else:
            trace.record("GET", str(response.request.url),
                         status=response.status_code,
                         elapsed_ms=(time.monotonic() - t0) * 1000,
                         bytes_=len(response.content),
                         headers=response.headers)
            break
    return schwab_get_json(response)


def fetch_account_numbers(client, *, trace=_NO_TRACE) -> list[dict]:
    """GET /accounts/accountNumbers. Returns [{accountNumber, hashValue}, ...]."""
    return _request_json("account numbers", client.get_account_numbers,
                         trace=trace)


def fetch_user_preference(client, *, trace=_NO_TRACE) -> dict:
    return _request_json("user preferences", client.get_user_preferences,
                         trace=trace)


def fetch_accounts_with_positions(client, *, trace=_NO_TRACE) -> list[dict]:
    """GET /accounts?fields=positions. Returns one entry per linked account."""
    fields = client.Account.Fields.POSITIONS
    return _request_json(
        "accounts + positions", lambda: client.get_accounts(fields=fields),
        trace=trace)


def iter_transaction_windows(since: date, until: date):
    """Yield (start, end) pairs covering [since, until] in <=365-day chunks."""
    cursor = since
    while cursor <= until:
        end = min(cursor + timedelta(days=TRANSACTION_WINDOW_DAYS - 1), until)
        yield cursor, end
        cursor = end + timedelta(days=1)


def fetch_open_orders(client, since: date, until: date, *,
                      trace=_NO_TRACE) -> list[dict]:
    """GET /orders, filtered client-side to non-terminal statuses.

    Schwab requires from_entered_datetime/to_entered_datetime; the window
    is the last OPEN_ORDERS_LOOKBACK_DAYS, since orders entered before
    that have either filled, been canceled, or expired.

    get_orders_for_all_linked_accounts() is called once without a status
    filter (one request returns all statuses), then any order whose
    status is terminal is dropped. This is cheaper than 15 per-status
    calls and produces the same final set."""
    start_dt = datetime.combine(since, datetime.min.time(), tzinfo=timezone.utc)
    end_dt = datetime.combine(until, datetime.max.time(), tzinfo=timezone.utc)
    all_orders = _request_json(
        "open orders",
        lambda: client.get_orders_for_all_linked_accounts(
            from_entered_datetime=start_dt,
            to_entered_datetime=end_dt,
        ),
        trace=trace,
    )
    return [o for o in all_orders
            if o.get("status") not in CLOSED_ORDER_STATUSES]


def collect_instrument_symbols_from_run(run_dir: Path) -> list[str]:
    """Scan the bronze artifacts in `run_dir` for every distinct symbol.

    Walks accounts_positions.json and every transactions_*.json file,
    extracting `instrument.symbol` from positions and from each
    transferItems entry. The result is the de-duplicated, sorted list of
    symbols to look up via /instruments. Each artifact is resolved
    to its on-disk variant and decompressed in memory — by the time this
    runs the data artifacts are already zstd-compressed in place."""
    symbols: set[str] = set()

    ap_path = compress.resolve_variant(run_dir / ARTIFACT_ACCOUNTS_POSITIONS)
    if ap_path is not None:
        with compress.open_text(ap_path) as f:
            for wrapper in json.load(f):
                sa = wrapper.get("securitiesAccount") or {}
                for pos in sa.get("positions") or []:
                    sym = (pos.get("instrument") or {}).get("symbol")
                    if sym:
                        symbols.add(sym)

    for txn_path in _txartifacts.transaction_files(run_dir):
        with compress.open_text(txn_path) as f:
            data = json.load(f)
            for txn in data.get("transactions") or []:
                for item in txn.get("transferItems") or []:
                    sym = (item.get("instrument") or {}).get("symbol")
                    if sym:
                        symbols.add(sym)

    return sorted(symbols)


def fetch_instruments(client, symbols: list[str], *, trace=_NO_TRACE) -> dict:
    """GET /instruments?projection=symbol-search with class-share normalization.

    Schwab is inconsistent across its own endpoints on class-share
    tickers: /accounts and /transactions emit the dot form (BRK.B),
    while /instruments only indexes the slash form (BRK/B). For any
    sent symbol containing '.', *both* forms go into the same request.
    Schwab returns whichever variant it actually knows about, and the
    returned `symbol` field has '/' rewritten back to '.' so the bronze
    file is symbol-consistent with sibling artifacts and silver joins
    cleanly downstream.

    Symbols that Schwab still does not recognize after this fallback
    are logged for visibility but not retried. They are typically:
    OCC-style option contracts (occ symbols are not indexed here),
    bond CUSIPs (use /instruments/{cusip}, not symbol-search), and
    internal placeholders like CURRENCY_USD."""
    lookup: list[str] = []
    for s in symbols:
        lookup.append(s)
        if "." in s:
            lookup.append(s.replace(".", "/"))

    proj = client.Instrument.Projection.SYMBOL_SEARCH
    response = _request_json(
        "instruments",
        lambda: client.get_instruments(symbols=lookup, projection=proj),
        trace=trace,
    )

    # Normalize '/'  ->  '.' on returned symbols, and dedup in the rare
    # case where Schwab returned both variants for one ticker.
    seen: set[str] = set()
    normalized: list[dict] = []
    for inst in response.get("instruments") or []:
        sym = inst.get("symbol") or ""
        if "/" in sym:
            sym = sym.replace("/", ".")
            inst["symbol"] = sym
        if sym and sym not in seen:
            seen.add(sym)
            normalized.append(inst)
    response["instruments"] = normalized

    missing = [s for s in symbols if s not in seen]
    if missing:
        preview = missing[:5] + (["..."] if len(missing) > 5 else [])
        log.info("Schwab /instruments did not match %d sent symbol(s): %s",
                 len(missing), preview)
    return response


def fetch_transactions(client, account_hash: str, start: date, end: date, *,
                       trace=_NO_TRACE) -> list[dict]:
    """GET /accounts/{hash}/transactions for a date range.

    schwab-py expects start_date / end_date as datetimes; the dates are
    promoted to a midnight-UTC start and an end-of-day-UTC end so the
    response includes all activity on the boundary days."""
    start_dt = datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc)
    end_dt = datetime.combine(end, datetime.max.time(), tzinfo=timezone.utc)
    types = [client.Transactions.TransactionType[t] for t in TRANSACTION_TYPES_ALL]
    return _request_json(
        "transactions",
        lambda: client.get_transactions(
            account_hash,
            start_date=start_dt,
            end_date=end_dt,
            transaction_types=types,
        ),
        trace=trace,
    )


def fetch_transaction_windows(client, account_hash: str, since: date,
                              until: date, *, trace=_NO_TRACE):
    """Yield (start, end, transactions) for each window of [since, until],
    the oldest first.

    A wide --lookback can ask for years before what Schwab serves. A
    window that Schwab refuses (HTTP 400) before any it accepted is taken
    for such a year and left out, so it does not cost the account its
    other windows. A refusal after an accepted window, or of the last
    one, ends the run."""
    accepted = False
    for start, end in iter_transaction_windows(since, until):
        if start != since:
            time.sleep(TRANSACTION_WINDOW_PAUSE_S)
        log.info("Fetching transactions for account %s... %s -> %s",
                 account_hash[:8], start, end)
        try:
            txns = fetch_transactions(client, account_hash, start, end,
                                      trace=trace)
        except BadRequest as e:
            if accepted or end == until:
                raise
            log.warning("Schwab refuses the transactions of %s -> %s; "
                        "going on with the next window (%s)", start, end, e)
            continue
        accepted = True
        yield start, end, txns


def run(args: argparse.Namespace) -> int:
    if not args.token_path.is_file():
        raise SystemExit(
            f"Token file {args.token_path} does not exist. "
            f"Run `{os.environ.get('WEALTHDB_COLLECT', 'wealthdb collect')} schwab-api login` "
            f"first to mint one (interactive browser flow)."
        )

    client_id = envfile.resolve_credential(args.client_id, "SCHWAB_CLIENT_ID", "--client-id")
    client_secret = _tokenclient.client_secret()

    # Building the client and every request after it can force a token
    # refresh: the access token lasts 30 minutes, and a wide --lookback
    # makes many slow requests. An expired or revoked refresh token
    # surfaces there as an authlib error, wherever in the run it comes,
    # and a damaged token file when the client is built. Both are
    # explained, with the command that mints a new token, rather than let
    # out as a traceback.
    try:
        return _run(args, client_id, client_secret)
    except _tokenclient.TokenFileError as e:
        raise SystemExit(_tokenclient.explain_token_file_failure(e)) from e
    except _tokenclient.oauth_error_types() as e:
        raise SystemExit(_tokenclient.explain_token_failure(e)) from e


def _run(args: argparse.Namespace, client_id: str, client_secret: str) -> int:
    """The download itself, on resolved credentials (:func:`run`)."""
    # The run dir is settled before the first request so --debug's trace can
    # cover the account-hash listing too — the call that forces the token
    # refresh, and so the one most often needing an explanation. Its
    # "in-progress" manifest lands first (the write also mkdirs the run dir)
    # and is overwritten with the terminal status at the end. So a walk that
    # dies anywhere, the token refresh included, leaves a dump `load` skips
    # and `prune` reclaims once it goes quiescent, never a run dir with no
    # manifest. A --dry-run mints no run dir, so its trace has nowhere to
    # land: HttpTrace(None) makes that an explicit no-op. Without --debug
    # the trace is inert and creates nothing.
    bronze_run = bronze.open_run(args.bronze_dir, dry_run=args.dry_run)
    run_dir = bronze_run.dir
    trace = debugcap.HttpTrace(run_dir, log=log, enabled=args.debug)

    log.info("Loading client from token at %s", args.token_path)
    client = _tokenclient.client_from_token_file(
        args.token_path, client_id, client_secret)
    configure_timeout(client, args.read_timeout)
    log.info("Listing account hashes ...")
    account_numbers = fetch_account_numbers(client, trace=trace)
    log.info("Schwab returned %d linked account(s)", len(account_numbers))

    if args.dry_run:
        # Print only hash prefixes — never plaintext numbers — so dry-run
        # output is safe to paste into bug reports.
        for entry in account_numbers:
            h = entry.get("hashValue", "")
            log.info("  account hash %s... (truncated)", h[:8])
        log.info("Dry run complete. No artifacts written.")
        return 0

    # Without --lookback the window is collectorkit's shared default
    # (resolve_lookback). Wider windows are split into <=365-day chunks
    # below to respect Schwab's per-request cap.
    today = datetime.now(timezone.utc).date()
    since, until = cli.resolve_lookback(args)
    log.info("Transaction window: %s -> %s", since, until)

    log.info("Writing artifacts to %s", run_dir)

    write_data_artifact(run_dir / ARTIFACT_ACCOUNT_NUMBERS, account_numbers)

    user_pref = fetch_user_preference(client, trace=trace)
    write_data_artifact(run_dir / ARTIFACT_USER_PREFERENCE, user_pref)

    positions = fetch_accounts_with_positions(client, trace=trace)
    write_data_artifact(run_dir / ARTIFACT_ACCOUNTS_POSITIONS, positions)

    # Transactions are fetched per account-hash, chunked into <=1y windows
    # to stay under Schwab's request-range cap. Filenames are numbered
    # rather than hash-tagged so they do not leak identifiers; the
    # account-hash dimension lives inside the JSON payload.
    n = 0
    for entry in account_numbers:
        h = entry["hashValue"]
        for start, end, txns in fetch_transaction_windows(
                client, h, since, until, trace=trace):
            payload = {
                "account_hash": h,
                "window_start": start.isoformat(),
                "window_end": end.isoformat(),
                "transactions": txns,
            }
            write_data_artifact(
                run_dir / ARTIFACT_TRANSACTIONS_TEMPLATE.format(n=n), payload)
            n += 1

    # Open orders are fetched once (cross-account, not per-account) and
    # filtered client-side to non-terminal statuses. Closed/canceled/
    # expired orders are intentionally dropped — this dump keeps only
    # orders that can still affect the portfolio.
    orders_since = today - timedelta(days=OPEN_ORDERS_LOOKBACK_DAYS)
    log.info("Fetching open orders (entered %s -> %s) ...", orders_since, today)
    open_orders = fetch_open_orders(client, orders_since, today, trace=trace)
    open_orders_payload = {
        "window_start": orders_since.isoformat(),
        "window_end": today.isoformat(),
        "status_excluded": sorted(CLOSED_ORDER_STATUSES),
        "orders": open_orders,
    }
    write_data_artifact(run_dir / ARTIFACT_OPEN_ORDERS, open_orders_payload)
    log.info("Open orders: %d", len(open_orders))

    # Optional instrument-metadata fetch. Schwab omits `description` on
    # equity positions/transactions but populates it via /instruments
    # (any projection). Every symbol that appeared in the state/event
    # artifacts just written is looked up in one batch.
    instruments_count = None
    if args.with_instruments:
        symbols = collect_instrument_symbols_from_run(run_dir)
        log.info("Fetching instrument metadata for %d unique symbol(s) ...",
                 len(symbols))
        instruments_response = (
            fetch_instruments(client, symbols, trace=trace) if symbols
            else {"instruments": []}
        )
        write_data_artifact(run_dir / ARTIFACT_INSTRUMENTS, instruments_response)
        instruments_count = len(instruments_response.get("instruments") or [])
        log.info("Instruments: %d returned", instruments_count)

    # Terminal manifest: overwrite the in-progress marker with the
    # finished status + a few counts (no account identifiers). This
    # atomic overwrite is what `prune` reads to classify the dump
    # COMPLETE and keep its load inputs.
    bronze_run.finish({
        "accounts": len(account_numbers),
        "transaction_windows": n,
        "open_orders": len(open_orders),
        "instruments": instruments_count,
    })

    summary = (
        f"Done. Wrote {n} transaction window(s) across "
        f"{len(account_numbers)} account(s); {len(open_orders)} open order(s)"
    )
    if instruments_count is not None:
        summary += f"; {instruments_count} instrument(s)"
    log.info("%s.", summary)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    cli.configure_logging(args.verbose)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
