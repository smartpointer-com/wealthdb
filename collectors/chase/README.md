# chase

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
chase.com with your credentials and your multi-factor confirmations. Its
browser is a real one, set up so that the site cannot tell the difference.
The session it holds has **full rights**. It is the same login a person
uses to move money. Chase offers no login that can only read. Nothing but
the way this code is written keeps the session to reading. If malicious
code were ever introduced into this repository, its dependency chain, or
the container images it runs, it could act on your accounts with your full
authority and cause **irreversible financial damage, up to the total loss
of the assets reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach Chase's terms of
service; verifying that your use is permitted is likewise your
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
affiliated with, endorsed by, or sponsored by JPMorgan Chase or any other
financial institution; nothing in this repository is financial, legal, or
tax advice.

chase reads your accounts at [chase.com](https://www.chase.com), the
JPMorgan Chase website for personal banking. It only reads. It handles
two kinds of account:

- **deposit accounts** (checking and savings);
- **credit-card accounts**, read-only.

For each account it downloads the transaction exports and the statement
PDFs. Managing a card is out of scope: payments, autopay, limits,
disputes, and locking or unlocking a card. Any investment page the same
login may show is out of scope too ([DESIGN.md](DESIGN.md) §4).

Chase offers no API for this, so the collector uses the website, in a
browser built to pass for an everyday one (Camoufox). Chase ends the
session when the browser closes, and asks for a second step (2FA) at
every sign-in. So each `download` signs in, answers 2FA at the
terminal, and downloads, all while one browser stays open.

This collector is part of **wealthdb**.
[collectors/README.md](../README.md) covers what every collector
shares. [The architecture overview](../../DESIGN.md) shows how data
travels from a bank into wealthdb.

You need:

- the user ID and password you sign in to chase.com with;
- the Chase app on your phone. The first sign-in on a new browser
  profile offers only a push to the app, so the first download needs
  it. That is also true after `explore --fresh` wipes the profile.
  Later sign-ins also offer an 8-digit code by text or call;
- to be at the terminal for every download, because Chase asks for the
  second step each time.

## Status

Both kinds of account go all the way into wealthdb. wealthdb counts a
deposit account as cash, and a card as a debt that can carry over from
month to month (revolving credit).
[How wealthdb reads Chase data](../../wealthdb/docs/adapters/chase.md)
has the details.

- Deposit accounts: the collector handles the sign-in with a push or a
  code by text message, finding the accounts, the CSV and QFX exports,
  and the statement PDFs. It finds its way on these pages with markers
  taken from recorded sessions.
- Cards: the collector picks the account in the export form, saves
  each statement, and opens the card's documents. It finds its way on
  these pages with markers taken from recorded sessions. When one of
  these steps goes wrong, the run stops with an error. It never saves a
  file under the wrong account.

## Quick start

```sh
# 1. From the repo root, build the image and the shared base-camoufox
#    image under it.
make build-chase

# 2. Put the credentials in ~/.secrets/chase.env (chmod 0600):
#    CHASE_USERNAME=example-username
#    CHASE_PASSWORD='example-password'

# 3. Sign in and download. 2FA runs in the terminal: pick how to get the
#    code, then type the code or approve the push. Saves a new run folder.
wealthdb collect chase download
wealthdb collect chase download --lookback 1y   # widen the statement window
wealthdb collect chase download --no-documents  # skip the statement PDFs

# 4. Read the downloads into the collector's database.
wealthdb collect chase load
wealthdb collect chase load --force             # rebuild the database from every download; the old one stays until the new one is complete
```

Step 1 is for a checkout. After the first run, `wealthdb refresh` runs
the download and the load with every other collector. It runs chase
only at a terminal, because each download needs the second step.

`--lookback` limits only the statements. The activity export always
fetches all that Chase offers, about 24 months. Older history comes
from the statement PDFs.

Other verbs:

- `wealthdb collect chase vnc-login` is the fallback when the terminal
  2FA cannot find the control that asks for the challenge. It opens a
  remote screen (VNC), and the sign-in and 2FA are done by hand in the
  browser. The download then runs as in `download`.
- `wealthdb collect chase login` does nothing, because the sign-in is
  part of `download`. When a credential is missing, it says what to set
  up first. `wealthdb collect chase login --check` tests the stored
  browser profile without a 2FA push. Between runs it reports the
  session dead, as designed. It exits 0 when the session is alive, and
  1 when the sign-in form shows. It exits 3 when it cannot tell, for
  example with no network.
- `wealthdb collect chase prune --dry-run` shows what `prune` would
  delete. `wealthdb collect chase prune` deletes downloads that never
  finished, the `--debug` captures under `raw/svc/`, and old files in
  the debug folder.
- `wealthdb collect chase help` and
  `wealthdb collect chase <verb> --help` list the flags.

The 2FA dialog is a module of its own, with tests:
[`auth_dialog.py`](auth_dialog.py). Its demo plays the dialog on made-up
data and sends nothing. From the repo root:

```sh
PYTHONPATH=shared/collectorkit python3 collectors/chase/auth_dialog.py --demo
```

`wealthdb collect chase explore` records a session driven by hand, for
work on the collector itself. Its recordings are sensitive: they hold
real account and routing numbers, balances and payees. [DESIGN.md](DESIGN.md#discovery-harness)
describes it.

## Where the output goes

Each `download` makes a new folder in the collector's data folder
([data layout](../README.md#conventions-shared-across-collectors)). It
holds the list of accounts, the CSV and QFX activity exports of each
account, and the statement PDFs. `load` then writes the collector's
own database, `chase.db`, beside those folders.

Amounts and balances stay as Chase states them. A card's balance is the
amount owed, as a positive number, and card spending is negative.
wealthdb turns the card's sign around when it reads the database.
[DESIGN.md](DESIGN.md#where-the-output-goes) lists the files and the
tables.

## Read-only

On the Chase website, moving money, managing a card and changing
settings are one or two clicks from the account overview. All of it is
out of scope. The collector only moves between pages, filters and
exports, on these pages:

- the accounts overview;
- the statements area;
- the transaction history.

Reading a card is in scope. Changing one never is.
[AGENTS.md](AGENTS.md) lists exactly what is allowed and what is
forbidden.
