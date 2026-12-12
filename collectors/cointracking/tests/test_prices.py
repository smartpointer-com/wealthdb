"""The USD price fill (prices.py) against a synthetic DuckDB silver and
stub provider clients. No network; synthetic holdings and prices only.
"""
from __future__ import annotations

import logging
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import load as loader  # noqa: E402
import prices  # noqa: E402

D1, D2, D3 = date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3)


def _fresh_db(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(str(tmp_path / "cointracking.duckdb"))
    loader.apply_migrations(conn)
    return conn


def _held(conn, sym: str, days) -> None:
    for d in days:
        conn.execute(
            "INSERT INTO positions_daily VALUES (?, 'cu_1', 'cu_1:ExchangeA', "
            "?, 1, 1)", [d, sym])


def _price_rows(conn, source: str) -> dict[date, Decimal]:
    return dict(conn.execute(
        "SELECT as_of_date, price_usd FROM coin_prices WHERE source = ?",
        [source]).fetchall())


class _Coins:
    """A price client that returns `rows`, or raises when given none."""

    def __init__(self, rows=None):
        self.rows = rows

    def ohlcv_historical(self, coin_id, from_ts, to_ts):
        if self.rows is None:
            raise RuntimeError("provider down")
        return self.rows

    fetch_fiat_to_usd = ohlcv_historical


def _coin_db(tmp_path):
    conn = _fresh_db(tmp_path)
    _held(conn, "BTC", (D1, D2, D3))
    conn.execute("INSERT INTO coin_mapping VALUES "
                 "('BTC', 'binance', 'BTCUSDT', NULL, 0)")
    conn.execute("INSERT INTO coin_prices VALUES (?, 'BTC', 100, 'binance', 0)",
                 [D3])
    return conn


def test_a_failed_price_fetch_keeps_the_stored_price(tmp_path):
    conn = _coin_db(tmp_path)
    assert prices.fetch_coin_prices(conn, _Coins(), "missing") == (0, 0)
    assert _price_rows(conn, "binance") == {D3: Decimal(100)}


def test_the_missing_fill_replaces_the_latest_priced_day(tmp_path):
    # The stored latest day was an intraday price; the fill replaces it
    # with the fetched close and adds the held days still unpriced. A day
    # outside the held range is not stored.
    conn = _coin_db(tmp_path)
    client = _Coins([(D1, 1.0), (D2, 2.0), (D3, 3.0), (date(2024, 1, 4), 4.0)])
    assert prices.fetch_coin_prices(conn, client, "missing") == (1, 3)
    assert _price_rows(conn, "binance") == {
        D1: Decimal(1), D2: Decimal(2), D3: Decimal(3)}


def test_the_full_fill_replaces_every_price_of_its_provider(tmp_path):
    # Full mode drops the provider's rows and fetches the whole held
    # range, so a stored day the fetch no longer returns is gone. Rows of
    # the other provider stay.
    conn = _coin_db(tmp_path)
    conn.execute("INSERT INTO coin_prices VALUES (?, 'BTC', 7, 'binance', 0)",
                 [D1])
    conn.execute(
        "INSERT INTO coin_prices VALUES (?, 'EUR', 1.1, 'frankfurter', 0)", [D1])
    client = _Coins([(D2, 2.0), (D3, 3.0)])
    assert prices.fetch_coin_prices(conn, client, "full") == (1, 2)
    assert _price_rows(conn, "binance") == {D2: Decimal(2), D3: Decimal(3)}
    assert _price_rows(conn, "frankfurter") == {D1: Decimal("1.1")}


def test_the_full_fx_fill_replaces_every_rate(tmp_path):
    conn = _fresh_db(tmp_path)
    _held(conn, "EUR", (D1, D2))
    conn.execute(
        "INSERT INTO coin_prices VALUES (?, 'EUR', 1.1, 'frankfurter', 0)", [D1])
    conn.execute("INSERT INTO coin_prices VALUES (?, 'BTC', 5, 'binance', 0)",
                 [D1])
    assert prices.fetch_fx_rates(conn, _Coins([(D2, 1.2)]), "full") == (1, 1)
    assert _price_rows(conn, "frankfurter") == {D2: Decimal("1.2")}
    assert _price_rows(conn, "binance") == {D1: Decimal(5)}


def test_a_failed_fx_fetch_keeps_the_stored_rate(tmp_path):
    conn = _fresh_db(tmp_path)
    _held(conn, "EUR", (D1, D2))
    conn.execute(
        "INSERT INTO coin_prices VALUES (?, 'EUR', 1.1, 'frankfurter', 0)", [D2])
    assert prices.fetch_fx_rates(conn, _Coins(), "missing") == (0, 0)
    assert _price_rows(conn, "frankfurter") == {D2: Decimal("1.1")}


@pytest.mark.parametrize("fetch", [
    lambda conn, mode: prices.fetch_coin_prices(conn, _Coins(), mode),
    lambda conn, mode: prices.fetch_fx_rates(conn, _Coins(), mode),
    prices.fill,
])
def test_an_unknown_mode_is_refused(tmp_path, fetch):
    with pytest.raises(ValueError, match="unknown fetch mode"):
        fetch(_fresh_db(tmp_path), "some")


def test_the_coin_mapping_is_looked_up_once(tmp_path, monkeypatch):
    # A held coin is looked up the first time and read from coin_mapping
    # after; a coin with no provider pair is remembered as unmapped.
    conn = _fresh_db(tmp_path)
    _held(conn, "BTC", (D1,))
    _held(conn, "XYZ", (D1,))
    calls = []

    def build_mapping(client, missing):
        calls.append(list(missing))
        return {"BTC": "BTCUSDT"}
    monkeypatch.setattr(prices, "build_mapping", build_mapping)
    assert prices.ensure_coin_mapping(conn, _Coins()) == {"BTC": "BTCUSDT"}
    assert prices.ensure_coin_mapping(conn, _Coins()) == {"BTC": "BTCUSDT"}
    assert calls == [["BTC", "XYZ"]]
    assert sorted(conn.execute(
        "SELECT instrument_external_id, provider_coin_id FROM coin_mapping"
    ).fetchall()) == [("BTC", "BTCUSDT"), ("XYZ", None)]


@pytest.mark.parametrize("mode", ["missing", "full"])
def test_fill_drops_the_derived_prices_then_fetches_then_derives(
        tmp_path, monkeypatch, mode):
    conn = _fresh_db(tmp_path)
    steps = []
    monkeypatch.setattr(prices, "BinanceClient", lambda api_key: "coins")
    monkeypatch.setattr(prices, "FrankfurterClient", lambda: "fx")
    monkeypatch.setattr(prices, "drop_derived_prices",
                        lambda c: steps.append(("drop",)))
    monkeypatch.setattr(prices, "fetch_coin_prices",
                        lambda c, client, mode: steps.append(
                            ("coins", client, mode)) or (0, 0))
    monkeypatch.setattr(prices, "fetch_fx_rates",
                        lambda c, client, mode: steps.append(
                            ("fx", client, mode)) or (0, 0))
    monkeypatch.setattr(prices, "derive_prices",
                        lambda c: steps.append(("derive",)))
    prices.fill(conn, mode)
    assert steps == [("drop",), ("coins", "coins", mode), ("fx", "fx", mode),
                     ("derive",)]


def _one_export(tmp_path: Path) -> list[str]:
    run = tmp_path / "bronze" / "20240201T000000Z"
    (run / "cu_1").mkdir(parents=True)
    (run / "cu_1" / "trades.csv").write_text(
        '"Type","Buy","Cur.","Sell","Cur.","Fee","Cur.","Exchange",'
        '"Group","Comment","Date","LPN","Tx-ID"\n'
        '"Deposit","1","BTC","","","","","ExchangeA","","",'
        '"2024-01-10 10:00:00","",""\n', encoding="utf-8")
    (run / "run.json").write_text(
        '{"portfolios": [{"id": "1", "name": "test"}], "status": "complete"}',
        encoding="utf-8")
    return ["--bronze-dir", str(tmp_path / "bronze"),
            "--silver-db", str(tmp_path / "silver.duckdb")]


def test_load_fills_missing_prices_unless_told_not_to(tmp_path, monkeypatch):
    modes = []
    monkeypatch.setattr(prices, "fill", lambda conn, mode: modes.append(mode))
    argv = _one_export(tmp_path)
    assert loader.main([*argv, "--no-fetch-prices"]) == 0
    assert modes == []
    assert loader.main(argv) == 0
    assert modes == ["missing"]


def _ct_price(conn, day, portfolio, sym, quote, price) -> None:
    conn.execute("INSERT INTO portfolio_prices VALUES (?, ?, ?, ?, ?, 1)",
                 [day, portfolio, sym, quote, price])


def _price(conn, day, sym, price, source) -> None:
    conn.execute("INSERT INTO coin_prices VALUES (?, ?, ?, ?, 0)",
                 [day, sym, price, source])


def _all_prices(conn) -> list[tuple]:
    return conn.execute(
        "SELECT as_of_date, instrument_external_id, price_usd, source "
        "FROM coin_prices ORDER BY ALL").fetchall()


def test_a_held_day_no_fetch_priced_takes_cointrackings_own_price(tmp_path):
    # A USD-quoted price is taken as stated, a EUR-quoted one at the day's
    # EUR rate. A USD-quoted portfolio wins over a EUR-quoted one.
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (D1, D2, D3))
    _price(conn, D3, "XYZ", 30, "binance")
    _ct_price(conn, D1, "cu_2", "XYZ", "USD", 10)
    _ct_price(conn, D1, "cu_1", "XYZ", "EUR", 99)
    _ct_price(conn, D2, "cu_1", "XYZ", "EUR", 16)
    _price(conn, D1, "EUR", "1.25", "frankfurter")
    _price(conn, D2, "EUR", "1.25", "frankfurter")
    _ct_price(conn, D3, "cu_2", "XYZ", "USD", 31)
    assert prices.derive_prices(conn) == (2, 0)
    assert _price_rows(conn, "cointracking") == {
        D1: Decimal(10), D2: Decimal(20)}


