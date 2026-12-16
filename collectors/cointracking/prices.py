"""cointracking USD price fill: crypto from Binance, fiat from Frankfurter.

Fills `coin_prices` for every coin and fiat held in `positions_daily`,
on each day it is held (:func:`fill`). A held day no fetch prices takes
CoinTracking's own price, or else the next known price within a year
(:func:`derive_prices`). `load` runs the fill after ingest in 'missing'
mode (--no-fetch-prices skips it), and `fetch-prices` runs it in either
mode (fetch_prices.py).

The fill logs under the loader's name, `cointracking.load`, from both
commands.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone

import duckdb

from binance import (
    BinanceClient, build_mapping, get_api_key, PROVIDER as PRICE_PROVIDER,
)
from frankfurter import (
    FrankfurterClient, SUPPORTED_FIATS,
    PROVIDER as FX_PROVIDER,
)

log = logging.getLogger("cointracking.load")

# The sources of the rows derive_prices writes: CoinTracking's own price,
# and a copy of the next known price. Every fill drops and derives them
# again (derive_prices).
CT_SOURCE = "cointracking"
BACKFILL_SOURCE = "backfill"
DERIVED_SOURCES = (CT_SOURCE, BACKFILL_SOURCE)

# How many days ahead of a held, unpriced day the backfill looks for a
# known price.
BACKFILL_MAX_DAYS = 365


@contextmanager
def _transaction(conn: duckdb.DuckDBPyConnection) -> Iterator[None]:
    """One transaction: committed when the block completes, rolled back
    when it raises."""
    conn.begin()
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def ensure_coin_mapping(
    conn: duckdb.DuckDBPyConnection,
    client: BinanceClient,
) -> tuple[dict[str, str], bool]:
    """Make sure coin_mapping covers every instrument that appears
    in positions_daily with a non-zero amount. Returns the
    {ticker: provider_coin_id} dict for the held coin set, and whether
    it covers that set; entries without a provider match are omitted
    (logged in build_mapping).

    The mapping is cached in silver.coin_mapping, so a fetch-prices
    run does not call the provider's master-list endpoint every time.
    Updated lazily — only when a new ticker shows up that isn't
    already cached for the active provider. When that lookup fails, the
    new tickers go unmapped in this run and nothing is cached for them,
    so the next one looks them up again."""
    held = [r[0] for r in conn.execute(
        "SELECT DISTINCT instrument_external_id FROM positions_daily "
        "WHERE amount > 0 ORDER BY 1"
    ).fetchall()]

    cached: dict[str, str | None] = {}
    for sym, cid in conn.execute(
        "SELECT instrument_external_id, provider_coin_id "
        "FROM coin_mapping WHERE provider = ?",
        [PRICE_PROVIDER],
    ).fetchall():
        cached[sym] = cid

    complete = True
    missing = [s for s in held if s not in cached]
    if missing:
        log.info("looking up %s ids for %d new ticker(s)",
                 PRICE_PROVIDER, len(missing))
        try:
            fresh = build_mapping(client, missing)
        except Exception as exc:
            log.error("%s lookup failed: %s — skipping the new ticker(s)",
                      PRICE_PROVIDER, exc)
            complete, missing = False, []
        now_ts = int(time.time())
        for sym in missing:
            cid = fresh.get(sym)  # None if no match (or fiat)
            conn.execute(
                """INSERT INTO coin_mapping
                   (instrument_external_id, provider, provider_coin_id,
                    payload, mapped_at)
                   VALUES (?, ?, ?, NULL, ?)""",
                [sym, PRICE_PROVIDER, cid, now_ts],
            )
            cached[sym] = cid

    return {s: cid for s, cid in cached.items() if cid and s in held}, complete


def coin_date_range(
    conn: duckdb.DuckDBPyConnection, sym: str,
) -> tuple[date, date] | None:
    """Return (min, max) as_of_date in positions_daily where `sym` is
    held (amount > 0). None if the coin was never held."""
    row = conn.execute(
        "SELECT MIN(as_of_date), MAX(as_of_date) FROM positions_daily "
        "WHERE instrument_external_id = ? AND amount > 0",
        [sym],
    ).fetchone()
    if not row or row[0] is None:
        return None
    return row[0], row[1]


def _fetch_window(
    conn: duckdb.DuckDBPyConnection, sym: str, source: str, mode: str,
    held_range: tuple[date, date],
) -> tuple[date, date, tuple[date, date] | None] | None:
    """(fetch_from, fetch_to, stale) for one held instrument, where
    `stale` is the span of days (first, last) whose stored rows the fetch
    replaces (_store_prices).

    'full' fetches the whole held range and replaces every row. 'missing'
    starts at the earlier of the first held day with no price row from
    `source` and the latest priced day. That latest row was an intraday
    snapshot when written, so it is fetched again and replaced. None when
    there is nothing to fetch."""
    min_held, max_held = held_range
    if mode == "full":
        return min_held, max_held, (date.min, date.max)
    first_unpriced = conn.execute("""
        SELECT MIN(pd.as_of_date)
        FROM positions_daily pd
        LEFT JOIN coin_prices cp
          ON cp.instrument_external_id = pd.instrument_external_id
         AND cp.as_of_date = pd.as_of_date
         AND cp.source = ?
        WHERE pd.instrument_external_id = ?
          AND pd.amount > 0
          AND cp.as_of_date IS NULL
    """, [source, sym]).fetchone()[0]
    latest_priced = conn.execute("""
        SELECT MAX(as_of_date) FROM coin_prices
        WHERE instrument_external_id = ?
          AND source = ?
    """, [sym, source]).fetchone()[0]
    candidates = [d for d in (first_unpriced, latest_priced) if d is not None]
    if not candidates:
        return None
    stale = None if latest_priced is None else (latest_priced, latest_priced)
    return min(candidates), max_held, stale


def _store_prices(
    conn: duckdb.DuckDBPyConnection, sym: str, source: str,
    rows: list[tuple[date, float]], held_range: tuple[date, date],
    stale: tuple[date, date] | None,
) -> int:
    """Write fetched (day, price_usd) rows for `sym`, keeping only days
    inside the held range. A day that already has a row keeps it (ON
    CONFLICT DO NOTHING), except in the `stale` span: its rows are deleted
    first, in the same transaction, so the fetched prices replace them.
    The caller runs this only after a fetch succeeds, so a failed fetch
    leaves the stored prices in place. Returns the rows offered."""
    min_held, max_held = held_range
    fetched_at = int(time.time())
    held = [(day, sym, price, source, fetched_at)
            for day, price in rows if min_held <= day <= max_held]
    with _transaction(conn):
        if stale is not None:
            conn.execute(
                """DELETE FROM coin_prices
                   WHERE instrument_external_id = ?
                     AND source = ?
                     AND as_of_date BETWEEN ? AND ?""",
                [sym, source, *stale])
        if held:
            conn.executemany(
                """INSERT INTO coin_prices
                   (as_of_date, instrument_external_id, price_usd,
                    source, fetched_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT DO NOTHING""",
                held)
    return len(held)


def _drop_unfetched(
    conn: duckdb.DuckDBPyConnection, source: str, fetched: Iterable[str],
) -> None:
    """Delete the prices `source` has stored for any instrument outside
    `fetched`: a full fetch no longer asks for it."""
    conn.execute(
        "DELETE FROM coin_prices WHERE source = ? "
        "AND instrument_external_id NOT IN (SELECT UNNEST(?::VARCHAR[]))",
        [source, sorted(fetched)])


def fetch_coin_prices(
    conn: duckdb.DuckDBPyConnection,
    client: BinanceClient,
    mode: str,
) -> tuple[int, int, int]:
    """Drive the price-provider fetch loop. `mode` is one of:

      - 'missing': fetch (held, unpriced) gaps per coin. Always
        re-fetches the latest priced day too — the price stored
        for "today" on any previous run was an INTRADAY snapshot,
        not a close, so the next run upgrades it to the close
        price. Used by `load` (price fill is default; --no-fetch-prices
        to skip) and `fetch-prices --missing`.
      - 'full':    re-fetch the full held range per coin and replace
        every coin_prices row sourced from the active provider.
        Used by `fetch-prices` (no flag) for corruption
        recovery (the provider occasionally returns bad values
        for individual days).

    A coin whose fetch fails is logged and skipped, and keeps the prices
    it has. Returns (coins_fetched, prices_written, failures), a failed
    coin lookup counted as one failure."""
    if mode not in ("missing", "full"):
        raise ValueError(f"unknown fetch mode: {mode!r}")

    mapping, complete = ensure_coin_mapping(conn, client)
    failures = 0 if complete else 1
    if not mapping:
        log.info("no held coins have a %s mapping; nothing to fetch",
                 PRICE_PROVIDER)
        return 0, 0, failures

    if mode == "full":
        log.warning("fetch-prices full re-fetch: every stored %s price is "
                    "replaced (corruption-recovery mode)", PRICE_PROVIDER)

    coins_fetched = 0
    prices_written = 0
    for sym in sorted(mapping.keys()):
        coin_id = mapping[sym]
        held_range = coin_date_range(conn, sym)
        if not held_range:
            continue
        window = _fetch_window(conn, sym, PRICE_PROVIDER, mode, held_range)
        if window is None:
            continue
        fetch_from, fetch_to, stale = window

        # Convert to unix seconds, 00:00 UTC. Pad by 1 day on each
        # side so day-boundary rounding doesn't lose anything.
        from_ts = int(datetime.combine(
            fetch_from, datetime.min.time(), tzinfo=timezone.utc
        ).timestamp()) - 86400
        to_ts = int(datetime.combine(
            fetch_to, datetime.min.time(), tzinfo=timezone.utc
        ).timestamp()) + 86400

        log.info("%s (%s): fetching %s..%s",
                 sym, coin_id, fetch_from, fetch_to)
        try:
            rows = client.ohlcv_historical(coin_id, from_ts, to_ts)
        except Exception as exc:
            log.error("%s (%s): fetch failed: %s — skipping coin",
                      sym, coin_id, exc)
            failures += 1
            continue

        coins_fetched += 1
        n = _store_prices(conn, sym, PRICE_PROVIDER, rows, held_range, stale)
        prices_written += n
        log.info("  %s: wrote %d daily price(s)", sym, n)

    if mode == "full" and complete:
        _drop_unfetched(conn, PRICE_PROVIDER, mapping)
    return coins_fetched, prices_written, failures


# The held (instrument, day) pairs with no price of any source. USD is
# the reference currency and never takes a price.
_UNPRICED_HELD = """
    SELECT DISTINCT pd.instrument_external_id, pd.as_of_date
    FROM positions_daily pd
    WHERE pd.amount > 0
      AND pd.instrument_external_id <> 'USD'
      AND NOT EXISTS (
          SELECT 1 FROM coin_prices cp
          WHERE cp.instrument_external_id = pd.instrument_external_id
            AND cp.as_of_date = pd.as_of_date)"""


def drop_derived_prices(conn: duckdb.DuckDBPyConnection) -> None:
    """Delete every row derive_prices wrote (DERIVED_SOURCES)."""
    conn.execute("DELETE FROM coin_prices WHERE source IN (?, ?)",
                 list(DERIVED_SOURCES))


def derive_prices(conn: duckdb.DuckDBPyConnection) -> tuple[int, int]:
    """Price the held days that no fetch priced, from scratch. The derived
    rows of the last fill are dropped first, then each unpriced held day
    takes the first of:

      1. CoinTracking's own price for that day (portfolio_prices), in
         USD: as stated by a USD-quoted portfolio, else times the
         Frankfurter rate of the portfolio's quote currency on that day.
         A USD-quoted portfolio comes first, then the lowest portfolio
         id. A zero is no price. Source CT_SOURCE.
      2. The next price within BACKFILL_MAX_DAYS that was fetched or
         taken from CoinTracking, never one this step wrote. A coin
         bought before its Binance pair was listed is the common case.
         Source BACKFILL_SOURCE.

    One transaction holds all of it, so a step that fails leaves the
    derived rows as they were.

    The result depends only on the fetched prices, CoinTracking's prices
    and the holdings, never on an earlier fill: a rebuilt silver and one
    loaded run by run hold the same prices. Returns (rows from
    CoinTracking, rows backfilled)."""
    fetched_at = int(time.time())
    with _transaction(conn):
        drop_derived_prices(conn)
        conn.execute(f"""
            INSERT INTO coin_prices (
                as_of_date, instrument_external_id, price_usd,
                source, fetched_at)
            SELECT as_of_date, instrument_external_id, price_usd, ?, ?
            FROM (
                SELECT u.as_of_date, u.instrument_external_id,
                       CASE WHEN pp.quote_currency = 'USD' THEN pp.price
                            -- DOUBLE: a DECIMAL product would carry 36 digits
                            -- of scale and overflow.
                            ELSE CAST(CAST(pp.price AS DOUBLE)
                                      * CAST(fx.price_usd AS DOUBLE)
                                      AS DECIMAL(38, 18))
                       END AS price_usd,
                       row_number() OVER (
                           PARTITION BY u.instrument_external_id, u.as_of_date
                           ORDER BY pp.quote_currency <> 'USD',
                                    pp.portfolio_external_id,
                                    pp.quote_currency) AS pick
                FROM ({_UNPRICED_HELD}) u
                JOIN portfolio_prices pp
                  ON pp.instrument_external_id = u.instrument_external_id
                 AND pp.as_of_date = u.as_of_date
                LEFT JOIN coin_prices fx
                  ON fx.instrument_external_id = pp.quote_currency
                 AND fx.as_of_date = pp.as_of_date
                 AND fx.source = ?
                WHERE pp.price > 0
                  AND (pp.quote_currency = 'USD' OR fx.price_usd IS NOT NULL)
            )
            WHERE pick = 1
        """, [CT_SOURCE, fetched_at, FX_PROVIDER])
        conn.execute(f"""
            INSERT INTO coin_prices (
                as_of_date, instrument_external_id, price_usd,
                source, fetched_at)
            WITH known AS (
                SELECT instrument_external_id, as_of_date, price_usd
                FROM coin_prices
                WHERE source <> ?
                QUALIFY row_number() OVER (
                    PARTITION BY instrument_external_id, as_of_date
                    ORDER BY source) = 1
            ),
            next_known AS (
                SELECT g.instrument_external_id, g.as_of_date,
                       MIN(k.as_of_date) AS next_day
                FROM ({_UNPRICED_HELD}) g
                JOIN known k
                  ON k.instrument_external_id = g.instrument_external_id
                 AND k.as_of_date > g.as_of_date
                 AND k.as_of_date - g.as_of_date <= ?
                GROUP BY ALL
            )
            SELECT n.as_of_date, n.instrument_external_id, k.price_usd, ?, ?
            FROM next_known n
            JOIN known k
              ON k.instrument_external_id = n.instrument_external_id
             AND k.as_of_date = n.next_day
        """, [BACKFILL_SOURCE, BACKFILL_MAX_DAYS, BACKFILL_SOURCE, fetched_at])

    counts = dict(conn.execute(
        "SELECT source, COUNT(*) FROM coin_prices WHERE source IN (?, ?) "
        "GROUP BY 1", list(DERIVED_SOURCES)).fetchall())
    from_ct, backfilled = (counts.get(CT_SOURCE, 0),
                           counts.get(BACKFILL_SOURCE, 0))
    log.info("price-fill: %d held day(s) priced from CoinTracking's own "
             "prices, %d from the next price within %d days",
             from_ct, backfilled, BACKFILL_MAX_DAYS)
    left = conn.execute(f"""
        SELECT instrument_external_id, COUNT(*)
        FROM ({_UNPRICED_HELD}) GROUP BY 1 ORDER BY 1""").fetchall()
    if left:
        log.info("price-fill: %d held day(s) have no USD price: %s",
                 sum(n for _, n in left),
                 ", ".join(f"{sym} ({n})" for sym, n in left))
    return from_ct, backfilled


def fetch_fx_rates(
    conn: duckdb.DuckDBPyConnection,
    client: FrankfurterClient,
    mode: str,
) -> tuple[int, int, int]:
    """Fill USD-equivalent prices for any FIAT cash balance held in
    positions_daily — EUR, CHF, etc. Inserted into coin_prices with
    source='frankfurter'; the same modes and failure handling as
    the crypto fetcher (missing = ON CONFLICT DO NOTHING +
    re-fetch latest; full = replace every rate).

    ECB doesn't publish weekend rates; the client forward-fills
    across weekends and ECB holidays (standard FX-rate
    convention), so every held day carries a rate.

    Returns (fiats_fetched, prices_written, failures)."""
    if mode not in ("missing", "full"):
        raise ValueError(f"unknown fetch mode: {mode!r}")

    # Which fiat tickers actually appear in positions_daily?
    held_fiats = [
        r[0] for r in conn.execute("""
            SELECT DISTINCT instrument_external_id
            FROM positions_daily
            WHERE amount > 0
              AND instrument_external_id IN (
                  SELECT UNNEST(?::VARCHAR[])
              )
            ORDER BY 1
        """, [sorted(SUPPORTED_FIATS)]).fetchall()
    ]
    if not held_fiats:
        return 0, 0, 0

    if mode == "full":
        log.warning("fetch FX full re-fetch: every stored %s rate is "
                    "replaced", FX_PROVIDER)

    fiats_fetched = 0
    prices_written = 0
    failures = 0
    for fiat in held_fiats:
        held_range = coin_date_range(conn, fiat)
        if not held_range:
            continue
        window = _fetch_window(conn, fiat, FX_PROVIDER, mode, held_range)
        if window is None:
            continue
        fetch_from, fetch_to, stale = window

        log.info("FX %s: fetching %s..%s", fiat, fetch_from, fetch_to)
        try:
            rows = client.fetch_fiat_to_usd(fiat, fetch_from, fetch_to)
        except Exception as exc:
            log.error("FX %s fetch failed: %s — skipping", fiat, exc)
            failures += 1
            continue

        fiats_fetched += 1
        n = _store_prices(conn, fiat, FX_PROVIDER, rows, held_range, stale)
        prices_written += n
        log.info("  %s: wrote %d daily rate(s)", fiat, n)

    if mode == "full":
        _drop_unfetched(conn, FX_PROVIDER, held_fiats)
    return fiats_fetched, prices_written, failures


def fill(conn: duckdb.DuckDBPyConnection, mode: str) -> int:
    """The price fill in `mode` ('missing' or 'full', see
    fetch_coin_prices): USD prices from the crypto provider, then fiat
    rates, then the derived prices for the held days still unpriced
    (derive_prices), which a failed fetch does not stop. `load` runs it
    in 'missing' mode after ingest, `fetch-prices` in either. Returns the
    number of fetches that failed."""
    if mode not in ("missing", "full"):
        raise ValueError(f"unknown fetch mode: {mode!r}")
    log.info("price-fill: %s mode, USD prices from %s + FX rates from %s",
             mode, PRICE_PROVIDER, FX_PROVIDER)
    # The derived rows go before the fetch, so a fetched price never
    # shares a day with a derived one, even when the fill stops halfway.
    drop_derived_prices(conn)
    try:
        coins, prices, failures = fetch_coin_prices(
            conn, BinanceClient(api_key=get_api_key()), mode=mode)
        log.info("price-fill: %d coin(s) fetched, %d price "
                 "row(s) written", coins, prices)
        fiats, fx_rows, fx_failures = fetch_fx_rates(
            conn, FrankfurterClient(), mode=mode)
        log.info("price-fill: %d fiat(s) fetched, %d FX "
                 "rate row(s) written", fiats, fx_rows)
    finally:
        derive_prices(conn)
    return failures + fx_failures
