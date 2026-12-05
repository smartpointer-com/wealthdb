#!/usr/bin/env python3
"""trumpaccount discovery harness.

Launches Camoufox in the container's Xvfb display on trumpaccount.com, the
web app of the Trump accounts (US savings accounts for a minor under IRC
§530A; Robinhood runs the app for the Treasury), and records the session
driven over VNC — the HAR, the network and click logs, response bodies,
downloads, and a DOM snapshot of every distinct screen (the artefacts are
described in collectorkit.explore) — the real traces the calls and
selectors of login.py and download.py are pinned from.

With `TRUMPACCOUNT_USERNAME` (or its alias `TRUMPACCOUNT_EMAIL`) and
`TRUMPACCOUNT_PASSWORD` set, sourced from `/secrets/trumpaccount.env`, the
login form is pre-filled when both fields render in one trumpaccount.com
frame. Signing in and any challenge are still done by hand.

The session walks the surfaces DESIGN.md §E still lists as open: the
statement listing and its reach, the activity report (its request, format
and columns), and the tax centre.

This is read-only observation. Per AGENTS.md, never click a contribute /
deposit / transfer / withdraw / invest / fund-choice / election / confirm
control, stay out of the profile, security and linked-bank surfaces and of
gift links and invitations, answer the challenge with a push or a code
(never the selfie or ID check), and keep to the account's read surfaces
only.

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

DEFAULT_URL = "https://trumpaccount.com/"
DEFAULT_PROFILE_DIR = Path("/secrets/trumpaccount-profile")
DEFAULT_ENV_FILE = Path("/secrets/trumpaccount.env")
USER_ENVS = ("TRUMPACCOUNT_USERNAME", "TRUMPACCOUNT_EMAIL")
PASS_ENV = "TRUMPACCOUNT_PASSWORD"
EVENT_PREFIX = "__TRUMPACCOUNT_EVENT__ "

# The pre-fill, the DOM snapshots and the in-page detector are restricted
# to trumpaccount.com (and subdomains), so the credentials never reach an
# embedded third-party frame — the identity-check frames of
# withpersona.com least of all (DESIGN.md §2). The SPA's API calls go to
# Robinhood's API hosts (DESIGN.md §A); the HAR and the network log record
# every host whatever the gate. The gate is widened only when a capture
# shows the sign-in form on another host, never pre-emptively.
HOST_RE = re.compile(r"(^|\.)trumpaccount\.com$", re.I)

# Locators tried in order. The email field is pinned as
# `robinhood.SEL_EMAIL`; the harness stays broad so a moved field is still
# pre-filled. The sign-in is keyed by email, so the email conventions lead
# and the generic user/login hooks trail as defence.
USER_SELECTOR = (
    "input[type='email'], "
    "input[autocomplete='email'], "
    "input[autocomplete='username'], "
    "input[name*='email' i], "
    "input[id*='email' i], "
    "input[name*='user' i], "
    "input[id*='user' i], "
    "input[name*='login' i], "
    "input[id*='login' i]"
)

# The in-page click recorder plus the login-form and one-time-code
# detectors (collectorkit.explore.click_recorder_js). VNC mouse events
# bypass Playwright's action API, so clicks are logged from the page
# itself. Init scripts run in every frame, so a sign-in iframe is covered
# too; the detectors report only from trumpaccount.com frames.
CLICK_RECORDER_JS = explore.click_recorder_js(
    EVENT_PREFIX, host_re=HOST_RE, user_selector=USER_SELECTOR)


# The walk an explore session asks for over VNC: DESIGN.md §E's open list.
WALK = ("walk the surfaces DESIGN.md §E lists as open: 1) sign in via VNC, "
        "answering the challenge with the app push or a code (never the "
        "selfie or ID check); 2) open the statements: the listing, one "
        "PDF, how far back it reaches; 3) open the activity reports: "
        "request one and download it; 4) open the tax centre: the listing "
        "and one PDF.")


SITE = explore.Site(
    name="trumpaccount", url=DEFAULT_URL, profile_dir=DEFAULT_PROFILE_DIR,
    env_file=DEFAULT_ENV_FILE, user_envs=USER_ENVS, pass_envs=(PASS_ENV,),
    host="trumpaccount.com", host_re=HOST_RE, user_selector=USER_SELECTOR,
    event_prefix=EVENT_PREFIX, init_js=CLICK_RECORDER_JS, walk=WALK,
    fresh_note="any device trust goes with it, so the next sign-in may "
               "fire the full challenge",
    observe_re=HOST_RE, label="trumpaccount")


def parse_args(argv: list[str]) -> argparse.Namespace:
    return explore.parser(SITE, __doc__).parse_args(argv)


def main(argv: list[str]) -> int:
    return explore.main(SITE, argv, __doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
