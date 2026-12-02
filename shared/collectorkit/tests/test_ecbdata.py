"""Tests for `collectorkit.ecbdata`, the ECB Data Portal client the ecb
and curves collectors share: its URLs, its reading of a 404, and the
quirks of its CSV answer. The answers are invented, in the portal's real
layout."""
from __future__ import annotations

import io
import logging
import urllib.error
import urllib.parse
import urllib.request

import pytest

from collectorkit import debugcap, ecbdata, series

log = logging.getLogger("demo.load")

HEADER = "KEY,FREQ,TIME_PERIOD,OBS_VALUE"
KEY_A = "FLOW.D.A.X"
KEY_B = "FLOW.D.B.X"
NO_TRACE = debugcap.HttpTrace(None, log=log, enabled=False)


def _csv(rows) -> str:
    """The portal's CSV answer for [(key, date, value), ...], with the
    CRLF line ends the portal writes."""
    lines = [HEADER, *(f"{k},D,{day},{value}" for k, day, value in rows)]
    return "\r\n".join(lines) + "\r\n"


class _Response:
    def __init__(self, body: bytes):
        self.body = body
        self.status = 200
        self.headers = {"Content-Type": "text/csv"}

    def read(self) -> bytes:
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _portal(monkeypatch, *, code=None, body=b""):
    """Stub urlopen: every request answers HTTP `code`, or `body`."""
    asked = []

    def urlopen(req, timeout=None):
        asked.append((req.full_url, req.get_header("User-agent"), timeout))
        if code:
            raise urllib.error.HTTPError(req.full_url, code, "synthetic",
                                         None, io.BytesIO(b"synthetic"))
        return _Response(body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return asked


def test_a_url_names_the_flow_and_key_and_asks_for_the_data_as_csv():
    url = urllib.parse.urlsplit(ecbdata.data_url(
        "EXR", "D.A+B.EUR.SP00.A", startPeriod="2026-01-01"))
    assert f"{url.scheme}://{url.netloc}" == "https://data-api.ecb.europa.eu"
    assert url.path == "/service/data/EXR/D.A+B.EUR.SP00.A"
    assert urllib.parse.parse_qs(url.query) == {
        "startPeriod": ["2026-01-01"], "format": ["csvdata"],
        "detail": ["dataonly"]}


def test_get_returns_the_answer(monkeypatch):
    asked = _portal(monkeypatch, body=b"body")
    assert ecbdata.get("https://x.invalid/a", user_agent="demo/1",
                       timeout=7, trace=NO_TRACE) == b"body"
    assert asked == [("https://x.invalid/a", "demo/1", 7)]


def test_get_reads_a_404_as_an_empty_answer(monkeypatch):
    # SDMX answers a window with no observation with 404.
    _portal(monkeypatch, code=404)
    assert ecbdata.get("https://x.invalid/a", user_agent="demo/1",
                       timeout=7, trace=NO_TRACE) == b""


def test_get_raises_any_other_http_error(monkeypatch):
    _portal(monkeypatch, code=500)
    with pytest.raises(urllib.error.HTTPError):
        ecbdata.get("https://x.invalid/a", user_agent="demo/1", timeout=7,
                    trace=NO_TRACE)


def test_parse_keys_rows_by_the_whole_key():
    text = _csv([(KEY_A, "2026-01-05", "2.5"), (KEY_B, "2026-01-05", ""),
                 (KEY_A, "2026-01-06", "2.6")])
    assert ecbdata.parse_csv(text, series.decimal, log=log, noun="number") == {
        KEY_A: [("2026-01-05", "2.5"), ("2026-01-06", "2.6")]}


def test_an_empty_answer_holds_nothing():
    # No business day in the window: no header, no rows.
    assert ecbdata.parse_csv("", series.decimal, log=log, noun="number") == {}


def test_a_refused_value_is_skipped_with_one_warning(caplog):
    text = _csv([(KEY_A, "2026-01-05", "NaN"), (KEY_A, "2026-01-06", "-"),
                 (KEY_A, "2026-01-07", "1_000.5"), (KEY_A, "2026-01-08", ""),
                 (KEY_A, "2026-01-09", "2.6")])
    with caplog.at_level(logging.WARNING, logger="demo.load"):
        out = ecbdata.parse_csv(text, series.decimal, log=log, noun="figure")
    assert out == {KEY_A: [("2026-01-09", "2.6")]}
    assert caplog.messages == ["ecb: skipped 3 value(s) that are no figure"]


def test_the_caller_gate_decides_what_a_value_is():
    text = _csv([(KEY_A, "2026-01-05", "-0.5"), (KEY_A, "2026-01-06", "0.5")])

    def positive(value):
        value = series.decimal(value)
        return value if value is not None and float(value) > 0 else None

    assert ecbdata.parse_csv(text, positive, log=log, noun="rate") == {
        KEY_A: [("2026-01-06", "0.5")]}
    assert ecbdata.parse_csv(text, series.decimal, log=log, noun="number") == {
        KEY_A: [("2026-01-05", "-0.5"), ("2026-01-06", "0.5")]}


@pytest.mark.parametrize("header, row", [
    ("FREQ,TIME_PERIOD,OBS_VALUE", "D,2026-01-05,2.5"),
    ("KEY,FREQ,OBS_VALUE", f"{KEY_A},D,2.5"),
    ("KEY,FREQ,TIME_PERIOD", f"{KEY_A},D,2026-01-05"),
])
def test_an_answer_without_a_column_it_reads_raises(header, row):
    text = f"{header}\r\n{row}\r\n"
    with pytest.raises(KeyError):
        ecbdata.parse_csv(text, series.decimal, log=log, noun="number")
