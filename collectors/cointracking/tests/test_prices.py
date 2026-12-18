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

import fetch_prices  # noqa: E402
import load as loader  # noqa: E402
import prices  # noqa: E402

D1, D2, D3 = date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3)
D4, D5 = date(2024, 1, 4), date(2024, 1, 5)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    """Today is D3, unless a test sets another day."""
    def is_(day: date) -> None:
        monkeypatch.setattr(prices, "utc_today", lambda: day)
    is_(D3)
    return is_


def _fresh_db(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(str(tmp_path / "cointracking.duckdb"))
    loader.apply_migrations(conn)
    return conn


def _held(conn, sym: str, days, amount=1, wallet="cu_1:ExchangeA") -> None:
    for d in days:
        conn.execute(
            "INSERT INTO positions_daily VALUES (?, 'cu_1', ?, ?, ?, 1)",
            [d, wallet, sym, amount])


def _price_rows(conn, source: str) -> dict[date, Decimal]:
    return dict(conn.execute(
        "SELECT as_of_date, price_usd FROM coin_prices WHERE source = ?",
        [source]).fetchall())


class _Coins:
    """A price client that returns `rows`, or raises when given none or
    when asked for one of `down`."""

    def __init__(self, rows=None, down=()):
        self.rows = rows
        self.down = down

    def ohlcv_historical(self, coin_id, from_ts, to_ts):
        if self.rows is None or coin_id in self.down:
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
    assert prices.fetch_coin_prices(conn, _Coins(), "missing") == (0, 0, 1)
    assert _price_rows(conn, "binance") == {D3: Decimal(100)}


def test_the_missing_fill_replaces_the_latest_priced_day(tmp_path):
    # The stored latest day was an intraday price; the fill replaces it
    # with the fetched close and adds the held days still unpriced. A day
    # after today is not stored.
    conn = _coin_db(tmp_path)
    client = _Coins([(D1, 1.0), (D2, 2.0), (D3, 3.0), (D4, 4.0)])
    assert prices.fetch_coin_prices(conn, client, "missing") == (1, 3, 0)
    assert _price_rows(conn, "binance") == {
        D1: Decimal(1), D2: Decimal(2), D3: Decimal(3)}


def test_the_full_fill_replaces_every_price_of_its_provider(tmp_path):
    # Full mode fetches the whole held range in place of the stored rows.
    # A stored day between the first and the last day of the answer that
    # it leaves out is gone, and so is a coin that is not held. A day
    # before the answer and the rows of the other provider stay.
    conn = _coin_db(tmp_path)
    for day in (D1, D2):
        _price(conn, day, "BTC", 7, "binance")
    client = _Coins([(D1, 1.0), (D3, 3.0)])
    assert prices.fetch_coin_prices(conn, client, "full") == (1, 2, 0)
    assert _price_rows(conn, "binance") == {D1: Decimal(1), D3: Decimal(3)}


def test_the_full_fill_keeps_a_price_from_before_the_answer(tmp_path):
    conn = _coin_db(tmp_path)
    conn.execute("INSERT INTO coin_prices VALUES (?, 'BTC', 7, 'binance', 0)",
                 [D1])
    conn.execute("INSERT INTO coin_prices VALUES (?, 'OLD', 7, 'binance', 0)",
                 [D2])
    conn.execute(
        "INSERT INTO coin_prices VALUES (?, 'EUR', 1.1, 'frankfurter', 0)", [D1])
    client = _Coins([(D2, 2.0), (D3, 3.0)])
    assert prices.fetch_coin_prices(conn, client, "full") == (1, 2, 0)
    assert _price_rows(conn, "binance") == {
        D1: Decimal(7), D2: Decimal(2), D3: Decimal(3)}
    assert _price_rows(conn, "frankfurter") == {D1: Decimal("1.1")}


@pytest.mark.parametrize("mode, failures", [("missing", 0), ("full", 1)])
@pytest.mark.parametrize("answer", [[], [(D5, 5.0)]])
def test_an_answer_with_no_price_keeps_the_stored_ones(tmp_path, caplog, mode,
                                                       failures, answer):
    # Binance purges a delisted coin's history while its pair stays listed.
    conn = _coin_db(tmp_path)
    _held(conn, "EUR", (D1,))
    _price(conn, D3, "EUR", 1, "frankfurter")
    client = _Coins(answer)
    assert prices.fetch_coin_prices(conn, client, mode) == (0, 0, failures)
    assert prices.fetch_fx_rates(conn, client, mode) == (0, 0, failures)
    assert _price_rows(conn, "binance") == {D3: Decimal(100)}
    assert _price_rows(conn, "frankfurter") == {D3: Decimal(1)}
    assert caplog.text.count("answered with no price") == 2


class _Asked(_Coins):
    """A client that records the span of days each call asks for."""

    def __init__(self, rows):
        super().__init__(rows)
        self.spans = []

    def ohlcv_historical(self, coin_id, from_ts, to_ts):
        # The coin fetch pads a day on each side.
        self.spans.append((date.fromtimestamp(from_ts + 86400 + 43200),
                           date.fromtimestamp(to_ts - 86400 + 43200)))
        return self.rows

    def fetch_fiat_to_usd(self, fiat, from_date, to_date):
        self.spans.append((from_date, to_date))
        return self.rows


_FIVE = [(d, float(i)) for i, d in enumerate((D1, D2, D3, D4, D5), 1)]


@pytest.mark.parametrize("mode", ["missing", "full"])
def test_a_coin_still_held_is_priced_up_to_today(tmp_path, today, mode):
    # Bought once and never touched: positions_daily has its one row.
    today(D4)
    conn = _fresh_db(tmp_path)
    _held(conn, "BTC", (D1,))
    conn.execute("INSERT INTO coin_mapping VALUES "
                 "('BTC', 'binance', 'BTCUSDT', NULL, 0)")
    client = _Asked(_FIVE)
    prices.fetch_coin_prices(conn, client, mode)
    assert client.spans == [(D1, D4)]
    assert list(_price_rows(conn, "binance")) == [D1, D2, D3, D4]
    # The next day's fill fetches the latest priced day and what follows.
    today(D5)
    prices.fetch_coin_prices(conn, client, "missing")
    assert client.spans[1:] == [(D4, D5)]
    assert list(_price_rows(conn, "binance")) == [D1, D2, D3, D4, D5]


def test_a_coin_is_priced_up_to_the_day_its_last_balance_is_gone(
        tmp_path, today):
    # One wallet is emptied on D2, the other on D4, which a flow falls on.
    today(D5)
    conn = _fresh_db(tmp_path)
    _held(conn, "BTC", (D1,))
    _held(conn, "BTC", (D2,), amount=0)
    _held(conn, "BTC", (D3,), wallet="cu_1:ExchangeB")
    _held(conn, "BTC", (D4,), amount=0, wallet="cu_1:ExchangeB")
    assert prices.held_spans(conn) == {"BTC": (D1, D4)}
    conn.execute("INSERT INTO coin_mapping VALUES "
                 "('BTC', 'binance', 'BTCUSDT', NULL, 0)")
    prices.fetch_coin_prices(conn, _Coins(_FIVE), "missing")
    assert list(_price_rows(conn, "binance")) == [D1, D2, D3, D4]


def test_a_price_outside_the_span_is_dropped(tmp_path, today):
    # The coin was priced up to D5 when an export brings its sale on D3.
    # No fetch is needed for it, so a provider that is down changes nothing.
    today(D5)
    conn = _fresh_db(tmp_path)
    _held(conn, "BTC", (D1,))
    conn.execute("INSERT INTO coin_mapping VALUES "
                 "('BTC', 'binance', 'BTCUSDT', NULL, 0)")
    prices.fetch_coin_prices(conn, _Coins(_FIVE), "missing")
    _held(conn, "BTC", (D3,), amount=0)
    client = _Asked(_FIVE)
    prices.fetch_coin_prices(conn, _Coins(), "missing")
    assert list(_price_rows(conn, "binance")) == [D1, D2, D3]
    prices.fetch_coin_prices(conn, client, "missing")
    assert client.spans == [(D3, D3)]
    assert list(_price_rows(conn, "binance")) == [D1, D2, D3]


def test_a_span_starts_on_the_first_day_held(tmp_path, today):
    # A balance below zero, as a missing import leaves one, is not held,
    # and an instrument that only ever had one has no span.
    today(D5)
    conn = _fresh_db(tmp_path)
    _held(conn, "BTC", (D1,), amount=-1)
    _held(conn, "BTC", (D2,))
    _held(conn, "ETH", (D1, D2), amount=-1)
    assert prices.held_spans(conn) == {"BTC": (D2, D5)}
    assert prices.derive_prices(conn) == (0, 0)


def test_a_balance_dated_after_the_utc_day_is_in_the_span(tmp_path):
    conn = _fresh_db(tmp_path)
    _held(conn, "BTC", (D4,))
    assert prices.held_spans(conn) == {"BTC": (D4, D4)}


def test_a_quote_currency_is_filled_on_the_days_it_quotes(tmp_path, today):
    # No wallet holds EUR: its rates run over CoinTracking's prices in it,
    # and the day after the next export is fetched from the latest rate.
    today(D5)
    conn = _fresh_db(tmp_path)
    for day in (D2, D3):
        _ct_price(conn, day, "cu_1", "XYZ", "EUR", 16)
    _ct_price(conn, D1, "cu_2", "XYZ", "USD", 16)
    client = _Asked(_FIVE)
    assert prices.fetch_fx_rates(conn, client, "missing") == (1, 2, 0)
    assert list(_price_rows(conn, "frankfurter")) == [D2, D3]
    _ct_price(conn, D4, "cu_1", "XYZ", "EUR", 16)
    prices.fetch_fx_rates(conn, client, "missing")
    prices.fetch_fx_rates(conn, client, "full")
    assert client.spans == [(D2, D3), (D3, D4), (D2, D4)]
    assert list(_price_rows(conn, "frankfurter")) == [D2, D3, D4]


def test_a_fiat_held_and_quoted_is_filled_over_both(tmp_path, today):
    today(D4)
    conn = _fresh_db(tmp_path)
    _held(conn, "EUR", (D2,))
    _ct_price(conn, D1, "cu_1", "XYZ", "EUR", 16)
    _held(conn, "CHF", (D1,))
    _held(conn, "CHF", (D2,), amount=0)
    _ct_price(conn, D3, "cu_1", "XYZ", "CHF", 16)
    assert prices.fiat_spans(conn) == {"EUR": (D1, D4), "CHF": (D1, D3)}


def test_a_failed_full_fill_keeps_the_prices_of_that_coin(tmp_path):
    # The other coin is replaced all the same.
    conn = _coin_db(tmp_path)
    _held(conn, "ETH", (D1, D2))
    conn.execute("INSERT INTO coin_mapping VALUES "
                 "('ETH', 'binance', 'ETHUSDT', NULL, 0)")
    conn.execute("INSERT INTO coin_prices VALUES (?, 'ETH', 9, 'binance', 0)",
                 [D2])
    client = _Coins([(D2, 2.0)], down=("BTCUSDT",))
    assert prices.fetch_coin_prices(conn, client, "full") == (1, 1, 1)
    assert _all_prices(conn) == [(D2, "ETH", Decimal(2), "binance"),
                                 (D3, "BTC", Decimal(100), "binance")]
    assert prices.fetch_coin_prices(conn, _Coins(), "full") == (0, 0, 2)
    assert len(_all_prices(conn)) == 2


def test_the_full_fx_fill_replaces_every_rate(tmp_path):
    conn = _fresh_db(tmp_path)
    _held(conn, "EUR", (D1, D2))
    conn.execute(
        "INSERT INTO coin_prices VALUES (?, 'EUR', 1.1, 'frankfurter', 0)", [D2])
    conn.execute("INSERT INTO coin_prices VALUES (?, 'BTC', 5, 'binance', 0)",
                 [D1])
    conn.execute(
        "INSERT INTO coin_prices VALUES (?, 'CHF', 1, 'frankfurter', 0)", [D1])
    assert prices.fetch_fx_rates(conn, _Coins([(D2, 1.2)]), "full") == (1, 1, 0)
    assert _price_rows(conn, "frankfurter") == {D2: Decimal("1.2")}
    assert _price_rows(conn, "binance") == {D1: Decimal(5)}


@pytest.mark.parametrize("mode", ["missing", "full"])
def test_a_failed_fx_fetch_keeps_the_stored_rate(tmp_path, mode):
    conn = _fresh_db(tmp_path)
    _held(conn, "EUR", (D1, D2))
    conn.execute(
        "INSERT INTO coin_prices VALUES (?, 'EUR', 1.1, 'frankfurter', 0)", [D2])
    assert prices.fetch_fx_rates(conn, _Coins(), mode) == (0, 0, 1)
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
    for _ in range(2):
        assert prices.ensure_coin_mapping(conn, _Coins()) == (
            {"BTC": "BTCUSDT"}, True)
    assert calls == [["BTC", "XYZ"]]
    assert sorted(conn.execute(
        "SELECT instrument_external_id, provider_coin_id FROM coin_mapping"
    ).fetchall()) == [("BTC", "BTCUSDT"), ("XYZ", None)]


def test_the_full_fill_looks_up_a_coin_without_a_pair_again(
        tmp_path, monkeypatch):
    # A fiat never has one, so it is not asked for.
    conn = _fresh_db(tmp_path)
    for sym in ("XYZ", "EUR"):
        _held(conn, sym, (D1,))
        conn.execute("INSERT INTO coin_mapping VALUES "
                     "(?, 'binance', NULL, NULL, 0)", [sym])
    calls = []

    def build_mapping(client, missing):
        calls.append(list(missing))
        return {"XYZ": "XYZUSDT"}
    monkeypatch.setattr(prices, "build_mapping", build_mapping)
    client = _Coins([(D1, 1.0)])
    assert prices.fetch_coin_prices(conn, client, "missing") == (0, 0, 0)
    assert calls == []
    assert prices.fetch_coin_prices(conn, client, "full") == (1, 1, 0)
    assert calls == [["XYZ"]]


def _lookup_down(client, missing):
    raise RuntimeError("lookup down")


@pytest.mark.parametrize("mode", ["missing", "full"])
def test_a_failed_lookup_skips_only_the_new_coins(tmp_path, monkeypatch,
                                                  caplog, mode):
    # The coins already mapped are fetched, and a price of any other coin
    # stays. Nothing is cached for the new coin, so the next fill looks it
    # up again.
    conn = _coin_db(tmp_path)
    _held(conn, "XYZ", (D1,))
    _price(conn, D1, "XYZ", 5, "binance")
    monkeypatch.setattr(prices, "build_mapping", _lookup_down)
    client = _Coins([(D3, 3.0)])
    assert prices.fetch_coin_prices(conn, client, mode) == (1, 1, 1)
    assert "lookup down" in caplog.text
    assert _all_prices(conn) == [(D1, "XYZ", Decimal(5), "binance"),
                                 (D3, "BTC", Decimal(3), "binance")]
    monkeypatch.setattr(prices, "build_mapping",
                        lambda client, missing: {"XYZ": "XYZUSDT"})
    assert prices.ensure_coin_mapping(conn, client) == (
        {"BTC": "BTCUSDT", "XYZ": "XYZUSDT"}, True)


def _provider_down(monkeypatch) -> None:
    monkeypatch.setattr(prices, "build_mapping", _lookup_down)
    monkeypatch.setattr(prices, "BinanceClient", lambda api_key: _Coins())
    monkeypatch.setattr(prices, "FrankfurterClient", _Coins)


def test_a_fill_without_its_providers_still_derives(tmp_path, monkeypatch):
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (D1,))
    _held(conn, "EUR", (D1,))
    _ct_price(conn, D1, "cu_1", "XYZ", "USD", 10)
    _provider_down(monkeypatch)
    # The coin lookup and the one rate fetch fail.
    assert prices.fill(conn, "missing") == 2
    assert _price_rows(conn, "cointracking") == {D1: Decimal(10)}


