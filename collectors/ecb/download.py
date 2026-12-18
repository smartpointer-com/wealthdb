#!/usr/bin/env python3
"""
ecb downloader: the ECB's euro foreign exchange reference rates.

Pulls the ECB's daily reference rate of every currency it states against
the euro, from the ECB Data Portal: dataflow EXR, the spot rate of each
business day. That is about thirty currencies today, and the ones it
stopped stating keep their history. No key and no sign-in.

A run asks the portal once, for every currency over the window, and
keeps the raw CSV answer in a UTC-timestamped bronze run directory,
beside a run.json manifest that records each series' currencies.
load.py projects the answer into the silver `fx_rates` table.

Backfill: the shared --lookback flag bounds the observation window, from
the starting point it names to today. The default is ~90 days and `all`
reaches back 30 years; the ECB states most rates from 1999-01-04 on. A
window is never shorter than a week (collector.py).

Usage:
    download.py --bronze-dir <dir> [--currency CCY,...]
                [--lookback PRESET|YYYY-MM-DD] [--dry-run] [--debug]
    download.py --check
"""

from __future__ import annotations

import argparse
import http.client
import logging
import re
import sys
import urllib.error
from pathlib import Path

from collectorkit import bronze, cli, debugcap, ecbdata
from collector import SPEC

# The loader owns the manifest contract and the parser. The downloader
# writes each entry from the same fields and counts with the same parser,
# so the manifest and silver's rows cannot drift.
from load import ANSWER_FILE, meaning, parse

log = logging.getLogger("ecb.download")

USER_AGENT = "wealthdb-ecb/1"

# The ECB's exchange rates: dataflow EXR. A key is five dimensions: the
# frequency (D, daily), the currency, the currency it is stated against
# (EUR), the type (SP00, the spot rate) and the suffix (A, the average).
# An empty currency asks for every one.
FLOW = "EXR"
CCY_RE = re.compile(r"^[A-Z]{3}$")


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.strip())
    p.add_argument(
        "--bronze-dir", type=Path, default=None,
        help="One run dir is created here per invocation.",
    )
    p.add_argument(
        "--check", action="store_true",
        help=("Ask the portal for the newest rate of the US dollar and "
              "exit: 0 when it answers, 3 when it does not: there is no "
              "key to refuse, so a failure gives no verdict. Writes "
              "nothing. This is what `ecb login --check` runs: the portal "
              "has no session or key."),
    )
    p.add_argument(
        "--currency", default=None,
        help="Comma-separated currencies to fetch (CHF,USD). Default: "
             "every currency the ECB states against the euro.",
    )
    cli.add_standard_args(p, verb="download")
    p.add_argument(
        "--dry-run", action="store_true",
        help="Fetch and report row counts but write no bronze.",
    )
    p.add_argument(
        "--debug", action="store_true",
        help="Capture debug artifacts into the bronze run dir (default "
             "off): an HTTP trace at <run>/screenshots/http-trace.jsonl, "
             "one line per request with its status, timing, size and "
             "cache headers. `prune` reclaims the trace; `load` never "
             "reads it.",
    )
    return p.parse_args(argv)


# Stands in for callers with no run dir to write into: the `--check`
# probe, which writes nothing. A disabled trace swallows every record().
_NO_TRACE = debugcap.HttpTrace(None, log=log, enabled=False)


def ecb_url(currencies: list[str], **params: str) -> str:
    """The portal's URL for the currencies' rates against the euro, every
    currency when none is named."""
    return ecbdata.data_url(FLOW, f"D.{'+'.join(currencies)}.EUR.SP00.A",
                            **params)


def select(spec: str | None) -> list[str]:
    """The currencies a --currency value names, in its order; none (every
    currency) when none is given."""
    if not spec:
        return []
    tokens = [s.strip().upper() for s in spec.split(",") if s.strip()]
    bad = [s for s in tokens if not CCY_RE.match(s)]
    if bad:
        raise SystemExit(f"--currency {bad}: name each currency by its three "
                         f"letters, such as CHF,USD.")
    return tokens


