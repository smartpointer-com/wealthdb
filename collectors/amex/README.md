# amex

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
americanexpress.com with your credentials and your multi-factor
confirmations. Its browser is a real one, set up so that the site cannot
tell the difference. The session it holds has **full rights**. It is the
same login a person uses to pay a bill, redeem rewards, or open a plan.
American Express offers no login that can only read. Nothing but the way
this code is written keeps the session to reading. If malicious code were
ever introduced into this repository, its dependency chain, or the
container images it runs, it could act on your accounts with your full
authority and cause **irreversible financial damage, up to the total loss
of the assets reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach American Express'
terms of service; verifying that your use is permitted is likewise your
responsibility.

**No warranty; no liability.** This software is provided “AS IS”, without
warranty of any kind, express or implied, including but not limited to the
implied warranties of merchantability, fitness for a particular purpose,
title, and non-infringement. To the maximum extent permitted by applicable
law, **SmartPointer AG and the contributors accept no responsibility for,
and shall not be liable for, any claim, damages, or other liability** —
whether in an action of contract, tort, or otherwise — arising from, out
of, or in connection with this software or its use, including without
limitation unauthorized or erroneous transactions, loss of funds or other
assets, credential or data compromise, account suspension or termination,
and any direct, indirect, incidental, special, consequential, or punitive
damages. Your use is entirely at your own risk. See
[LICENSE](../../LICENSE) for the governing terms. This software is not
affiliated with, endorsed by, or sponsored by American Express Company or
any other financial institution; nothing in this repository is financial,
legal, or tax advice.

