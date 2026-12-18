# trumpaccount

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
trumpaccount.com with your email, your password and your second factor.
Its browser is a real one, set up so that the site cannot tell the
difference. The session it holds has **full rights**. It is the same login
a person uses to fund the account. The app offers no login that can only
read. Nothing but the way this code is written keeps the session to
reading. If malicious code were ever introduced into this repository, its
dependency chain, or the container images it runs, it could act on your
accounts with your full authority and cause **irreversible financial
damage, up to the total loss of the assets reachable from those
credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach Robinhood's terms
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
affiliated with, endorsed by, or sponsored by the US Department of the
Treasury, Robinhood, BNY, or any other financial institution; nothing in
this repository is financial, legal, or tax advice.

trumpaccount reads a Trump account: the US savings account for a minor
under IRC §530A, at [trumpaccount.com](https://trumpaccount.com/).
Robinhood runs that app for the US Treasury. The collector only reads.
It reads the **530A accounts** a login can see:

- the balance and the holdings;
- the history;
- the trade confirmations;
- the monthly statements.

Contributions, bank links, elections and every other part of the app
are out of scope (see [AGENTS.md](AGENTS.md)).

This collector is part of **wealthdb**.
[collectors/README.md](../README.md) covers what every collector
shares. [The architecture overview](../../DESIGN.md) shows how data
travels from a bank into wealthdb.

You need:

- the email and password you sign in to the app with;
- the phone the app texts its six-digit code to, whenever a download
  has to sign in;
- a terminal for those downloads, to type the code.

## Status

The download signs in with a code by text message, typed at the
terminal. It fetches the 530A accounts. The load reads them into the
collector's own database, and wealthdb reads that as the `trumpaccount`
source. The load also reads each monthly statement PDF into tables of
their own, which wealthdb does not read yet. The activity reports and
the tax forms are not read.

## Setup

```
make build-trumpaccount
```

That build is for a checkout. Put your credentials in
`~/.secrets/trumpaccount.env` (chmod `0600`):

```
TRUMPACCOUNT_USERNAME='...'   # the email you sign in with
TRUMPACCOUNT_PASSWORD='...'
```

`TRUMPACCOUNT_EMAIL` works in place of `TRUMPACCOUNT_USERNAME`.

Then run `wealthdb collect trumpaccount download` at a terminal, and
type the code the app texts you. After that, `wealthdb refresh` at a
terminal runs the download and the load with every other collector.

## Usage

```
wealthdb collect trumpaccount download         # sign in if needed, then fetch
wealthdb collect trumpaccount load             # read the downloads into the database
wealthdb collect trumpaccount login --check    # is a session alive? (no sign-in)
wealthdb collect trumpaccount vnc-login        # download, signed in by hand over VNC
wealthdb collect trumpaccount explore          # record a session by hand over VNC, for work on the collector
wealthdb collect trumpaccount prune --dry-run  # what prune would delete
```

`download` opens the app in a browser profile of its own. When the app
is not signed in, it fills in the sign-in form from the env file. The
app texts a six-digit code to the phone on file, and the download asks
for it at the terminal. Then it reads:

- the accounts, orders and positions;
- the dividends and the transfers;
- the account's value over time;
- the PDFs of the trade confirmations and the monthly statements.

Each run saves its files in a folder of its own.

A download with no terminal never signs in. It stops with exit 6 when no
session is alive, and nothing is sent.

`load` reads every run not loaded yet into the collector's own
database, `trumpaccount.db`, beside the run folders. `load --force`
builds it again from every run. [migrations/](migrations/) holds the
layout of the database, and
[DESIGN.md §4](DESIGN.md#4-silver-and-the-gold-mapping) lists the
tables and how wealthdb reads them.

`explore` and `vnc-login` print the VNC address to connect to. The
`explore` captures land in `~/.cache/wealthdb/debug/trumpaccount/`. They
hold real account data, so treat that folder as private.

Every sign-in sends a real code to a real phone. Run it on purpose, and
never several in quick succession.
