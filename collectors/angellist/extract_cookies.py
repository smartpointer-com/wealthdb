#!/usr/bin/env python3
"""Lift the AngelList session from a real Firefox cookies.sqlite.

Part of the BYO-session path: AngelList's venture login is gated by an
invisible Turnstile / reCAPTCHA challenge that flags the Camoufox /
Playwright automation stack (see DESIGN.md). The workaround is to log in
once in a genuine, un-instrumented Firefox driven by a human over VNC
(`wealthdb collect angellist login`), then read that Firefox profile's *plaintext*
`cookies.sqlite` and hand the cookies to the collector — no manual export
or copying.

This reads the `angellist`-host cookies out of a Firefox cookie DB and
writes them as a Playwright `add_cookies()`-shaped JSON list (the format
download.py / explore.py inject with `context.add_cookies`). Cookie
VALUES are never printed/logged — only names, hosts, and flags — and the
output file is written atomically at 0600 (it is a credential).

Firefox keeps cookies.sqlite open (WAL), so the DB + -wal + -shm are
copied to a temp dir and the copy is read, which replays any pending WAL
writes; that way a freshly-set login cookie is visible even while Firefox
runs.
Run it AFTER closing Firefox for the most reliable capture of any
session-scoped cookies (Firefox flushes those on a clean shutdown when
session-restore is enabled — login seeds that pref).
"""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

from collectorkit import cli, session

log = logging.getLogger("angellist.extract_cookies")

DEFAULT_DB = Path("/secrets/angellist-fxprofile/cookies.sqlite")
DEFAULT_OUT = Path("/secrets/angellist-cookies.json")

# AngelList's session cookie (domain-wide `.angellist.com`, ~27-day expiry).
# A non-expired one in the saved profile means the session is still valid,
# so `login` can lift it without a fresh VNC sign-in.
SESSION_COOKIE = "_angellist_v2"

# Firefox moz_cookies.sameSite -> Playwright sameSite. Firefox: 0=None,
# 1=Lax, 2=Strict. Anything unexpected falls back to "Lax".
SAMESITE = {0: "None", 1: "Lax", 2: "Strict"}


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def extract(db: Path, host_filter: str) -> list[dict]:
    """Return Playwright-shaped cookie dicts for hosts matching
    `host_filter`. Copies the DB (+ wal/shm) so a live Firefox doesn't
    block the read and pending WAL writes are seen."""
    db = Path(db)
    if not db.exists():
        raise SystemExit(
            f"Firefox cookie DB not found: {db}\n"
            f"Log in via `{os.environ.get('WEALTHDB_COLLECT', 'wealthdb collect')} "
            f"angellist login` first (it writes the profile here)."
        )
    tmp = Path(tempfile.mkdtemp(prefix="alck_"))
    try:
        for ext in ("", "-wal", "-shm"):
            src = Path(str(db) + ext)
            if src.exists():
                shutil.copy2(src, tmp / ("cookies.sqlite" + ext))
        con = sqlite3.connect(f"file:{tmp/'cookies.sqlite'}?mode=ro", uri=True)
        try:
            cols = _columns(con, "moz_cookies")
            has_ss = "sameSite" in cols
            sel = ["host", "name", "value", "path", "expiry",
                   "isSecure", "isHttpOnly"]
            if has_ss:
                sel.append("sameSite")
            rows = con.execute(
                f"SELECT {', '.join(sel)} FROM moz_cookies "
                f"WHERE host LIKE ? ORDER BY host, name",
                (f"%{host_filter}%",),
            ).fetchall()
        finally:
            con.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    cookies = []
    for r in rows:
        host, name, value, path, expiry, secure, httponly = r[:7]
        ss = SAMESITE.get(r[7], "Lax") if has_ss else "Lax"
        cookie = {
            "name": name,
            "value": value,
            "domain": host,                  # Firefox host incl. leading dot
            "path": path or "/",
            "httpOnly": bool(httponly),
            "secure": bool(secure),
            "sameSite": ss,
        }
        # Playwright wants expires as epoch SECONDS, or -1 for a session
        # cookie. Firefox's moz_cookies.expiry is epoch time but this
        # build stores it in milliseconds (13-digit) — interpreted as
        # seconds that's year ~59000, which Playwright rejects. Normalize:
        # non-positive => session; millisecond-magnitude => //1000.
        exp = int(expiry) if expiry else 0
        if exp <= 0:
            cookie["expires"] = -1
        elif exp > 100_000_000_000:   # > ~year 5138 in seconds => ms
            cookie["expires"] = exp // 1000
        else:
            cookie["expires"] = exp
        # sameSite=None must be secure or Playwright rejects it.
        if cookie["sameSite"] == "None" and not cookie["secure"]:
            cookie["sameSite"] = "Lax"
        cookies.append(cookie)
    return cookies


