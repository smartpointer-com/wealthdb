# raiffeisen_at

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to Mein
ELBA (mein.elba.raiffeisen.at) with your credentials and your pushTAN
confirmations. Its browser is a real one, set up so that the site cannot
tell the difference. The session it holds has **full rights**. It is the
same login a person uses to move money. Mein ELBA offers no login that can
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
affiliated with, endorsed by, or sponsored by any bank of the Austrian
Raiffeisen Banking Group or any other financial institution; nothing in
this repository is financial, legal, or tax advice.

raiffeisen_at collects your **deposit accounts**, checking and savings,
from [Mein ELBA](https://mein.elba.raiffeisen.at/), the e-banking of the
Austrian Raiffeisen banks. For each account it fetches:

- the transactions, each with its booking date and its value date;
- the balance at the end of each day;
- the statement PDFs in the archive.

Mein ELBA keeps about three years of history. For older years, a branch
can print a transaction listing, which raiffeisen_at reads too
([below](#supplied-transaction-listings)).

Cards, financing, and any securities or wealth accounts the same login
may show are out of scope (see [AGENTS.md](AGENTS.md)). The name ends in
`_at` because Raiffeisen runs different banking systems in other
countries.

What you need:

- a Mein ELBA login: your Verfüger number, your PIN, and the code of
  your regional Raiffeisen bank;
- the Raiffeisen app on your phone, to approve the pushTAN that every
  sign-in sends.

Every run signs in, and a person has to approve its pushTAN in the
app. So `wealthdb refresh` runs raiffeisen_at only at a terminal, with
you there.

raiffeisen_at is one of wealthdb's collectors. See
[the architecture overview](../../DESIGN.md) for how the parts of
wealthdb fit together, and [collectors/README.md](../README.md) for what
every collector shares.

## How it works

- **Sign-in.** raiffeisen_at signs in on `sso.raiffeisen.at`, in a
  Camoufox browser that runs in the background. The form has a list of
  regions (Mandanten). Picking one puts that region's prefix in front of
  the Verfüger number.
- **pushTAN.** Every sign-in sends a pushTAN, which is approved in the
  Raiffeisen app. So `login` is part of `download`: each run opens one
  browser and sends one pushTAN.
- **Data** comes from the interface the Mein ELBA web page itself reads
  (its REST API). Each transaction has an id that does not change, a
  booking date and a value date. There is also a series of daily
  balances, and the statement archive.
- **`load`** writes raiffeisen_at's own database: the list of accounts,
  the transactions, the closing balance of each day, and the list of
  statements and listings.
- **wealthdb** shows each account as a cash account, with its closing
  balance for each day and its transactions
  ([DESIGN.md](DESIGN.md) §4.4).

[DESIGN.md](DESIGN.md) §3-Surface maps how Mein ELBA works. The
[`chase`](../chase/) and [`firstcitizens`](../firstcitizens/) collectors
are the deposit-account collectors this one follows.

## Setup

1. Run `wealthdb config` and pick **Raiffeisen (Mein ELBA)** among your
   banks.
2. In a checkout, build the image once:

   ```
   make build-raiffeisen_at
   ```

   An installed copy fetches it by itself at the first run.
3. Run `wealthdb refresh`. It asks for the three values below and saves
   them. Then it signs in. Check that the Raiffeisen app shows the same
   code as the terminal, then approve the pushTAN there. There is
   nothing to type.

The values are kept in `~/.secrets/raiffeisen_at.env` (chmod `0600`):

```
RAIFFEISEN_AT_USERNAME='...'   # the personal Verfüger number, WITHOUT the region prefix
RAIFFEISEN_AT_PASSWORD='...'   # the PIN
RAIFFEISEN_AT_REGION='...'     # the Mandant code selecting the regional bank (DESIGN.md §3-Surface·§B)
```

`RAIFFEISEN_AT_REGION` is the code of your regional bank group (the
Mandant), in lower case, such as `rbgbgld` for Burgenland. The sign-in
puts that group's prefix in front of your Verfüger number, so
`RAIFFEISEN_AT_USERNAME` holds the number without it.

## Usage

`wealthdb refresh` runs every step for you. Each step is also a command
of its own:

```
wealthdb collect raiffeisen_at download                 # sign in, then fetch (default window ~90 days)
wealthdb collect raiffeisen_at download --lookback all   # full history (the first, long run)
wealthdb collect raiffeisen_at download --dry-run        # sign in, record the accounts, fetch nothing
wealthdb collect raiffeisen_at download --fresh          # fill in the full region/Verfüger/PIN form
wealthdb collect raiffeisen_at login --check             # is a session still alive? (dead between runs is expected)
wealthdb collect raiffeisen_at vnc-login                 # sign in by hand over VNC, then fetch
wealthdb collect raiffeisen_at load                      # read new runs and the supplied listings into the database
wealthdb collect raiffeisen_at load --force              # rebuild the database from every run

wealthdb collect raiffeisen_at explore                   # record a session you drive over VNC
```

`download` fills in the region, the Verfüger number and the PIN from the
env file. When the form shows the card of a saved user instead, it
clicks the card. It then prints a 4-character comparison code
(Vergleichswert) and waits for the **pushTAN approval in the Raiffeisen
app**. The app shows the same code. There is nothing to type in the
terminal, but a person has to approve the pushTAN. Every real session
fires a real pushTAN,
`--dry-run` included. So start one only on purpose, and never several
in quick succession.

`download` exits with status 0 when the run is whole, and 4 when it
came back short. A run is short when an account's history, details or
balances are missing or cut off. It is also short when a statement, or
a part of the document list, did not arrive. `load` still reads a short
run.

`login --check` says whether a session is still alive. Between runs it
is normally dead. `vnc-login` is the fallback for a sign-in that does
not work by itself: you finish the sign-in by hand over VNC, and the
fetch follows.

`explore` is for finding out how Mein ELBA works. It opens Mein ELBA in
a browser that you see and drive with a VNC viewer, on the port the
wrapper forwards. It records the session in
`~/.cache/wealthdb/debug/raiffeisen_at/<UTC-ts>/`.
[DESIGN.md](DESIGN.md) §3 lists what to walk through.

## Output

- Each `download` saves the raw files in a new folder, named by its
  start time in UTC: `$XDG_DATA_HOME/wealthdb/raiffeisen_at/<UTC-ts>/`,
  normally under `~/.local/share/wealthdb/`.
- raiffeisen_at's own database is
  `$XDG_DATA_HOME/wealthdb/raiffeisen_at/raiffeisen_at.db`. Its tables
  are `accounts`, `transactions`, `daily_balances`, `documents`,
  `run_windows` and `run_accounts` ([DESIGN.md](DESIGN.md) §4.2).

## Supplied transaction listings

A branch can print a transaction listing for an account, from any start
date. This is a "SMARTBank Abfrage" PDF from the bank's core system.
Put such listings in `supplied/` in the data folder, beside the run
folders:

```
<data-dir>/
  <UTC-ts>/          download runs
  supplied/          transaction listings, any *.pdf / *.PDF, any names
  raiffeisen_at.db   the silver
```

Every `load` reads them, with no flag, so `wealthdb collect
raiffeisen_at load` picks them up too. For each listing, `load`:

- checks that its own figures add up: each day's closing balance, and
  the totals it states;
- finds the account it belongs to;
- fits it next to the history the downloads fetched. A day that a
  download covered in full keeps the downloaded data. Any other day
  comes from a listing that covers it: first one that prints the
  booking text, then the newest. A listing also fills in a day that a
  download saw only in part.

A listing must agree with all the data it overlaps, and its balance
must join without a jump. Otherwise it is left out whole. Listings may
overlap, and the same listing may be there twice. The log says what
became of each one: accepted, with the days it covers, or rejected, with
the reason. A listing that matches an account gets a row in the
database's `documents` table (`doc_kind = 'transaction_listing'`).

Every `load` works this out again. So adding, replacing or removing a
listing takes effect at the next `load`, and so does a later download
that reaches further back. An empty `supplied/` folder removes the rows
taken from listings. A missing one leaves them as they are. Listings
hold account data, like everything else in the data folder, and never
go into the repository. [DESIGN.md](DESIGN.md) §I has the detail.
