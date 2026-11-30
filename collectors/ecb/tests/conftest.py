"""Shared test setup for ecb.

Puts the collector dir on `sys.path` so the tests can `import download`,
`load` and `prune`, and provides a fake of the ECB Data Portal that the
download suites hand to a stubbed urlopen. The answers are invented, in
the portal's real layout.
"""
from __future__ import annotations

import io
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

HEADER = ("KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,"
          "TIME_PERIOD,OBS_VALUE")


def key(currency: str) -> str:
    """The EXR key of a currency's daily reference rate against the euro."""
    return f"EXR.D.{currency}.EUR.SP00.A"


def exr_csv(rows) -> str:
    """The portal's CSV answer for [(currency, date, value), ...]: CRLF
    line ends, as the portal writes them."""
    lines = [HEADER]
    for currency, day, value in rows:
        lines.append(f"{key(currency)},D,{currency},EUR,SP00,A,{day},{value}")
    return "\r\n".join(lines) + "\r\n"


class FakeResponse:
    """The slice of http.client.HTTPResponse fetch touches."""

    def __init__(self, body: bytes, status: int = 200, headers=None):
        self._body = body
        self.status = status
        self.headers = headers or {"Content-Type": "text/csv"}

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakePortal:
    """A urlopen stand-in for the ECB Data Portal. It answers the EXR key
    it is asked for: each currency named, or RATES' currencies for an
    empty one, with RATES' invented rates on two days. A path other than
    an EXR key answers 404, as the portal does. `code` makes every
    request answer that HTTP status; `body` replaces the answer. Every
    request URL is recorded."""

    DAYS = ("2026-01-05", "2026-01-06")
    RATES = {"CHF": "0.9312", "JPY": "162.41", "USD": "1.0425"}
    PATH = "/service/data/EXR/D."

    def __init__(self, code=None, body=None):
        self.code = code
        self.body = body
        self.urls: list[str] = []

    def _error(self, url: str, code: int):
        return urllib.error.HTTPError(url, code, "synthetic", None,
                                      io.BytesIO(b"synthetic"))

    def __call__(self, req, timeout=None):
        self.urls.append(req.full_url)
        url = urllib.parse.urlsplit(req.full_url)
        if self.code:
            raise self._error(req.full_url, self.code)
        if not url.path.startswith(self.PATH) or not url.path.endswith(".EUR.SP00.A"):
            raise self._error(req.full_url, 404)
        if self.body is not None:
            return FakeResponse(self.body)
        named = url.path[len(self.PATH):-len(".EUR.SP00.A")]
        currencies = named.split("+") if named else list(self.RATES)
        return FakeResponse(exr_csv(
            (c, day, self.RATES.get(c, "1.5")) for c in currencies
            for day in self.DAYS).encode())


@pytest.fixture
def portal(monkeypatch) -> FakePortal:
    fake = FakePortal()
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return fake