def test_a_fill_that_raises_still_derives(tmp_path, monkeypatch):
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (D1,))
    _ct_price(conn, D1, "cu_1", "XYZ", "USD", 10)

    def broken(conn, client, mode):
        raise duckdb.Error("no such table")
    monkeypatch.setattr(prices, "fetch_coin_prices", broken)
    with pytest.raises(duckdb.Error, match="no such table"):
        prices.fill(conn, "missing")
    assert _price_rows(conn, "cointracking") == {D1: Decimal(10)}


def test_a_derivation_that_fails_keeps_the_derived_prices(tmp_path,
                                                          monkeypatch):
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (D1,))
    _price(conn, D1, "XYZ", 10, "cointracking")
    monkeypatch.setattr(prices, "_UNPRICED_CHANGES", "SELECT * FROM missing_table")
    with pytest.raises(duckdb.Error):
        prices.derive_prices(conn)
    assert _price_rows(conn, "cointracking") == {D1: Decimal(10)}


@pytest.mark.parametrize("failures, rc", [(0, 0), (2, 1)])
@pytest.mark.parametrize("flags, mode", [([], "full"),
                                         (["--missing"], "missing")])
def test_fetch_prices_exits_1_when_a_fetch_failed(tmp_path, monkeypatch, flags,
                                                  mode, failures, rc):
    _fresh_db(tmp_path).close()
    modes = []
    monkeypatch.setattr(prices, "fill",
                        lambda conn, mode: modes.append(mode) or failures)
    assert fetch_prices.main(["--silver-db", str(
        tmp_path / "cointracking.duckdb"), *flags]) == rc
    assert modes == [mode]