def test_usd_and_a_quote_without_a_rate_take_no_cointracking_price(tmp_path):
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (D1,))
    _held(conn, "USD", (D1,))
    _ct_price(conn, D1, "cu_1", "XYZ", "EUR", 16)
    _ct_price(conn, D1, "cu_1", "USD", "EUR", "0.8")
    _price(conn, D2, "XYZ", 30, "binance")
    assert prices.derive_prices(conn) == (0, 1)
    assert _price_rows(conn, "backfill") == {D1: Decimal(30)}
    assert conn.execute("SELECT COUNT(*) FROM coin_prices "
                        "WHERE instrument_external_id = 'USD'").fetchone() == (0,)


def test_the_backfill_never_copies_a_backfilled_price(tmp_path, caplog):
    # A day within the window of a known price takes it. A day beyond it
    # stays unpriced, however many fills run, though a backfilled day lies
    # within its own window.
    caplog.set_level(logging.INFO, logger="cointracking.load")
    first = date(2024, 12, 31)
    near, far = date(2024, 3, 1), date(2023, 6, 1)
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (far, near, first))
    _price(conn, first, "XYZ", 50, "binance")
    for _ in range(3):
        assert prices.derive_prices(conn) == (0, 1)
    assert _price_rows(conn, "backfill") == {near: Decimal(50)}
    assert "1 held day(s) have no USD price: XYZ (1)" in caplog.text


def test_the_backfill_copies_a_price_taken_from_cointracking(tmp_path):
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (D1, D3))
    _ct_price(conn, D3, "cu_1", "XYZ", "EUR", 16)
    _price(conn, D3, "EUR", "1.25", "frankfurter")
    assert prices.derive_prices(conn) == (1, 1)
    assert _price_rows(conn, "backfill") == {D1: Decimal(20)}


def test_a_derived_price_gives_way_to_a_fetched_one(tmp_path):
    # Each fill derives from scratch: a day a later fetch priced loses its
    # derived row, and an unchanged silver derives the same rows again.
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (D1, D2))
    _ct_price(conn, D1, "cu_1", "XYZ", "USD", 10)
    _price(conn, D2, "XYZ", 20, "binance")
    prices.derive_prices(conn)
    before = _all_prices(conn)
    prices.derive_prices(conn)
    assert _all_prices(conn) == before
    _price(conn, D1, "XYZ", 11, "binance")
    assert prices.derive_prices(conn) == (0, 0)
    assert _all_prices(conn) == [
        (D1, "XYZ", Decimal(11), "binance"),
        (D2, "XYZ", Decimal(20), "binance")]
