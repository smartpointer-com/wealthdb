# trumpaccount

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **impersonates a human user**: it drives a real,
stealth-hardened browser session that signs in to trumpaccount.com
with your email, your password and your second factor. The session it
holds is **fully privileged** — the same login a human uses to fund the
account — and the app offers no read-only sub-scope, so nothing but this
codebase's own discipline restricts the session to reading. If malicious
code were ever introduced into this repository, its dependency chain, or
the container images it runs, it could act on your accounts with your
full authority and cause **irreversible financial damage, up to the
total loss of the assets reachable from those credentials**.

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

A read-only collector for a Trump account, the US savings account for a
minor under IRC §530A, at [trumpaccount.com](https://trumpaccount.com/),
the app Robinhood runs for the US Treasury. It reads the **530A
accounts** a login can see: their balance, holdings, history, trade
confirmations and monthly statements. Contributions, bank links, elections and every other
surface of the app are out of scope (see [AGENTS.md](AGENTS.md)).

Part of the **wealthdb** suite. See
[the architecture overview](../../DESIGN.md) for the bronze → silver →
gold model and [collectors/README.md](../README.md) for shared collector
conventions.

## Status

The download signs in with an SMS code typed at the terminal and fetches
the 530A accounts into bronze. The load builds the silver, and wealthdb
reads it as the `trumpaccount` source. The load also reads each monthly
statement PDF into silver tables of its own, which wealthdb does not read
yet. The activity reports and the tax forms are not read.

## Setup

```
make build-trumpaccount
```

Credentials go in `~/.secrets/trumpaccount.env` (chmod `0600`):

```
TRUMPACCOUNT_USERNAME='...'   # the email you sign in with
TRUMPACCOUNT_PASSWORD='...'
```

`TRUMPACCOUNT_EMAIL` is accepted in place of `TRUMPACCOUNT_USERNAME`.

## Usage

```
wealthdb collect trumpaccount download         # sign in if needed, then fetch
wealthdb collect trumpaccount load             # parse the bronze into the silver
wealthdb collect trumpaccount login --check    # is a session alive? (no sign-in)
wealthdb collect trumpaccount vnc-login        # download, signed in by hand over VNC
wealthdb collect trumpaccount explore          # discovery harness over VNC
wealthdb collect trumpaccount prune --dry-run  # what prune would delete
```

`download` opens the app on its own browser profile. When the app is not
signed in, it fills the sign-in form from the env file. The app texts a
six-digit code to the phone on file, and the download asks for it at the
terminal. It then reads the accounts, orders, positions, dividends,
transfers, the account's value over time, and the PDFs of the trade
confirmations and the monthly statements.
Each run lands in its own folder of the bronze tree.

A download with no terminal never signs in. It stops with exit 6 when no
session is alive, and nothing is sent.

`load` parses every run not loaded yet into `trumpaccount.db`, beside the
bronze tree. `load --force` builds it again from every run.
[migrations/](migrations/) is the schema, and
[DESIGN.md §4](DESIGN.md#4-silver-and-the-gold-mapping) lists the tables
and how gold reads them.

`explore` and `vnc-login` print the VNC address to connect to. The
`explore` captures land in `~/.cache/wealthdb/debug/trumpaccount/`. They
hold real account data, so treat that folder as private.

Every sign-in sends a real code to a real phone. Run it deliberately and
never in quick succession.
