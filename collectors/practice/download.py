#!/usr/bin/env python3
"""
practice download: the practice bank's statements, with no network.

Writes one bronze run dir, the way a bank's export looks:

    <bronze-dir>/<UTC-ts>/
        run.json           the manifest: the days covered, the currency,
                           the row counts, and the run's status
        accounts.csv       the two accounts
        transactions.csv   every transaction of the window
        balances.csv       each account's cash at each day's close
        positions.csv      each fund at each day's close: units, price,
                           value and cost

Every figure is invented (bank.py), and the same for a given day on every
run. The statements end the day before today, so a download on a later
day adds the days between.

The window is --lookback, 90 days by default. The bank shows one year, so
`--lookback all` reads that year.

The currency is the one the earliest download used. The first download
takes --currency, else PRACTICE_CURRENCY, else USD: the wrapper passes
the primary currency of the setup. The amounts are the same figures in
any currency.

The download needs the session `login` saved. With none, or one that has
ended, it stops with exit status 6 and names the sign-in.

`--dry-run` checks the session and names what a run would write. It
writes nothing.

Usage:
    download.py --bronze-dir DIR [--state-path PATH] [--currency CODE]
                [--lookback PRESET|YYYY-MM-DD] [--today YYYY-MM-DD]
                [--dry-run]
"""

from __future__ import annotations

import argparse
import csv
import io
import logging
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from collectorkit import bronze, cli

import bank
import login

log = logging.getLogger("practice.download")

DEFAULT_STATE_PATH = Path("/secrets/practice-state.json")

CURRENCY_ENV = "PRACTICE_CURRENCY"
DEFAULT_CURRENCY = "USD"

ACCOUNTS_FILE = "accounts.csv"
TRANSACTIONS_FILE = "transactions.csv"
BALANCES_FILE = "balances.csv"
POSITIONS_FILE = "positions.csv"

ACCOUNT_NAMES = {bank.CHECKING: ("Practice Checking Account", "Checking"),
                 bank.INVESTMENT: ("Practice Investment Account", "Investment")}


def _csv(header: tuple[str, ...], rows) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue().encode("utf-8")


def statement_files(statement: bank.Statement, currency: str) -> dict[str, bytes]:
    """The statement as the bank's four CSV files, by file name. Amounts
    are decimals with two places; an empty cell is a field the row does
    not have."""
    accounts = _csv(
        ("account_id", "name", "type", "currency"),
        ((account, name, kind, currency)
         for account, (name, kind) in ACCOUNT_NAMES.items()))
    transactions = _csv(
        ("transaction_id", "account_id", "date", "sequence", "type",
         "description", "payee", "category", "amount", "security",
         "quantity", "price"),
        ((t.id, t.account, t.day.isoformat(), t.seq, t.type, t.description,
          t.payee, t.category, bank.decimal(t.amount), t.security,
          t.quantity or "", bank.decimal(t.price) if t.price else "")
         for t in statement.transactions))
    balances = _csv(
        ("date", "account_id", "balance"),
        ((b.day.isoformat(), b.account, bank.decimal(b.amount))
         for b in statement.balances))
    positions = _csv(
        ("date", "account_id", "security", "name", "type", "quantity",
         "price", "value", "cost_basis"),
        ((p.day.isoformat(), p.account, p.security,
          bank.BY_SYMBOL[p.security].name, bank.BY_SYMBOL[p.security].kind,
          p.quantity, bank.decimal(p.price), bank.decimal(p.value),
          bank.decimal(p.cost))
         for p in statement.positions))
    return {ACCOUNTS_FILE: accounts, TRANSACTIONS_FILE: transactions,
            BALANCES_FILE: balances, POSITIONS_FILE: positions}


def earlier_currency(bronze_dir: Path) -> str | None:
    """The currency of the earliest complete run under `bronze_dir`, or
    None when there is none."""
    for run_dir in bronze.iter_run_dirs(bronze_dir):
        manifest = bronze.read_manifest(run_dir / "run.json") or {}
        if (manifest.get("status") == bronze.COMPLETE_STATUS
                and manifest.get("currency")):
            return manifest["currency"]
    return None