def check() -> int:
    """Ask the portal for the newest rate of the US dollar and report it.
    0 when it answers with one. 3 (no verdict) when it does not: no
    answer, an HTTP error, or an answer of another shape. The portal has
    no key to refuse, so a failure never means dead. Writes nothing."""
    try:
        body = debugcap.traced_get(
            ecb_url(["USD"], lastNObservations="1"), user_agent=USER_AGENT,
            timeout=30, trace=_NO_TRACE)
        answer = parse(body.decode("utf-8"))
        if not answer:
            raise ValueError("answered no observation")
        key, obs = next(iter(answer.items()))
        log.info("ecb: %s on %s is %s", key, *obs[-1])
    except urllib.error.HTTPError as e:
        log.error("ecb: probe failed: HTTP %d %s", e.code, e.reason)
        return cli.EXIT_NO_VERDICT
    except (OSError, http.client.HTTPException, ValueError, KeyError) as e:
        log.error("ecb: probe failed: %s", e)
        return cli.EXIT_NO_VERDICT
    return cli.EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    cli.configure_logging(args.verbose)
    if args.check:
        return check()
    if args.bronze_dir is None:
        raise SystemExit("--bronze-dir is required (or pass --check to ask "
                         "the portal without writing).")
    since, until = cli.resolve_lookback(args, min_days=SPEC.min_lookback_days)
    currencies = select(args.currency)
    log.info("ecb download: %s … %s, %s", since, until,
             ", ".join(currencies) or "every currency")

    slug = bronze.ts_slug()
    url = ecb_url(currencies, startPeriod=since.isoformat(),
                  endPeriod=until.isoformat())
    manifest = {
        "slug": slug,
        "since": since.isoformat(),
        "until": until.isoformat(),
        "portal": {},
        "series": {},
    }

    # The "in-progress" manifest goes down up front and makes the run dir;
    # a dry run makes none and writes nothing. A walk that crashes
    # mid-fetch thus leaves status="in-progress", and one whose fetch
    # failed ends "failed": load skips such a dump, and prune reclaims it
    # once quiescent.
    run = bronze.open_run(args.bronze_dir, slug, dry_run=args.dry_run,
                          meta=manifest)

    # A dry run creates no run dir, so HttpTrace(None) makes the capture an
    # explicit no-op.
    trace = debugcap.HttpTrace(run.dir, log=log, enabled=args.debug)

    rc = total = 0
    try:
        body = ecbdata.get(url, user_agent=USER_AGENT,
                           timeout=ecbdata.DOWNLOAD_TIMEOUT, trace=trace)
        answer = parse(body.decode("utf-8"))
    except urllib.error.HTTPError as e:
        text = (e.read() or b"")[:200].decode("utf-8", "replace")
        log.error("ecb: HTTP %s %s", e.code, text)
        rc = 5
    except Exception as e:  # noqa: BLE001 - reported, and the run says so
        log.error("ecb: fetch or parse failed: %s", e)
        rc = 5
    else:
        manifest["portal"] = {"url": url, "file": ANSWER_FILE}
        for key, obs in sorted(answer.items()):
            means = meaning(key)
            if means is None:
                log.warning("series %s is no EXR currency key; skipping", key)
                continue
            manifest["series"][key] = {**means, "rows": len(obs)}
            total += len(obs)
        # The portal answers a currency it states nothing of as it answers
        # an empty window, so a named currency it left out is told here.
        missing = [c for c in currencies
                   if f"{FLOW}.D.{c}.EUR.SP00.A" not in answer]
        if missing:
            log.warning("ecb: the portal stated no rate of %s over the "
                        "window", ", ".join(missing))
        # A download's window is a week at least (collector.py), and the
        # ECB states its rates every business day. An answer with no rate
        # over such a window is a key the portal no longer knows, and a
        # failure. A shorter window may hold no business day.
        if not manifest["series"]:
            if (until - since).days >= SPEC.min_lookback_days:
                log.error("ecb: the portal stated no rate from %s to %s",
                          since, until)
                rc = 5
            else:
                log.info("ecb: the portal stated no rate over the window")
        run.write_bytes(ANSWER_FILE, body)

    if run.dir is None:
        log.info("dry run: %d rates across %d currencies (nothing written)",
                 total, len(manifest["series"]))
        return rc

    run.finish(manifest, status=bronze.FAILED if rc else bronze.COMPLETE_STATUS)
    log.info("wrote %d currencies (%d rates) to %s", len(manifest["series"]),
             total, run.dir)
    return rc


if __name__ == "__main__":
    sys.exit(main())
