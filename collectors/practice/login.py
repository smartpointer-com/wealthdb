#!/usr/bin/env python3
"""
practice sign-in: the practice bank's session, with no network.

The practice bank is a stand-in for a real one. Its sign-in has the steps
a real bank's has, and nothing leaves this computer:

1. The username and the password come from PRACTICE_USERNAME and
   PRACTICE_PASSWORD, which the wrapper reads from practice.env. Any
   username and any password are accepted but one: the password
   `wrong-password` is refused, the way a bank refuses a wrong one.
2. The bank asks for a one-time code. A real bank sends it to a phone;
   the practice bank prints it in the terminal, then asks for it. A wrong
   code is refused and asked again, three times in all.
3. The session is saved in the state file, mode 0600. It holds when it
   ends, 30 days later, and no credential.

`--check` reads the state file and tells whether its session is still
alive: exit 0 and ALIVE, or exit 1 and DEAD. With no session at all it
exits 1 and names the sign-in. It asks for nothing.

Usage:
    login.py --state-path PATH [--check]
"""

from __future__ import annotations

import argparse
import logging
import os
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from collectorkit import cli, session

import bank

log = logging.getLogger("practice.login")

USERNAME_ENV = "PRACTICE_USERNAME"
PASSWORD_ENV = "PRACTICE_PASSWORD"

# The one password the bank refuses, so the refusal can be seen and tested.
REFUSED_PASSWORD = "wrong-password"

SESSION_DAYS = 30
CODE_DIGITS = 6
CODE_ATTEMPTS = 3


def collect_command() -> str:
    """The words a command to run starts with, for this setup."""
    return os.environ.get("WEALTHDB_COLLECT", "wealthdb collect")


def _at_terminal() -> bool:
    """Whether the code is read from a terminal."""
    return bool(sys.stdin and sys.stdin.isatty())


def _now() -> datetime:
    return datetime.now(timezone.utc)


def new_code() -> str:
    """A one-time code: CODE_DIGITS random digits."""
    return f"{secrets.randbelow(10 ** CODE_DIGITS):0{CODE_DIGITS}d}"


def session_ends(state_path: Path) -> datetime | None:
    """When the session in the state file ends, or None when there is no
    usable state file."""
    state = session.load_state(state_path)
    if not isinstance(state, dict):
        return None
    try:
        return datetime.fromisoformat(state["expires_at"])
    except (KeyError, TypeError, ValueError):
        return None


def session_alive(state_path: Path, now: datetime | None = None) -> bool:
    """Whether the state file holds a session that has not ended."""
    ends = session_ends(state_path)
    return ends is not None and (now or _now()) < ends


def check_session(state_path: Path, now: datetime | None = None) -> int:
    """Tell whether the stored session is alive: exit 0 and ALIVE, or exit
    1 and DEAD. With no state file, exit 1."""
    if session_ends(state_path) is None:
        log.error("no session at %s; sign in with: %s practice login",
                  state_path, collect_command())
        return cli.EXIT_FAILED
    if session_alive(state_path, now):
        print("ALIVE")
        return cli.EXIT_OK
    log.warning("the session ended; sign in again with: %s practice login",
                collect_command())
    print("DEAD")
    return cli.EXIT_FAILED


def mint_session(state_path: Path, password: str, *,
                 now: datetime | None = None, code: str | None = None,
                 input_fn=input, output_fn=print) -> int:
    """Sign in with `password` and save the session. `code` is the
    one-time code the bank shows and then asks for; a new one by default.
    Every username signs in to the same invented accounts, so the
    username decides nothing."""
    if password == REFUSED_PASSWORD:
        output_fn(f"{bank.BANK}: the username or the password is not right.")
        log.error(
            "sign-in refused. The practice bank accepts every password but "
            "`%s`. Change %s in %s, then run: %s practice login",
            REFUSED_PASSWORD, PASSWORD_ENV,
            state_path.with_name("practice.env"), collect_command())
        return cli.EXIT_FAILED

    code = code or new_code()
    output_fn(f"\n{bank.BANK} asks for a one-time code.")
    output_fn("A real bank sends the code to your phone. The practice bank "
              f"shows it here: {code}")
    for attempt in range(1, CODE_ATTEMPTS + 1):
        try:
            typed = cli.read_code(prompt="Code: ", digits=CODE_DIGITS,
                                  exact=True, input_fn=input_fn,
                                  output_fn=output_fn)
        except cli.ChallengeError as e:
            where = ("For a new code, run" if _at_terminal()
                     else "Run this at a terminal")
            log.error("no code read (%s). %s: %s practice login",
                      e, where, collect_command())
            return cli.EXIT_FAILED
        if typed == code:
            break
        if attempt < CODE_ATTEMPTS:
            output_fn(f"{bank.BANK}: that code is not right. Try again.")
    else:
        output_fn(f"{bank.BANK}: that code is not right.")
        log.error("sign-in refused after %d wrong codes. For a new code, "
                  "run: %s practice login", CODE_ATTEMPTS, collect_command())
        return cli.EXIT_FAILED

    now = now or _now()
    ends = now + timedelta(days=SESSION_DAYS)
    session.save_state(state_path, {
        "saved_at": now.isoformat(timespec="seconds"),
        "expires_at": ends.isoformat(timespec="seconds"),
        "session": secrets.token_hex(16),
    })
    log.info("signed in; the session is saved in %s and lasts %d days",
             state_path, SESSION_DAYS)
    return cli.EXIT_OK


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--state-path", required=True, type=Path,
        help="Where the session is kept. Written with mode 0600.",
    )
    p.add_argument(
        "--check", action="store_true",
        help=("Tell whether the stored session is alive. Asks for nothing "
              "and writes nothing. Exits 0 when it is alive, 1 when there "
              "is none or it has ended."),
    )
    cli.add_standard_args(p, verb="login")
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose)

    if args.check:
        return check_session(args.state_path)

    password = os.environ.get(PASSWORD_ENV)
    if not os.environ.get(USERNAME_ENV) or not password:
        log.error("%s and %s are not set. Run: %s practice login",
                  USERNAME_ENV, PASSWORD_ENV, collect_command())
        return cli.EXIT_USAGE
    return mint_session(args.state_path, password)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