def currency_code(raw: str) -> str:
    """argparse type of --currency: three letters, upper-cased."""
    code = raw.strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise argparse.ArgumentTypeError(
            f"{raw!r} is not a three-letter currency code such as USD")
    return code


def first_currency(flag: str | None) -> str:
    """The currency of a first download: `flag`, else CURRENCY_ENV, else
    DEFAULT_CURRENCY. A CURRENCY_ENV that is no currency code is passed
    over with a warning."""
    if flag:
        return flag
    raw = os.environ.get(CURRENCY_ENV, "")
    if raw:
        try:
            return currency_code(raw)
        except argparse.ArgumentTypeError as e:
            log.warning("%s: %s; using %s", CURRENCY_ENV, e, DEFAULT_CURRENCY)
    return DEFAULT_CURRENCY


def iso_day(raw: str) -> date:
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{raw!r} is not a date (YYYY-MM-DD)") from None


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--bronze-dir", type=Path, required=True,
                   help="Where the run dir is written.")
    p.add_argument(
        "--state-path", default=DEFAULT_STATE_PATH, type=Path,
        help=f"The session `login` saved. Default: {DEFAULT_STATE_PATH}.",
    )
    p.add_argument(
        "--currency", type=currency_code, default=None, metavar="CODE",
        help=("The currency of the first download's amounts. Default: "
              f"{CURRENCY_ENV}, else {DEFAULT_CURRENCY}. A later download "
              "keeps the first one's currency."),
    )
    p.add_argument(
        "--today", type=iso_day, default=None, metavar="YYYY-MM-DD",
        help=("The day the bank takes as today, for a test that needs a "
              "fixed day or a later one. Default: today (UTC)."),
    )
    p.add_argument(
        "--dry-run", action="store_true",
        help="Check the session and name what a run would write. Writes "
             "nothing.",
    )
    cli.add_standard_args(p, verb="download")
    return p.parse_args(argv)


def run(args: argparse.Namespace, *, now: datetime | None = None,
        slug: str | None = None) -> int:
    """One download. `now` is the instant the session is checked at, and
    `slug` names the run dir; both default to the clock's."""
    now = now or datetime.now(timezone.utc)
    if not login.session_alive(args.state_path, now):
        log.error("no live session at %s. Sign in first: %s practice login",
                  args.state_path,
                  os.environ.get("WEALTHDB_COLLECT", "wealthdb collect"))
        return cli.EXIT_NEEDS_PERSON

    today = args.today or now.date()
    if args.lookback is None:
        since = today - timedelta(days=cli.DEFAULT_LOOKBACK_DAYS)
    else:
        since = cli.lookback_start(args.lookback, today=today)
    try:
        statement = bank.statement(today, since)
    except ValueError as e:
        log.error("%s", e)
        return cli.EXIT_USAGE

    currency = earlier_currency(args.bronze_dir) or first_currency(args.currency)
    if args.currency and args.currency != currency:
        log.warning("the earlier downloads are in %s, so this one is too, "
                    "not in %s", currency, args.currency)

    files = statement_files(statement, currency)
    counts = {"accounts": len(ACCOUNT_NAMES),
              "transactions": len(statement.transactions),
              "balances": len(statement.balances),
              "positions": len(statement.positions)}
    summary = (f"{statement.since} to {statement.as_of} in {currency}: "
               + ", ".join(f"{n} {what}" for what, n in counts.items()))
    if args.dry_run:
        log.info("dry run, nothing written. A download would write %s",
                 summary)
        return cli.EXIT_OK

    out = bronze.open_run(args.bronze_dir, slug, meta={
        "collector": "practice",
        "bank": bank.BANK,
        "since": statement.since.isoformat(),
        "as_of": statement.as_of.isoformat(),
        "currency": currency,
    })
    for name, data in files.items():
        out.write_bytes(name, data)
    out.update(counts=counts)
    out.finish()
    log.info("wrote %s: %s", out.dir, summary)
    return cli.EXIT_OK


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose)
    return run(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
