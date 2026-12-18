"""The ECB Data Portal's data API, as the ecb and curves collectors read it.

The portal takes no key and no sign-in. A request names a dataflow and a
series key, and asks for CSV with the data alone (format=csvdata,
detail=dataonly). The answer holds one row per observation: the whole
series key with its dataflow in the KEY column, the date in TIME_PERIOD
and the value in OBS_VALUE. A window with no observation has no header
and holds nothing.

Each collector keeps its own gate on a value (ecb refuses a rate that is
not positive) and its own word for one it skips; both build on
:func:`collectorkit.series.decimal`.

Imported as ``from collectorkit import ecbdata``; it is not imported by
the package itself.
"""
from __future__ import annotations

import csv
import logging
import urllib.error
import urllib.parse
from collections.abc import Callable

from collectorkit import debugcap

DATA_URL = "https://data-api.ecb.europa.eu/service/data"

# How long a download waits for the portal, in seconds. The portal builds
# the answer on request, and one that holds the whole history can take
# minutes before its first byte.
DOWNLOAD_TIMEOUT = 300


def data_url(flow: str, key: str, **params: str) -> str:
    """The URL of the series `key` of dataflow `flow`, answered as CSV with
    the data alone. `params` adds to the query (startPeriod, endPeriod,
    lastNObservations)."""
    query = urllib.parse.urlencode(
        {**params, "format": "csvdata", "detail": "dataonly"})
    return f"{DATA_URL}/{flow}/{key}?{query}"


def get(url: str, *, user_agent: str, timeout: float,
        trace: debugcap.HttpTrace) -> bytes:
    """The portal's answer for `url`, through debugcap.traced_get. SDMX
    answers a window with no observation with 404, which reads as an empty
    answer; the portal also answers it with an empty 200. It answers a
    key it holds no series for the same way, so a caller whose window
    must hold an observation treats an empty answer as a failure. Any
    other HTTP error raises."""
    try:
        return debugcap.traced_get(url, user_agent=user_agent,
                                   timeout=timeout, trace=trace)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        return b""


def parse_csv(text: str, number: Callable[[str | None], str | None], *,
              log: logging.Logger, noun: str) -> dict[str, list[tuple[str, str]]]:
    """The portal's CSV answer as {series key: [(date, value), ...]}, each
    value as `number` keeps it. A row whose value is empty is skipped. So
    is one `number` refuses (returns None for), and their count goes to
    `log` as values that are no `noun`. An empty answer holds nothing; one
    without the KEY, TIME_PERIOD or OBS_VALUE column raises KeyError."""
    out: dict[str, list[tuple[str, str]]] = {}
    skipped = 0
    for row in csv.DictReader(text.splitlines()):
        raw = row["OBS_VALUE"]
        value = number(raw)
        if value is None:
            skipped += bool((raw or "").strip())
            continue
        out.setdefault(row["KEY"], []).append((row["TIME_PERIOD"], value))
    if skipped:
        log.warning("ecb: skipped %d value(s) that are no %s", skipped, noun)
    return out
