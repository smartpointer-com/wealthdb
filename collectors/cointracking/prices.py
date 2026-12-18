"""cointracking USD price fill: crypto from Binance, fiat from Frankfurter.

Fills `coin_prices` for every coin and fiat held in `positions_daily`,
on each day from the first it is held: up to today while a wallet holds
it, else up to the last day its balance changed (:func:`fill`). A held
day no fetch prices takes CoinTracking's own price, or else the next
known price within a year (:func:`derive_prices`). The fiats that
CoinTracking quotes its prices in are filled too, for the conversion of
those prices. `load` runs the fill after ingest in 'missing'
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
    BinanceClient, FIAT_TICKERS, build_mapping, get_api_key,
    PROVIDER as PRICE_PROVIDER,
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
    retry_unmatched: bool = False,
) -> tuple[dict[str, str], bool]:
    """Make sure coin_mapping covers every instrument that appears
    in positions_daily with a non-zero amount. Returns the
    {ticker: provider_coin_id} dict for the held coin set, and whether
    it covers that set; entries without a provider match are omitted
    (logged in build_mapping).

    The mapping is cached in silver.coin_mapping, so a fetch-prices
    run does not call the provider's master-list endpoint every time.
    Updated lazily — only when a new ticker shows up that isn't
    already cached for the active provider. A ticker without a match is
    cached as such; `retry_unmatched` looks those up again, for a pair
    listed since. When the lookup fails, its tickers go unmapped in this
    run and nothing is cached for them, so the next one looks them up
    again."""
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
    missing = [s for s in held if s not in cached
               or (retry_unmatched and cached[s] is None
                   and s.upper() not in FIAT_TICKERS)]
    if missing:
        log.info("looking up %s ids for %d ticker(s)",
                 PRICE_PROVIDER, len(missing))
        try:
            fresh = build_mapping(client, missing)
        except Exception as exc:
            log.error("%s lookup failed: %s — skipping these ticker(s)",
                      PRICE_PROVIDER, exc)
            complete, missing = False, []
        now_ts = int(time.time())
        for sym in missing:
            cid = fresh.get(sym)  # None if no match (or fiat)
            conn.execute(
                """INSERT INTO coin_mapping
                   (instrument_external_id, provider, provider_coin_id,
                    payload, mapped_at)
                   VALUES (?, ?, ?, NULL, ?)
                   ON CONFLICT DO UPDATE SET
                     provider_coin_id = excluded.provider_coin_id,
                     mapped_at        = excluded.mapped_at""",
                [sym, PRICE_PROVIDER, cid, now_ts],
            )
            cached[sym] = cid

    return {s: cid for s, cid in cached.items() if cid and s in held}, complete


def utc_today() -> date:
    """The current UTC day: the last one a held instrument is priced on.
    Binance's daily klines are UTC days."""
    return datetime.now(timezone.utc).date()


# Each instrument ever held, with the span of days it is priced on: from
# the first day a wallet held it to today (the parameter) while one still
# does, else to the last day its balance changed, which is the day it
# reached zero. positions_daily has a row only on a day the amount
# changed, so a wallet's latest row is what it holds now.
_HELD_SPANS = """
    SELECT instrument_external_id,
           MIN(first_held) AS first_day,
           CASE WHEN BOOL_OR(amount_now > 0)
                THEN GREATEST(MAX(last_change), CAST(? AS DATE))
                ELSE MAX(last_change) END AS last_day
    FROM (
        SELECT instrument_external_id,
               MIN(as_of_date) FILTER (WHERE amount > 0) AS first_held,
               MAX(as_of_date) AS last_change,
               arg_max(amount, as_of_date) AS amount_now
        FROM positions_daily
        GROUP BY instrument_external_id, portfolio_external_id,
                 wallet_external_id)
    GROUP BY instrument_external_id
    HAVING MIN(first_held) IS NOT NULL"""

# The (instrument, day) pairs on which a balance changed, from the first
# day the instrument was held.
_CHANGE_DAYS = """
    SELECT DISTINCT instrument_external_id, as_of_date
    FROM positions_daily
    QUALIFY as_of_date >= MIN(as_of_date) FILTER (WHERE amount > 0)
                          OVER (PARTITION BY instrument_external_id)"""

