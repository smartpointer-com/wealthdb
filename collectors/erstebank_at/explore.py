#!/usr/bin/env python3
"""erstebank_at discovery harness.

Launches Camoufox in the container's Xvfb display on George (the retail
e-banking portal of Erste Bank und Sparkassen in Austria) and records the
session driven over VNC — the HAR, the network and click logs, response
bodies, downloads, and a DOM snapshot of every distinct screen (the
artefacts are described in collectorkit.explore) — so login.py and
download.py can be written from real traces.

The sign-in is typed by hand (DESIGN.md §2). The George login form asks
for a user name only, with the George app push completing the sign-in
(DESIGN.md §A-§B), and the shared pre-fill fills only a username +
password pair in one frame. So the harness fills nothing and offers no
`--no-prefill`. The user name is still read from the env file: it feeds
the redactor, so no capture carries it.

The session should walk the discovery flows DESIGN.md §3 details: the
sign-in (the push challenge and its completion), the checking
accounts (transaction history, its paging and filters, each export format
once), the statement archive (its listing, one PDF, its reach), and the
credit cards (where their data is served from).

This is read-only observation. Per AGENTS.md, never click a payment /
transfer / standing-order / confirm control (Überweisung, Auftrag,
Senden, Zeichnen, Freigeben …), stay out of card management, savings,
securities, settings, plugins and the Postfach, and keep to the checking
account and credit card surfaces only.

Recording stops when the last browser window is closed (Camoufox's
persistent context fires `close`) or after `--max-duration` (default 1h) as
a safety net. Artefacts land under `/debug/<UTC-ts>/` so the bronze + silver
tree under `/data` stays clean.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from collectorkit import explore

import george_client as george

DEFAULT_PROFILE_DIR = Path("/secrets/erstebank_at-profile")
DEFAULT_ENV_FILE = Path("/secrets/erstebank_at.env")
USER_ENV = "ERSTEBANK_AT_USERNAME"
EVENT_PREFIX = "__ERSTEBANK_AT_EVENT__ "

# The DOM snapshots and the in-page detector are restricted to sparkasse.at
# (and subdomains — george.sparkasse.at, the login host login.sparkasse.at
# and the API hosts are all under it). A frame on any other host is still
# in the HAR, but no DOM of it is written. The gate is widened only when a
# capture shows a load-bearing frame elsewhere, never pre-emptively.
HOST_RE = re.compile(r"(^|\.)sparkasse\.at$", re.I)

# Locators tried in order. Deliberately broad, so the detector reports a
# login form whose shape is not pinned: they anchor on standard HTML
# conventions plus German attribute hooks (`verfueger` / `benutzer`
# id/name substrings), with the generic conventions trailing as defence.
# Display-text selectors are avoided throughout (German UI; ids/roles
# only).
USER_SELECTOR = (
    "input[autocomplete='username'], "
    "input[name*='verfueger' i], "
    "input[id*='verfueger' i], "
    "input[name*='benutzer' i], "
    "input[id*='benutzer' i], "
    "input[name*='user' i], "
    "input[id*='user' i], "
    "input[name*='login' i], "
    "input[id*='login' i], "
    "input[type='email'], "
    "input[autocomplete='email']"
)

# A one-time-code field: the usual hooks plus a TAN field's `tan` name. The
# factor is a George app push (approve in the app, nothing to type), so
# this records any FALLBACK factor the challenge screen offers.
OTP_SELECTOR = (
    "input[autocomplete='one-time-code'], input[inputmode='numeric'], "
    "input[name*='otp' i], input[name*='code' i], input[id*='otp' i], "
    "input[id*='code' i], input[name*='tan' i], input[id*='tan' i], "
    "input[maxlength='6'], input[maxlength='8']"
)

# The in-page detector: the click recorder, a login-form signal and the
# code field's static descriptor. Init scripts run in every frame, so an
# embedded sign-in iframe is covered too. Host-gated to sparkasse.at
# frames. The default password selector stays in, so a password field, if
# the form has one after all, is reported.
CLICK_RECORDER_JS = explore.click_recorder_js(
    EVENT_PREFIX, host_re=HOST_RE, user_selector=USER_SELECTOR,
    otp_selector=OTP_SELECTOR)


# The walk an explore session asks for over VNC (DESIGN.md §3).
WALK = ("walk the discovery flows (DESIGN.md §3): 1) sign in via VNC, "
        "noting the push screen, any comparison code, and its "
        "completion; 2) open each checking account's transaction list, "
        "scroll its paging, open one transaction's detail, and run each "
        "export format once; 3) open the statement archive: its listing, "
        "one PDF, its reach; 4) open each credit card's transactions and "
        "statements.")


# A hand-typed sign-in (`prefill=False`): nothing is filled, and the user
# name is read from the env file only to mask the captures.
SITE = explore.Site(
    name="erstebank_at", url=george.START_URL,
    profile_dir=DEFAULT_PROFILE_DIR, env_file=DEFAULT_ENV_FILE,
    user_envs=(USER_ENV,), pass_envs=(), host="sparkasse.at",
    host_re=HOST_RE, user_selector=USER_SELECTOR, event_prefix=EVENT_PREFIX,
    init_js=CLICK_RECORDER_JS, walk=WALK,
    fresh_note="a live session goes with it, so the next sign-in fires a "
               "push",
    observe_re=HOST_RE, label="george", prefill=False)


def parse_args(argv: list[str]) -> argparse.Namespace:
    return explore.parser(SITE, __doc__).parse_args(argv)


def main(argv: list[str]) -> int:
    return explore.main(SITE, argv, __doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
