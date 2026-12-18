#!/usr/bin/env python3
"""cointracking USD price fetcher.

Two modes:

  - Default (no flag): FULL re-fetch. Fetches the complete held span
    of every coin and fiat again, and replaces the stored rows of the
    active provider and of Frankfurter. Looks up a coin without a
    Binance pair again. Use after suspected provider data-quality issues
    (occasional bad values), or once such a coin is listed.

  - --missing: fetch only the gaps + the days from the previous
    run's latest priced one on (that day again, because it was an
    intraday snapshot when first stored). The price fill `load`
    runs by default (prices.fill). Useful when load was run with
    --no-fetch-prices and prices need to be brought up to date
    without re-running the bronze ingest.

The "held" set comes from positions_daily.amount > 0 — every coin
held on at least one day across any portfolio. A coin is priced
from the first day it is held to today, or to the day its last
balance reached zero. Other days are not fetched.

Providers: crypto from Binance public-spot (api.binance.com, no
key, no signup), USDT-denominated; the small USDT/USD basis is
absorbed into the stored price_usd values. Stablecoins (USDT, USDC,
DAI, …) are emitted as synthetic 1.0. See binance.py for the
polite-client details. Fiat from the ECB's reference rates via
Frankfurter (frankfurter.py), for fiat held as cash and for the
currencies CoinTracking quotes its prices in. Either mode ends by
pricing days still unpriced from CoinTracking's own price, or else the
next known price within a year (`prices.derive_prices`).

A coin whose fetch fails keeps the prices it has. The other coins are
still fetched, and the command exits 1. In the default mode, a fetch
that answers with no price counts as failed.
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import duckdb

from collectorkit import cli, rebuild, silver

import prices
from load import MIGRATIONS_DIR, apply_migrations

log = logging.getLogger("cointracking.fetch_prices")


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--silver-db", type=Path,
        default=Path("/data/cointracking.duckdb"),
        help="Silver DuckDB path. Default: %(default)s.",
    )
    p.add_argument(
        "--missing", action="store_true",
        help=("Fetch only (held, unpriced) gaps. Without this flag, "
              "the full held range is re-fetched (corruption-recovery "
              "default)."),
    )
    cli.add_common_args(p)
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose)

    if not args.silver_db.is_file():
        log.error("silver DB not found at %s — run `cointracking load` "
                  "first", args.silver_db)
        return 1

    conn = duckdb.connect(str(args.silver_db))
    silver.own_only(args.silver_db)
    try:
        # Bring the schema up to date, so an older silver gains the
        # price tables. A silver newer than this code is left as it is.
        rebuild.migration_path_stop(conn, MIGRATIONS_DIR, args.silver_db)
        apply_migrations(conn)
        failures = prices.fill(conn, "missing" if args.missing else "full")
    except rebuild.LoadStop as e:
        log.error("%s", e)
        return 1
    finally:
        conn.close()
    if failures:
        log.error("%d price fetch(es) failed; see above", failures)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
