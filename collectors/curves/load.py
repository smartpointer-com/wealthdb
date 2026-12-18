#!/usr/bin/env python3
"""
curves silver loader: the euro and franc government yield curves.

Parses bronze curves runs into the silver `rates` table: one row per
(observation date, series), the value in percent as the portal states it.
The table has the columns of the fred collector's `rates`, so the engine
reads both the same way.

A run holds one answer per portal: the ECB's CSV for the euro series and
the SNB's CSV for the franc series. Each series' portal and meaning (its
currency, tenor, basis and compounding) are read from the run's run.json
manifest, so the silver is reproducible from bronze alone. The parsers of
both answers live here; download.py counts with them, so the manifest and
silver's rows cannot drift.

Rows are UPSERTED (INSERT OR REPLACE), so a fresh fetch overwrites a
revised day and appends new ones. The bronze run itself is recorded in
dump_runs, so an already-loaded run is skipped (override with --force).

Usage:
    load.py --silver-db <db> --bronze-dir <dir> [--force]
"""

from __future__ import annotations

import csv
import logging
import sys
from pathlib import Path

from collectorkit import ecbdata, loader, series

log = logging.getLogger("curves.load")

HERE = Path(__file__).resolve().parent
MIGRATIONS = HERE / "migrations"

# The manifest fields that say what a series is. Each row's payload holds
# them in this order.
RATE_MEANING = ("currency", "tenor", "basis", "compounding")

# The SNB warehouse cube of the Swiss Confederation's spot rates, and the
# one item of each of its other dimensions a run reads: the 11 am
# estimate, business-daily, not aggregated. A series is one item of its
# time-to-maturity dimension (LAUFZEIT). The API's paths name the cube
# with dots (it refuses an `@` there); its answer's CubeId line names it
# SNB_ANSWER_CUBE.
SNB_CUBE = "SNB1A.SNB.NSS.KZS.EID"
SNB_ANSWER_CUBE = "SNB1A@SNB.NSS.KZS.EID"
SNB_FIXED = {"ZEITPUNKT": "A1100", "frequency": "P1D_L",
             "AGGREGATIONSMETHODE": "ZZ"}

# The byte-order mark the SNB's answer opens with.
BOM = "\ufeff"


def parse_ecb(text: str) -> dict[str, list[tuple[str, str]]]:
    """The ECB's CSV answer as {series key: [(date, value), ...]}
    (ecbdata.parse_csv), each value as series.decimal keeps it. A row
    whose value is empty or no number is skipped, the latter with a
    warning."""
    return ecbdata.parse_csv(text, series.decimal, log=log, noun="number")


def parse_snb(text: str) -> dict[str, list[tuple[str, str]]]:
    """The SNB's CSV answer as {series id: [(date, value), ...]}, where a
    series id is the cube and its maturity item (SNB_CUBE + ".J10M0").

    The answer opens with a byte-order mark and two lines naming the cube
    (SNB_ANSWER_CUBE) and its publishing date, then a blank line. The
    table follows, semicolon-separated, one row per day and maturity. A
    day the SNB estimates no rate for a maturity has an empty value and is
    skipped; a value that is no number is skipped with a warning. So is a
    row of another item of a fixed dimension; an answer that leaves a
    fixed dimension's column out holds that one item. An answer that
    names no cube (an error page) or another one raises ValueError, one
    without the Date, LAUFZEIT or Value column KeyError. An answer that
    ends after its opening lines holds nothing."""
    lines = text.removeprefix(BOM).splitlines()
    if not lines or not lines[0].startswith('"CubeId";'):
        raise ValueError("the SNB's answer does not open with its cube")
    cube = lines[0].split(";", 1)[1].strip('"')
    if cube != SNB_ANSWER_CUBE:
        raise ValueError(f"the SNB answered for cube {cube!r}, "
                         f"not {SNB_ANSWER_CUBE!r}")
    start = next((i for i, line in enumerate(lines)
                  if line.startswith('"Date";')), None)
    if start is None:
        if any(line and not line.startswith('"PublishingDate";')
               for line in lines[1:]):
            raise KeyError("Date")
        return {}
    out: dict[str, list[tuple[str, str]]] = {}
    skipped = 0
    for row in csv.DictReader(lines[start:], delimiter=";"):
        if any(row.get(k, v) != v for k, v in SNB_FIXED.items()):
            continue
        raw = row["Value"]
        value = series.decimal(raw)
        if value is None:
            skipped += bool((raw or "").strip())
            continue
        out.setdefault(f"{SNB_CUBE}.{row['LAUFZEIT']}", []).append(
            (row["Date"], value))
    if skipped:
        log.warning("snb: skipped %d value(s) that are no number", skipped)
    return out


# The parser of each portal's answer.
PARSERS = {"ecb": parse_ecb, "snb": parse_snb}


def _answers(run_dir: Path, manifest: dict) -> dict[str, dict]:
    """Each portal's parsed answer in a run, by portal. A portal the run
    did not ask (its publication was unchanged) has no file and no
    answer. A file the run names but does not hold is skipped with a
    warning, and so is one its parser refuses: no download keeps such an
    answer, so it is an older run's, and must not stop a rebuild."""
    out = {}
    for portal, meta in manifest.get("portals", {}).items():
        name = meta.get("file")
        if not name:
            continue
        parse = PARSERS.get(portal)
        path = run_dir / name
        if parse is None:
            log.warning("portal %r has no parser; skipping %s", portal, name)
        elif not path.is_file():
            log.warning("answer file %s missing; skipping", name)
        else:
            try:
                out[portal] = parse(path.read_text(encoding="utf-8"))
            except (ValueError, KeyError) as e:
                log.warning("answer file %s does not parse (%s); skipping",
                            name, e)
    return out


# The one family: every series is a rate.
FAMILIES = {"rates": series.Family("rates", series.RATE_COLUMNS,
                                   RATE_MEANING)}


def load_run(conn, run: loader.Run) -> int:
    """Upsert every dated observation in one bronze run into `rates`.
    Returns the row count written."""
    answers = _answers(run.dir, run.manifest)
    (rows,) = series.load_series(
        conn, run.manifest, FAMILIES, family_of=lambda meta: "rates",
        observations=lambda sid, meta: answers.get(
            meta.get("portal"), {}).get(sid, []),
        log=log)
    return rows


SPEC = series.loader_spec("curves", MIGRATIONS, load_run, ("rates rows",),
                          __doc__.strip())


def main(argv: list[str] | None = None) -> int:
    return loader.main(SPEC, argv)


if __name__ == "__main__":
    sys.exit(main())