# The (currency, day) pairs on which CoinTracking quotes a price.
_QUOTE_DAYS = """
    SELECT DISTINCT quote_currency AS instrument_external_id, as_of_date
    FROM portfolio_prices"""


def held_spans(
    conn: duckdb.DuckDBPyConnection,
) -> dict[str, tuple[date, date]]:
    """The span of days each instrument ever held is priced on."""
    return {sym: (first, last) for sym, first, last in conn.execute(
        _HELD_SPANS, [utc_today()]).fetchall()}


def fiat_spans(
    conn: duckdb.DuckDBPyConnection,
) -> dict[str, tuple[date, date]]:
    """The span of days each fiat needs a USD rate on: held as cash, or
    the currency CoinTracking quotes prices in, whichever reaches
    further on each side."""
    spans = {sym: span for sym, span in held_spans(conn).items()
             if sym in SUPPORTED_FIATS}
    for sym, first, last in conn.execute(
            f"SELECT instrument_external_id, MIN(as_of_date), "
            f"MAX(as_of_date) FROM ({_QUOTE_DAYS}) GROUP BY 1").fetchall():
        if sym in SUPPORTED_FIATS:
            held = spans.get(sym, (first, last))
            spans[sym] = min(first, held[0]), max(last, held[1])
    return spans


def _drop_outside(
    conn: duckdb.DuckDBPyConnection, sym: str, source: str,
    span: tuple[date, date],
) -> None:
    """Delete the prices `source` has stored for `sym` on days outside
    `span`. An export can move a span's end back, with a sale dated before
    days that are priced already."""
    conn.execute(
        "DELETE FROM coin_prices WHERE instrument_external_id = ? "
        "AND source = ? AND as_of_date NOT BETWEEN ? AND ?",
        [sym, source, *span])


