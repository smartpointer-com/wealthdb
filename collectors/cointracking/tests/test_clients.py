"""The two price clients (binance.py, frankfurter.py) against a fake HTTP
session: when a request is sent again, and how far a rate is carried.
No network; synthetic prices only.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import binance  # noqa: E402
import frankfurter  # noqa: E402


class _Answer:
    def __init__(self, status, body=None, retry_after=None):
        self.status_code, self._body = status, body
        self.headers = {"Retry-After": retry_after} if retry_after else {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self._body


@pytest.fixture
def ask(monkeypatch):
    """(sleeps, ask): `ask(answers)` sends one request of a client whose
    session gives `answers` in turn and then runs out."""
    sleeps: list[float] = []
    monkeypatch.setattr(binance, "RATE_LIMIT_DELAY_S", 0)
    monkeypatch.setattr(binance.time, "sleep", sleeps.append)

    def ask(answers, client=None):
        answers = iter(answers)

        def get(*a, **kw):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer
        client = client or binance.BinanceClient()
        client.session.get = get
        return client._request("/x")
    return sleeps, ask


OK = _Answer(200, "body")


def test_a_rate_limit_backs_off_but_not_after_the_last_attempt(ask):
    sleeps, send = ask
    assert send([_Answer(429), _Answer(418), OK]) == "body"
    assert sleeps == [30, 60]
    sleeps.clear()
    with pytest.raises(RuntimeError, match="gave up on /x after 5"):
        send([_Answer(429)] * 5)
    assert sleeps == [30, 60, 120, 240]


def test_retry_after_sets_the_wait(ask):
    sleeps, send = ask
    assert send([_Answer(429, retry_after="7"), OK]) == "body"
    assert sleeps == [7]


def test_a_long_ban_is_not_waited_out_nor_asked_again(ask):
    sleeps, send = ask
    client = binance.BinanceClient()
    with pytest.raises(RuntimeError, match="answered with 418"):
        send([_Answer(418, retry_after="86400")], client)
    with pytest.raises(RuntimeError, match="not asked"):
        send([], client)
    assert sleeps == []


@pytest.mark.parametrize("failure", [
    _Answer(502), requests.ConnectionError("reset"), requests.Timeout("slow")])
def test_a_server_or_connection_error_is_tried_twice_more(ask, failure):
    sleeps, send = ask
    assert send([failure, failure, OK]) == "body"
    assert sleeps == [2, 4]
    with pytest.raises(requests.RequestException):
        send([failure] * 3)


def test_a_client_error_is_not_tried_again(ask):
    sleeps, send = ask
    with pytest.raises(requests.HTTPError):
        send([_Answer(400)])
    assert sleeps == []


def _rates(monkeypatch, days: dict, first: date, last: date):
    client = frankfurter.FrankfurterClient()
    monkeypatch.setattr(client, "_request", lambda path, params: {
        "rates": {day: {"USD": rate} for day, rate in days.items()}})
    return client.fetch_fiat_to_usd("EUR", first, last)


def test_a_rate_is_carried_over_a_weekend(monkeypatch, caplog):
    assert _rates(monkeypatch, {"2024-01-05": 1.5, "2024-01-08": 1.25},
                  date(2024, 1, 6), date(2024, 1, 9)) == [
        (date(2024, 1, 6), 1.5), (date(2024, 1, 7), 1.5),
        (date(2024, 1, 8), 1.25), (date(2024, 1, 9), 1.25)]
    assert "last published" not in caplog.text


def test_a_currency_no_longer_published_is_not_carried_on(monkeypatch, caplog):
    rows = _rates(monkeypatch, {"2024-01-01": 2.0, "2024-01-02": 1.5},
                  date(2024, 1, 1), date(2024, 6, 1))
    assert rows[0] == (date(2024, 1, 1), 2.0)
    assert rows[-1] == (date(2024, 1, 12), 1.5)
    assert "last published rate is of 2024-01-02" in caplog.text


def test_a_fiat_without_an_ecb_rate_is_no_coin():
    assert "TWD" not in frankfurter.SUPPORTED_FIATS
    # No client is needed: a fiat is not looked up at Binance.
    assert binance.build_mapping(None, ["TWD", "EUR", "USD"]) == {}