def test_fetch_prices_leaves_a_silver_newer_than_the_code(tmp_path,
                                                         monkeypatch, caplog):
    conn = _fresh_db(tmp_path)
    newer = loader.apply_migrations(conn) + 1
    conn.execute("INSERT INTO schema_meta (silver_schema_version) VALUES (?)",
                 [newer])
    conn.close()
    monkeypatch.setattr(prices, "fill", lambda conn, mode: pytest.fail(
        "a silver newer than the code was filled"))
    assert fetch_prices.main(["--silver-db", str(
        tmp_path / "cointracking.duckdb")]) == 1
    assert f"schema version {newer}, newer than" in caplog.text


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
                            ("coins", client, mode)) or (0, 0, 1))
    monkeypatch.setattr(prices, "fetch_fx_rates",
                        lambda c, client, mode: steps.append(
                            ("fx", client, mode)) or (0, 0, 2))
    monkeypatch.setattr(prices, "derive_prices",
                        lambda c: steps.append(("derive",)))
    assert prices.fill(conn, mode) == 3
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


def test_a_failed_price_fetch_does_not_fail_the_load(tmp_path, monkeypatch):
    _provider_down(monkeypatch)
    assert loader.main(_one_export(tmp_path)) == 0
    conn = duckdb.connect(str(tmp_path / "silver.duckdb"))
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone() == (1,)
    conn.close()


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