amex reads your cards at
[americanexpress.com](https://www.americanexpress.com), the American
Express website for card members. It only reads. It covers **credit and
charge card accounts**:

- the list of cards and their balances;
- the transaction history and its exports;
- the statement PDFs.

Everything else the same login can reach is out of scope. That
includes moving money, redeeming Membership Rewards, offers, Plan It,
travel, changes to the account, settings and the message center.
[AGENTS.md](AGENTS.md) lists exactly what is allowed and what is
forbidden.

This collector is part of **wealthdb**.
[collectors/README.md](../README.md) covers what every collector
shares. [The architecture overview](../../DESIGN.md) shows how data
travels from a bank into wealthdb.

You need:

- the user ID and password you sign in to americanexpress.com with;
- on a new computer, the phone where Amex sends its one-time code, and
  a terminal to type it in. After that, the computer is remembered and
  needs no code.

## How it works

The Amex website blocks simple programs, so the collector signs in
through a real browser. After the sign-in, it asks the website's own
data service for the data, with the browser's cookies. It reads no web
pages. The second step is a **one-time passcode** (there is no push),
typed into six boxes. [DESIGN.md](DESIGN.md) maps the website and the
bot protection, and its [overview](DESIGN.md#overview) describes how
the collector fetches and stores the data.

**`download` is the one verb that signs in.** Amex allows few sign-ins.
A handful within a short time bring up a captcha, a test meant to tell
a person from a program. A separate `login` would cost two sign-ins per
run. So the sign-in is part of `download`, as at [`chase`](../chase/)
and [`schwab-web`](../schwab-web/) ([DESIGN.md](DESIGN.md) §L).

- **The trust in the computer lasts.** The `device-id` cookie lives
  about 396 days. On a registered computer, `download` signs in with no
  passcode.
- **The session does not.** The session cookies end with the browser,
  so every run signs in again.
- **`vnc-login`** runs the same download, with the sign-in done by hand
  over a remote screen (VNC). It is the only way past a captcha.
- **`login`** does nothing; it runs outside the container. When a
  credential is missing, it says what to set up first. `login --check`
  reports whether this computer is registered. It reads the cookie in
  the browser profile and signs in to nothing.
- **`download --dry-run` still signs in.** It skips the exports and the
  documents, not the sign-in.
- **A sign-in form that did not fill in is never submitted.** `download`
  stops there, and `vnc-login` leaves the sign-in to the person.

`load` reads each download into the collector's own database. Amex
shows spending as positive amounts, and `load` turns them negative, the
way wealthdb records card spending everywhere. The statement PDFs reach
past the 24 months that the activity covers, back through the about 7
years of statements Amex keeps. A statement is added only when its
figures add up. wealthdb counts each card as a debt. It counts toward
net worth and spending, never toward returns
([how wealthdb reads Amex data](../../wealthdb/docs/adapters/amex.md)).

## Setup

```
make build-amex
```

That build is for a checkout. Put your credentials in
`~/.secrets/amex.env`, quoted as
[collectors/README.md](../README.md#conventions-shared-across-collectors)
describes:

```
AMEX_USERNAME='...'
AMEX_PASSWORD='...'
```

Then run `wealthdb collect amex download` once at a terminal, to answer
the first code. After that, `wealthdb refresh` runs the download and
the load with every other collector.

## Usage

```
wealthdb collect amex download                    # the whole run: sign in, then fetch the last ~90 days
wealthdb collect amex download --lookback all     # everything the source offers (the first full download)
wealthdb collect amex download --dry-run          # card list + activity counts; STILL SIGNS IN, exports nothing
wealthdb collect amex download --no-documents     # skip the statement PDFs
wealthdb collect amex download --fresh            # move device trust aside, forcing the untrusted flow
wealthdb collect amex download --format xls       # csv, xls, qfx, qbo (repeatable; default csv+qfx)

wealthdb collect amex vnc-login              # the same download, sign-in by hand over VNC (answers a captcha)
wealthdb collect amex login --check          # is this device registered? (profile cookie, no sign-in)

wealthdb collect amex load                   # read the downloads into the database
wealthdb collect amex load --force           # rebuild the database from every download; the old one stays until the new one is complete

wealthdb collect amex prune --dry-run        # preview what prune would delete
wealthdb collect amex explore                # record a session by hand over VNC, for work on the collector
```

When a passcode does come, `download` asks for it **at the terminal**.
It registers the computer at the same time, so later runs skip the
code. The wrapper passes the keyboard input through only when both input
and output are a terminal. With no terminal, a challenge fails with a clear
error instead of waiting, so a run that nobody watches fails cleanly.
`--cli-mfa` and `--no-cli-mfa` force either behavior.

A **captcha** cannot be answered from a terminal. `download` recognizes
one, stops at once, and names `vnc-login`. Amex's suspicion of an
account builds with each sign-in and fades with idle time. The remedy
is to wait, not to retry. So real runs should never follow each other
quickly.

`--lookback` limits what Amex sends, in two ways:

- The activity and the exports stop at 24 months, Amex's own limit. A
  longer window is cut to 24 months, with a warning.
- The statement PDFs use the window **as asked**, uncut. So a wide
  `--lookback` reaches every statement Amex keeps, and those fill in
  the older history.

## Output

Each `download` makes a new folder, named for its time in UTC, under
`$XDG_DATA_HOME/wealthdb/amex/`:

```
<run>/
  run.json                        status manifest, windows and per-account coverage
  accounts.json                   the card roster
  activity/<key>.json             the activity ledger, category map and cycle balances
  transactions/<key>.<ext>        the exports, one per --format
  statements/<key>/<date>.pdf     statement PDFs (skipped by --no-documents)
  statements/<key>/yes-<year>.pdf year-end summary PDFs
  raw/*.json                      raw roster and statement-archive bodies
```

`<key>` is the code Amex uses for the account inside its website. It is
never a card number. A dry run saves only `run.json`, `accounts.json`
and the raw card list.

`download` exits 0 when the run is whole, and 4 when it came back
short. A run is short when the activity of a card is missing or cut
off, or when a statement Amex offers was not fetched. `run.json` says
which, for each card ([DESIGN.md](DESIGN.md) §4.1).

`load` writes the collector's own database,
`$XDG_DATA_HOME/wealthdb/amex/amex.db`.
[DESIGN.md](DESIGN.md#silver-tables) lists its tables.

Under `--debug`, the sign-in captures of `download` and `vnc-login`
land in `~/.cache/wealthdb/debug/amex/screenshots/`. Each `explore` run
writes to `~/.cache/wealthdb/debug/amex/<UTC-ts>/`. With
`login --check`, `--debug` only logs more. Both folders hold real
account data, so treat them as sensitive. Credentials are blanked out
of the captures, as
[collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze)
describes. An `explore --trace` bundle is never blanked out and holds
the credential, so delete it once read.

## Known limits

These paths are tested only by unit tests:

- the sign-in on a computer Amex does not know (`--fresh`);
- the failure when `--no-cli-mfa` meets a challenge;
- statement layouts the reader has not met. Layouts vary by card
  product, and a new one may need its section headings added.
