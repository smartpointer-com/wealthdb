"""Every series of the curves the engine takes by itself is one the
collector fetches, under the currency and tenor the engine gives it.

A configured source of the kind gives its curves with no `yield.curves`
entry (silver.Source.Curves), by the series ids in
wealthdb/internal/silver/series/series.go. An id no run fetches would
leave its tenor out of the curve. The ids are read from the Go source
rather than restated, so a rename on either side fails here.
"""

from __future__ import annotations

import re
from pathlib import Path

import download

SERIES_GO = (Path(__file__).resolve().parents[3] / "wealthdb" / "internal"
             / "silver" / "series" / "series.go")


def engine_curves() -> dict[str, dict[str, str]]:
    """The `curves` map: currency -> tenor -> series id."""
    body = re.search(r"^var curves = map\[string\]map\[string\]string\{\n(.*?)^\}",
                     SERIES_GO.read_text(encoding="utf-8"),
                     re.MULTILINE | re.DOTALL).group(1)
    return {currency: dict(re.findall(r'"(\w+)":\s*"([^"]+)"', tenors))
            for currency, tenors in re.findall(r'"([A-Z]{3})":\s*\{(.*?)\}',
                                               body, re.DOTALL)}


def test_the_engine_has_a_curve_for_every_currency_fetched():
    fetched = {currency for _, currency, *_ in download.RATE_SERIES.values()}
    assert set(engine_curves()) == fetched


def test_every_series_the_engine_takes_is_fetched():
    for currency, tenors in engine_curves().items():
        assert tenors, currency
        for tenor, sid in tenors.items():
            assert sid in download.RATE_SERIES, sid
            assert download.RATE_SERIES[sid][1:3] == (currency, tenor), sid