def _fetch_window(
    conn: duckdb.DuckDBPyConnection, sym: str, source: str, mode: str,
    span: tuple[date, date],
) -> tuple[date, date, tuple[date, date] | None] | None:
    """(fetch_from, fetch_to, stale) for one instrument priced on the days
    of `span`, where `stale` is the span of days (first, last) whose
    stored rows the fetched ones replace (_store_prices).

    'full' fetches the whole span and replaces every row in it. 'missing'
    starts at the earlier of two days: the first day with no price row
    from `source` on which the balance changed or CoinTracking quotes a
    price in `sym`, and the latest priced day. That latest row was an
    intraday snapshot when written, so it is fetched again and replaced.
    None when there is nothing to fetch."""
    first_day, last_day = span
    if mode == "full":
        return first_day, last_day, (date.min, date.max)
    first_unpriced = conn.execute(f"""
        SELECT MIN(d.as_of_date)
        FROM ({_CHANGE_DAYS} UNION {_QUOTE_DAYS}) d
        LEFT JOIN coin_prices cp
          ON cp.instrument_external_id = d.instrument_external_id
         AND cp.as_of_date = d.as_of_date
         AND cp.source = ?
        WHERE d.instrument_external_id = ?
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
    return min(candidates), last_day, stale


def _store_prices(
    conn: duckdb.DuckDBPyConnection, sym: str, source: str,
    rows: list[tuple[date, float]], span: tuple[date, date],
    stale: tuple[date, date] | None,
) -> int:
    """Write fetched (day, price_usd) rows for `sym`, keeping only days
    inside `span`. A day that already has a row keeps it (ON
    CONFLICT DO NOTHING), except in the `stale` span: its rows are deleted
    first, in the same transaction, so the fetched prices replace them.
    Only the days from the first to the last one fetched are deleted. So
    an answer with no row deletes nothing, and one that starts later than
    the stored prices keeps the older ones: a provider drops the history
    of a delisted coin, and the stored prices are then the only ones.
    The caller runs this only after a fetch succeeds, so a failed fetch
    leaves the stored prices in place. Returns the rows offered."""
    first_day, last_day = span
    fetched_at = int(time.time())
    held = [(day, sym, price, source, fetched_at)
            for day, price in rows if first_day <= day <= last_day]
    if not held:
        return 0
    if stale is not None:
        days = [row[0] for row in held]
        stale = max(stale[0], min(days)), min(stale[1], max(days))
    with _transaction(conn):
        if stale is not None:
            conn.execute(
                """DELETE FROM coin_prices
                   WHERE instrument_external_id = ?
                     AND source = ?
                     AND as_of_date BETWEEN ? AND ?""",
                [sym, source, *stale])
        conn.executemany(
            """INSERT INTO coin_prices
               (as_of_date, instrument_external_id, price_usd,
                source, fetched_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT DO NOTHING""",
            held)
    return len(held)


def _empty_answer(sym: str, source: str, mode: str) -> int:
    """Log a fetch that answered with no price for a day in the span, and
    return the failures it counts as: one in full mode, which is to replace
    the stored prices, and none in missing mode. A coin whose history the
    provider dropped answers so at every fill."""
    log.warning("%s: %s answered with no price for these days; the stored "
                "prices stay", sym, source)
    return 1 if mode == "full" else 0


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

      - 'missing': fetch (held, unpriced) gaps per coin, and the days
        since the latest priced one. Always re-fetches that day too —
        the price stored for "today" on any previous run was an
        INTRADAY snapshot, not a close, so the next run upgrades it to
        the close price. Used by `load` (price fill is default;
        --no-fetch-prices to skip) and `fetch-prices --missing`.
      - 'full':    re-fetch the full held span per coin and replace
        the coin_prices rows sourced from the active provider.
        Used by `fetch-prices` (no flag) for corruption
        recovery (the provider occasionally returns bad values
        for individual days).

    A coin whose fetch fails is logged and skipped, and keeps the prices
    it has; so does one whose fetch answers with no price (_empty_answer).
    Returns (coins_fetched, prices_written, failures), a failed coin
    lookup counted as one failure."""
    if mode not in ("missing", "full"):
        raise ValueError(f"unknown fetch mode: {mode!r}")

    mapping, complete = ensure_coin_mapping(
        conn, client, retry_unmatched=mode == "full")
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
    spans = held_spans(conn)
    for sym, coin_id in sorted(mapping.items()):
        span = spans[sym]
        _drop_outside(conn, sym, PRICE_PROVIDER, span)
        window = _fetch_window(conn, sym, PRICE_PROVIDER, mode, span)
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

        n = _store_prices(conn, sym, PRICE_PROVIDER, rows, span, stale)
        if not n:
            failures += _empty_answer(sym, PRICE_PROVIDER, mode)
            continue
        coins_fetched += 1
        prices_written += n
        log.info("  %s: wrote %d daily price(s)", sym, n)

    if mode == "full" and complete:
        _drop_unfetched(conn, PRICE_PROVIDER, mapping)
    return coins_fetched, prices_written, failures


# The days a balance changed with no price of any source. USD is the
# reference currency and never takes a price.
_UNPRICED_CHANGES = f"""
    SELECT d.instrument_external_id, d.as_of_date
    FROM ({_CHANGE_DAYS}) d
    ANTI JOIN coin_prices cp
      ON cp.instrument_external_id = d.instrument_external_id
     AND cp.as_of_date = d.as_of_date
    WHERE d.instrument_external_id <> 'USD'"""


def drop_derived_prices(conn: duckdb.DuckDBPyConnection) -> None:
    """Delete every row derive_prices wrote (DERIVED_SOURCES)."""
    conn.execute("DELETE FROM coin_prices WHERE source IN (?, ?)",
                 list(DERIVED_SOURCES))


def derive_prices(conn: duckdb.DuckDBPyConnection) -> tuple[int, int]:
    """Price held days that no fetch priced, from scratch. The derived
    rows of the last fill are dropped first. Then an unpriced day takes
    the first of:

      1. CoinTracking's own price for that day (portfolio_prices), in
         USD: as stated by a USD-quoted portfolio, else times the
         Frankfurter rate of the portfolio's quote currency on that day.
         A USD-quoted portfolio comes first, then the lowest portfolio
         id. A zero is no price. Any day of the instrument's span takes
         one (_HELD_SPANS). Source CT_SOURCE.
      2. The next price within BACKFILL_MAX_DAYS that was fetched or
         taken from CoinTracking, never one this step wrote. Only a day
         the balance changed takes one: on any other day a reader goes on
         with the price before it. A coin bought before its Binance pair
         was listed is the common case. Source BACKFILL_SOURCE.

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
                SELECT pp.as_of_date, pp.instrument_external_id,
                       CASE WHEN pp.quote_currency = 'USD' THEN pp.price
                            -- DOUBLE: a DECIMAL product would carry 36 digits
                            -- of scale and overflow.
                            ELSE CAST(CAST(pp.price AS DOUBLE)
                                      * CAST(fx.price_usd AS DOUBLE)
                                      AS DECIMAL(38, 18))
                       END AS price_usd,
                       row_number() OVER (
                           PARTITION BY pp.instrument_external_id, pp.as_of_date
                           ORDER BY pp.quote_currency <> 'USD',
                                    pp.portfolio_external_id,
                                    pp.quote_currency) AS pick
                FROM portfolio_prices pp
                JOIN ({_HELD_SPANS}) s
                  ON s.instrument_external_id = pp.instrument_external_id
                 AND pp.as_of_date BETWEEN s.first_day AND s.last_day
                ANTI JOIN coin_prices cp
                  ON cp.instrument_external_id = pp.instrument_external_id
                 AND cp.as_of_date = pp.as_of_date
                LEFT JOIN coin_prices fx
                  ON fx.instrument_external_id = pp.quote_currency
                 AND fx.as_of_date = pp.as_of_date
                 AND fx.source = ?
                WHERE pp.price > 0
                  AND pp.instrument_external_id <> 'USD'
                  AND (pp.quote_currency = 'USD' OR fx.price_usd IS NOT NULL)
            )
            WHERE pick = 1
        """, [CT_SOURCE, fetched_at, utc_today(), FX_PROVIDER])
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
                FROM ({_UNPRICED_CHANGES}) g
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
    log.info("price-fill: %d day(s) priced from CoinTracking's own "
             "prices, %d from the next price within %d days",
             from_ct, backfilled, BACKFILL_MAX_DAYS)
    left = conn.execute(f"""
        SELECT instrument_external_id, COUNT(*)
        FROM ({_UNPRICED_CHANGES}) GROUP BY 1 ORDER BY 1""").fetchall()
    if left:
        log.info("price-fill: %d day(s) a balance changed have no USD price: %s",
                 sum(n for _, n in left),
                 ", ".join(f"{sym} ({n})" for sym, n in left))
    return from_ct, backfilled


def fetch_fx_rates(
    conn: duckdb.DuckDBPyConnection,
    client: FrankfurterClient,
    mode: str,
) -> tuple[int, int, int]:
    """Fill USD-equivalent prices for each FIAT held as cash in
    positions_daily or quoted by CoinTracking in portfolio_prices — EUR,
    CHF, etc. (fiat_spans). Inserted into coin_prices with
    source='frankfurter'; the same modes and failure handling as
    the crypto fetcher (missing = ON CONFLICT DO NOTHING +
    re-fetch latest; full = replace the rates).

    ECB doesn't publish weekend rates; the client forward-fills
    across weekends and ECB holidays (standard FX-rate
    convention), so every day of the span carries a rate while the
    ECB publishes the currency.

    Returns (fiats_fetched, prices_written, failures)."""
    if mode not in ("missing", "full"):
        raise ValueError(f"unknown fetch mode: {mode!r}")

    spans = fiat_spans(conn)
    if not spans:
        return 0, 0, 0

    if mode == "full":
        log.warning("fetch FX full re-fetch: every stored %s rate is "
                    "replaced", FX_PROVIDER)

    fiats_fetched = 0
    prices_written = 0
    failures = 0
    for fiat, span in sorted(spans.items()):
        _drop_outside(conn, fiat, FX_PROVIDER, span)
        window = _fetch_window(conn, fiat, FX_PROVIDER, mode, span)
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

        n = _store_prices(conn, fiat, FX_PROVIDER, rows, span, stale)
        if not n:
            failures += _empty_answer(fiat, FX_PROVIDER, mode)
            continue
        fiats_fetched += 1
        prices_written += n
        log.info("  %s: wrote %d daily rate(s)", fiat, n)

    if mode == "full":
        _drop_unfetched(conn, FX_PROVIDER, spans)
    return fiats_fetched, prices_written, failures


def fill(conn: duckdb.DuckDBPyConnection, mode: str) -> int:
    """The price fill in `mode` ('missing' or 'full', see
    fetch_coin_prices): USD prices from the crypto provider, then fiat
    rates, then the derived prices for the days still unpriced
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