def test_a_day_with_no_balance_change_takes_cointrackings_price_only(
        tmp_path, today):
    # XYZ is held from D2 on, with one change. CoinTracking states a price
    # for D4 too. None is copied back to D3, where a reader goes on with
    # D2's, and the one for a day before the coin was held is not taken.
    today(D4)
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (D2,))
    _ct_price(conn, D1, "cu_1", "XYZ", "USD", 8)
    _ct_price(conn, D2, "cu_1", "XYZ", "USD", 10)
    _ct_price(conn, D4, "cu_1", "XYZ", "USD", 30)
    assert prices.derive_prices(conn) == (2, 0)
    assert _price_rows(conn, "cointracking") == {
        D2: Decimal(10), D4: Decimal(30)}


def test_the_day_a_balance_reaches_zero_is_priced(tmp_path, today):
    today(D5)
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (D1,))
    _held(conn, "XYZ", (D2,), amount=0)
    _price(conn, D1, "XYZ", 10, "binance")
    _ct_price(conn, D2, "cu_1", "XYZ", "USD", 12)
    _ct_price(conn, D3, "cu_1", "XYZ", "USD", 13)
    assert prices.derive_prices(conn) == (1, 0)
    assert _price_rows(conn, "cointracking") == {D2: Decimal(12)}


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


