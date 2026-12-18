# firstcitizens

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
firstcitizens.com with your credentials and your multi-factor
confirmations. Its browser is a real one, set up so that the site cannot
tell the difference. The session it holds has **full rights**. It is the
same login a person uses to move money. First Citizens offers no login
that can only read. Nothing but the way this code is written keeps the
session to reading. If malicious code were ever introduced into this
repository, its dependency chain, or the container images it runs, it
could act on your accounts with your full authority and cause
**irreversible financial damage, up to the total loss of the assets
reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach First Citizens'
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
affiliated with, endorsed by, or sponsored by First Citizens BancShares
or any other financial institution; nothing in this repository is
financial, legal, or tax advice.

firstcitizens reads your accounts at
[firstcitizens.com](https://www.firstcitizens.com), the First Citizens
Bank website for personal banking. It only reads. It collects
**deposit accounts** (checking and savings): their transaction history,
the exports and the statement PDFs. Cards, loans, and any wealth
management, trust or brokerage pages the same login may show are out
of scope (see [AGENTS.md](AGENTS.md)).

This collector is part of **wealthdb**.
[collectors/README.md](../README.md) covers what every collector
shares. [The architecture overview](../../DESIGN.md) shows how data
travels from a bank into wealthdb.

You need:

- the username and password you sign in to online banking with;
- the phone where the bank sends its code, by text message or voice
  call;
- one sign-in at a terminal with `login`. After that, the bank trusts
  the computer, and downloads need no code.

## How it works

The bank blocks simple programs at its sign-in, so every run signs in
through a real browser. Once signed in, the collector asks the bank's
own data service for the data. It reads no web pages. The second step
(2FA) is a code by text message or voice call. The bank keeps trusting
the computer from run to run. The session itself does not last beyond a
run.

- **`login`** (at a terminal) signs in and registers the computer as a
  trusted device. On a trusted device it needs no 2FA. Otherwise it
  asks for the Secure Access Code **at the terminal**: pick Text or
  Call, then type the code. `vnc-login` is the fallback, by hand.
- **`download`** signs in on the trusted device, with no 2FA. It fetches
  the list of deposit accounts, the history of each account, the
  exports and the statement PDFs. If the device trust has expired, it
  fails with exit 6 and points to `login`.
- **`load`** reads each download into the collector's own database. The
  history in JSON is the record of the transactions: each row has a
  fixed ID and a running balance. The exports are only kept, as a
  record of what the bank sent.

[DESIGN.md](DESIGN.md) §3 maps the bank's data service, §4.1 says why
every run uses a browser, and §4.2 covers the sign-in and the 2FA. The [`chase`](../chase/) collector, for another US
bank, is the model for this one.

## Setup

```
make build-firstcitizens
```

That build is for a checkout. Put your credentials in
`~/.secrets/firstcitizens.env` (chmod `0600`):

```
FIRSTCITIZENS_USERNAME='...'
FIRSTCITIZENS_PASSWORD='...'
```

Then sign in once with `wealthdb collect firstcitizens login`. After
that, `wealthdb refresh` runs the download and the load with every
other collector.

## Usage

```
wealthdb collect firstcitizens login                     # sign in; 2FA from the terminal if needed
wealthdb collect firstcitizens login --check             # does the trusted device still skip 2FA?
wealthdb collect firstcitizens vnc-login --fresh         # forget the device; do the full 2FA by hand over VNC
wealthdb collect firstcitizens download                  # fetch the last ~90 days
wealthdb collect firstcitizens download --lookback all   # complete history
wealthdb collect firstcitizens download --dry-run        # sign in, log the accounts and transaction totals, fetch nothing
wealthdb collect firstcitizens load                      # read the downloads into the database
wealthdb collect firstcitizens explore                   # record a session by hand over VNC, for work on the collector
```

`login` needs a **real terminal** to ask for the 2FA code. Each real
session can fire a real 2FA challenge. So run them on purpose, and
never several in quick succession. `download --dry-run` signs in too.

`download` exits 0 when the run is whole, and 4 when it came back
short. A run is short when the history of an account is missing or cut
off, or when a statement on the bank's list was not fetched. A short
run can still be loaded. `run.json` says which statements are missing,
for each account ([DESIGN.md](DESIGN.md) §4.2).

## Output

- Each download lands in a new folder,
  `$XDG_DATA_HOME/wealthdb/firstcitizens/<UTC-ts>/`, named for the time
  of the run.
- The collector's own database is
  `$XDG_DATA_HOME/wealthdb/firstcitizens/firstcitizens.db`.
  [DESIGN.md](DESIGN.md#silver-tables) lists its tables.
- Under `--debug`, the sign-in captures of `login`, `vnc-login` and
  `download` land in `~/.cache/wealthdb/debug/firstcitizens/screenshots/`.
  Each `explore` run writes to
  `~/.cache/wealthdb/debug/firstcitizens/<UTC-ts>/`. Both folders hold
  real account data, so treat them as sensitive.

The row of an incoming wire does not name who sent it. The history
JSON, the CSV and QFX exports and the statement PDF all leave it out.
So wealthdb cannot name the payer. A pin in `income.pins` sets the type
of income.

`load` reads the interest rate a statement states, with poppler's
`pdftotext`. A statement that states no rate gives no rate
([DESIGN.md §4.3](DESIGN.md#43-load)).

wealthdb counts these accounts as cash. It builds their balance over
time from the running balance, and adds each statement's interest rate.
Deposit accounts are not investments, so wealthdb shows no returns for
them. [DESIGN.md §4.4](DESIGN.md#44-gold-adapter) has the details.
