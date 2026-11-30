#!/usr/bin/env python3
"""
ecb silver loader: the ECB's euro foreign exchange reference rates.

Parses bronze ecb runs into the silver `fx_rates` table: one row per
(observation date, currency), the fred collector's table with one more
column, so the engine reads both alike. The ECB states each currency per
euro, so a row is (base = the currency, quote = EUR, mid = the rate as
the ECB states it): "1 EUR = mid base". loaded_at is the run that wrote
the row, so the engine reloads only the days of new runs.

A run holds one answer, the ECB's CSV. Each series' currencies are read
from the run's run.json manifest, so the silver is reproducible from
bronze alone. The parser lives here; download.py counts with it, so the
manifest and silver's rows cannot drift.

Rows are UPSERTED (INSERT OR REPLACE), so a fresh fetch overwrites a
revised day and appends new ones. The bronze run itself is recorded in
dump_runs, so an already-loaded run is skipped (override with --force).

Usage:
    load.py --silver-db <db> --bronze-dir <dir> [--force]
"""

from __future__ import annotations

import csv
import logging
import math
import sys
from pathlib import Path

from collectorkit import loader, series

log = logging.getLogger("ecb.load")

HERE = Path(__file__).resolve().parent
MIGRATIONS = HERE / "migrations"

FX_COLUMNS = ("snapshot_at", "base_currency_iso", "quote_currency_iso",
              "mid", "payload", "loaded_at")

# The manifest fields that say what a series is: its currency (base) and
# the euro it is stated against (quote).
FX_MEANING = ("base", "quote")

# The one answer a run keeps, beside its run.json.
ANSWER_FILE = "ecb.csv"


def meaning(key: str) -> dict[str, str] | None:
    """What an EXR series key says: {"base": currency, "quote":
    denomination}. The key is the dataflow and five dimensions, as the
    KEY column states it: EXR.D.CHF.EUR.SP00.A is the daily (D) spot
    reference rate (SP00, average A) of the franc against the euro. None
    for a key of another shape."""
    parts = key.split(".")
    if len(parts) != 6 or parts[0] != "EXR":
        return None
    base, quote = parts[2], parts[3]
    if len(base) != 3 or len(quote) != 3:
        return None
    return {"base": base, "quote": quote}


def _number(value: str | None) -> str | None:
    """A cell's value as silver keeps it: the decimal string as the
    portal writes it. None for an empty cell, for a placeholder that is
    no finite number (NaN, -, n/a), and for zero or a negative number,
    which is no exchange rate."""
    value = (value or "").strip()
    try:
        number = float(value)
    except ValueError:
        return None
    return value if math.isfinite(number) and number > 0 else None


def parse(text: str) -> dict[str, list[tuple[str, str]]]:
    """The ECB's CSV answer (format=csvdata) as {series key: [(date,
    value), ...]}. A series is named by the KEY column, the whole SDMX key
    with its dataflow. An empty answer (no business day in the window) has
    no header and holds nothing. A row whose value is empty or no rate is
    skipped, the latter with a warning. An answer without the KEY,
    TIME_PERIOD or OBS_VALUE column raises KeyError."""
    out: dict[str, list[tuple[str, str]]] = {}
    skipped = 0
    for row in csv.DictReader(text.splitlines()):
        raw = row["OBS_VALUE"]
        value = _number(raw)
        if value is None:
            skipped += bool((raw or "").strip())
            continue
        out.setdefault(row["KEY"], []).append((row["TIME_PERIOD"], value))
    if skipped:
        log.warning("ecb: skipped %d value(s) that are no rate", skipped)
    return out


def _families(loaded_at: int) -> dict[str, series.Family]:
    """The one family, every series an exchange rate, whose rows the run
    loaded_at writes."""
    def rows(sid: str, means: dict,
             dated: list[tuple[int, str]]) -> list[tuple]:
        base, quote = means["base"], means["quote"]
        return [(day, base, quote, val,
                 series.payload({"series_id": sid, "value": val}), loaded_at)
                for day, val in dated]
    return {"fx": series.Family("fx_rates", FX_COLUMNS, FX_MEANING, rows)}


def _answer(run_dir: Path, manifest: dict) -> dict[str, list[tuple[str, str]]]:
    """The run's parsed answer. Empty, with a warning, when the run names
    a file it does not hold; empty when it names none (the ECB failed)."""
    name = (manifest.get("portal") or {}).get("file")
    if not name:
        return {}
    path = run_dir / name
    if not path.is_file():
        log.warning("answer file %s missing; skipping", name)
        return {}
    return parse(path.read_text(encoding="utf-8"))


def load_run(conn, run: loader.Run) -> int:
    """Upsert every dated observation in one bronze run into `fx_rates`.
    Returns the row count written."""
    answer = _answer(run.dir, run.manifest)
    (rows,) = series.load_series(
        conn, run.manifest, _families(run.snapshot_at), family_of=lambda meta: "fx",
        observations=lambda sid, meta: answer.get(sid, []), log=log)
    return rows


SPEC = series.loader_spec("ecb", MIGRATIONS, load_run, ("fx rows",),
                          __doc__.strip())


def main(argv: list[str] | None = None) -> int:
    return loader.main(SPEC, argv)


if __name__ == "__main__":
    sys.exit(main())