def test_a_cointracking_price_of_zero_is_no_price(tmp_path):
    # The day takes the next known price, or a price another portfolio
    # states. A zero is not copied either.
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (D1, D2, D3))
    _ct_price(conn, D1, "cu_1", "XYZ", "USD", 0)
    _ct_price(conn, D2, "cu_1", "XYZ", "USD", 0)
    _ct_price(conn, D2, "cu_2", "XYZ", "USD", 20)
    _price(conn, D3, "XYZ", 30, "binance")
    assert prices.derive_prices(conn) == (1, 1)
    assert _price_rows(conn, "cointracking") == {D2: Decimal(20)}
    assert _price_rows(conn, "backfill") == {D1: Decimal(20)}


def test_the_backfill_never_copies_a_backfilled_price(tmp_path, caplog, today):
    # A day within the window of a known price takes it. A day beyond it
    # stays unpriced, however many fills run, though a backfilled day lies
    # within its own window.
    caplog.set_level(logging.INFO, logger="cointracking.load")
    first = date(2024, 12, 31)
    near, far = date(2024, 3, 1), date(2023, 6, 1)
    today(first)
    conn = _fresh_db(tmp_path)
    _held(conn, "XYZ", (far, near, first))
    _price(conn, first, "XYZ", 50, "binance")
    for _ in range(3):
        assert prices.derive_prices(conn) == (0, 1)
    assert _price_rows(conn, "backfill") == {near: Decimal(50)}
    assert "1 day(s) a balance changed have no USD price: XYZ (1)" in caplog.text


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
