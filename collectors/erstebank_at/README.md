# erstebank_at

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
George (george.sparkasse.at) with your user name and your George app
confirmations. Its browser is a real one, set up so that the site cannot
tell the difference. The session it holds has **full rights**. It is the
same login a person uses to move money. George offers no login that can
only read. Nothing but the way this code is written keeps the session to
reading. If malicious code were ever introduced into this repository, its
dependency chain, or the container images it runs, it could act on your
accounts with your full authority and cause **irreversible financial
damage, up to the total loss of the assets reachable from those
credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach the bank's terms
of service; verifying that your use is permitted is likewise your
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
affiliated with, endorsed by, or sponsored by Erste Bank, any Austrian
Sparkasse, or any other financial institution; nothing in this repository
is financial, legal, or tax advice.

erstebank_at collects your **checking accounts** (Girokonto) and your
**credit cards** from [George](https://george.sparkasse.at/), the
e-banking of Erste Bank und Sparkassen in Austria. For each account and
card it fetches:

- the transactions, each with its booking date, its value date and the
  running balance;
- the statement PDFs.

Savings, securities, loans and any other product the same login may
show are out of scope (see [AGENTS.md](AGENTS.md)). The name ends in
`_at` because Erste runs a separate George system in each country.

What you need:

- a George login: your user name (Verfügernummer or alias);
- the George app on your phone, or George ID on a computer, to approve
  the sign-in.

A run that finds no live session signs in, and a person has to approve
its push. So `wealthdb refresh` runs erstebank_at only at a terminal,
with you there.

erstebank_at is one of wealthdb's collectors. See
[the architecture overview](../../DESIGN.md) for how the parts of
wealthdb fit together, and [collectors/README.md](../README.md) for what
every collector shares.

## How it works

- **Sign-in** happens on `login.sparkasse.at`, in a Camoufox browser
  that runs in the background. The form asks for the user name only.
- **The push** is a request to approve the sign-in, in the George app or
  in George ID. `download` prints the 4-character comparison code that
  the page shows. A sign-in lasts a while after the browser closes,
  less than a day ([DESIGN.md](DESIGN.md) §F). A run that finds one
  still alive needs no push. `login` is part of `download`.
- **Data** comes from the interface that the George web page itself
  reads (its REST API). It gives the lists of accounts and cards, the
  transactions of each, and the statement PDFs. Each transaction has an
  id that does not change, a booking date, a value date and the running
  balance.
- **`load`** writes erstebank_at's own database: the accounts and cards,
  the transactions, a closing balance for each day and account, and the
  statement lists and PDFs. A card's balance is stored as the amount
  owed, a positive number.
- **wealthdb** shows each account as a cash account and each card as a
  card account. Each has its closing balance for every day, and its
  transactions ([DESIGN.md](DESIGN.md) §6).

[DESIGN.md](DESIGN.md) maps how George works.

## Setup

1. Run `wealthdb config` and pick **Erste Bank (George)** among your
   banks.
2. In a checkout, build the image once:

   ```
   make build-erstebank_at
   ```

   An installed copy fetches it by itself at the first run.
3. Run `wealthdb refresh`. It asks for your user name and saves it. Then
   it signs in. Check that the push in the George app or George ID shows
   the same code as the terminal, then approve it. There is nothing to
   type.

The user name is kept in `~/.secrets/erstebank_at.env` (chmod `0600`):

```
ERSTEBANK_AT_USERNAME='...'   # the George user name (Verfügernummer or alias)
```

## Usage

`wealthdb refresh` runs every step for you. Each step is also a command
of its own:

```
wealthdb collect erstebank_at download                  # sign in if needed, then fetch (default window ~90 days)
wealthdb collect erstebank_at download --lookback all   # full history (the first, long run)
wealthdb collect erstebank_at download --dry-run        # read the lists of accounts and cards only
wealthdb collect erstebank_at login --check             # is a session alive? (no push)
wealthdb collect erstebank_at vnc-login                 # sign in by hand over VNC, then fetch
wealthdb collect erstebank_at load                      # read new runs into the database
wealthdb collect erstebank_at load --force              # rebuild the database from every run

wealthdb collect erstebank_at explore                   # record a session you drive over VNC
```

`download` types the user name from the env file. It then prints the
comparison code and waits for the push to be approved. There is nothing
to type in the terminal, but a person has to approve the push. A run
that finds no live
session fires a real push, `--dry-run` included. Start one only on
purpose, and never several in quick succession.

**Approve a push only when it shows the code the terminal printed.**
Sometimes a run cannot show the code, or stops before the approval.
It then takes its push back with the cancel link of the wait screen. Do
not approve a push for that run. A run that exits with "A push may have
been sent" could not take its push back. Do not approve that push
either. Run
again once it has lapsed ([DESIGN.md](DESIGN.md) §B).

`download` exits with status 0 when the run is whole, and 1 when it
could not finish. It exits with 4 when it came back short:

- a transaction history was read only in part;
- a statement list or a statement PDF failed;
- an account or card in the list came without its ids.

`load` still reads a short run, and the next run asks again.

`explore` is for finding out how George works. It prints a VNC address
and records the session in
`~/.cache/wealthdb/debug/erstebank_at/<UTC-ts>/`. That folder holds real
account data. `prune` deletes it once it is an hour old:

```
wealthdb collect erstebank_at prune --dry-run
```

## Output

- Each `download` saves the raw files in a new folder, named by its
  start time in UTC: `$XDG_DATA_HOME/wealthdb/erstebank_at/<UTC-ts>/`,
  normally under `~/.local/share/wealthdb/`. Each run holds the lists of
  accounts and cards, one history file per account or card, and the
  statement PDFs with their lists.
- erstebank_at's own database is
  `$XDG_DATA_HOME/wealthdb/erstebank_at/erstebank_at.db`. Its tables
  are `accounts`, `transactions`, `daily_balances`, `statements`,
  `documents`, `run_accounts` and `dump_runs` ([DESIGN.md](DESIGN.md)
  §5).