def has_valid_session(cookies: list[dict]) -> bool:
    """True if the jar carries a non-expired AngelList session cookie. This is
    a CLIENT-SIDE check only — a cheap pre-filter: the cookie can be unexpired
    yet rejected by the server, so `login` follows this with a headless server
    probe (`download.py --check`). A session-scoped (`expires == -1`)
    cookie counts as present; otherwise the expiry must be in the future."""
    now = time.time()
    for c in cookies:
        if c["name"] == SESSION_COOKIE:
            exp = c["expires"]
            return exp == -1 or exp > now + 60
    return False


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--db", type=Path, default=DEFAULT_DB,
                   help="Firefox cookies.sqlite. Default: %(default)s.")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT,
                   help="Output cookie JSON (0600). Default: %(default)s.")
    p.add_argument("--host-filter", default="angellist",
                   help="Substring match on cookie host. Default: %(default)s.")
    p.add_argument("--require-valid", action="store_true",
                   help=f"Only lift cookies if a non-expired session cookie "
                        f"({SESSION_COOKIE}) is present; exit "
                        f"{cli.EXIT_NEEDS_PERSON} without writing otherwise, and "
                        f"{cli.EXIT_NO_VERDICT} when the cookie DB cannot be read. "
                        f"Lets `login` reuse a still-valid session.")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose)
    # --require-valid: the `login` fast path — succeed only if the saved
    # profile is still logged in, otherwise signal "a person has to sign
    # in" (cli.EXIT_NEEDS_PERSON) without touching the output file. A DB
    # that cannot be read says nothing about the session: no verdict.
    if args.require_valid and not args.db.exists():
        log.info("no saved Firefox profile yet (%s) — a fresh login is needed.",
                 args.db)
        return cli.EXIT_NEEDS_PERSON

    try:
        cookies = extract(args.db, args.host_filter)
    except (OSError, sqlite3.Error) as e:
        log.error("could not read the Firefox cookie DB %s: %s", args.db, e)
        return cli.EXIT_NO_VERDICT if args.require_valid else cli.EXIT_FAILED

    if args.require_valid and not has_valid_session(cookies):
        log.info("saved %s session cookie missing or expired — a fresh login "
                 "is needed.", SESSION_COOKIE)
        return cli.EXIT_NEEDS_PERSON

    if not cookies:
        log.error("No cookies matching host ~ %r found in %s. Did the "
                  "login complete? (If the auth cookie is session-scoped, "
                  "close Firefox cleanly so it flushes to disk, then "
                  "re-run.)", args.host_filter, args.db)
        return 1

    # A Firefox closed before the sign-in finished holds the site's
    # anonymous cookies only. They would replace a jar that may still work.
    if not has_valid_session(cookies):
        log.error("the sign-in did not finish: %s holds no unexpired %s "
                  "cookie, so %s stays as it was. Sign in again, and close "
                  "Firefox cleanly once the portfolio shows.", args.db,
                  SESSION_COOKIE, args.out)
        return cli.EXIT_FAILED

    # A tmp file at 0600, renamed into place: a crash mid-write leaves the
    # previous jar whole, and the jar is never readable wider than 0600.
    session.save_state(args.out, cookies)

    # Summary — names/hosts/flags only, never values.
    hosts = sorted({c["domain"] for c in cookies})
    sess = sum(1 for c in cookies if c["expires"] == -1)
    log.info("wrote %d cookie(s) across %d host(s) -> %s (0600)",
             len(cookies), len(hosts), args.out)
    log.info("  hosts: %s", ", ".join(hosts))
    log.info("  names: %s", ", ".join(sorted(c["name"] for c in cookies)))
    log.info("  (%d session-scoped, %d persistent)", sess, len(cookies) - sess)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
