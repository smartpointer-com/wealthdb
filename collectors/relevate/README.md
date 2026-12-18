# relevate

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates the provider's web client and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as Relevate / Pensexpert's own web page**. It signs
in with your credentials and your multi-factor confirmations, then asks
the portal for data the way the web page does. The session it holds has
**full rights**. It is the same login a person uses to manage the account.
Relevate / Pensexpert offers no login that can only read. Nothing but the
way this code is written keeps the session to reading. If malicious code
were ever introduced into this repository, its dependency chain, or the
container images it runs, it could act on your accounts with your full
authority and cause **irreversible financial damage, up to the total loss
of the assets reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach Relevate /
Pensexpert's terms of service; verifying that your use is permitted is
likewise your responsibility.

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
affiliated with, endorsed by, or sponsored by Relevate / Pensexpert or any
other financial institution; nothing in this repository is financial,
legal, or tax advice.

relevate collects your vested-benefits accounts (pillar 2) from
Relevate, through its customer portal at `portal.pens-expert.ch`. It
fetches:

- the list of your accounts, with their cash balances;
- for each account: its deposits year by year, its performance, its
  fees, its investment allocation, and the model portfolio it follows;
- the PDF documents, such as the quarterly reports and the credit notes.

`load` reads these files into relevate's own database, which wealthdb
reads. The quarterly reports also give your holdings from before the
first download. The credit notes give each contribution.

relevate asks the portal for the same data that the portal's own web
page shows. It needs no browser for that, and no VNC.
[DESIGN.md](DESIGN.md) says how it signs in and what it asks for.

What you need:

- a Relevate portal login: your email or your OASI (AHV) number, and
  your password;
- the phone that Relevate sends a code (mTAN) to by SMS at each new
  sign-in.

A new sign-in needs the SMS code, so a person starts it. `download`
reuses the saved session, so `wealthdb refresh` downloads with no one
there while the session lasts.

relevate is one of wealthdb's collectors. See [the architecture
overview](../../DESIGN.md) for how the parts of wealthdb fit together,
and [collectors/README.md](../README.md) for what every collector
shares. [viac](../viac/) works the same way, for Swiss pillar 3a.

## Setup

1. Run `wealthdb config` and pick **Relevate (Pensexpert)** among your
   banks.
2. In a checkout, build the image once with `make build-relevate`. An
   installed copy fetches it by itself at the first run.
3. Run `wealthdb refresh`. It asks for your login and your password, and
   saves them. Then Relevate sends a code by SMS. Type it in the
   terminal when asked.

### Credentials

`login` reads two variables from `~/.secrets/relevate.env`
([env-file rules](../README.md#conventions-shared-across-collectors)):

- `RELEVATE_LOGIN`: the portal login (email or OASI number).
- `RELEVATE_PASSWORD`: the portal password.

### Configuration

The wrapper reads `${XDG_CONFIG_HOME:-$HOME/.config}/relevate.cfg` (or
`$RELEVATE_CFG`) when it exists. The file is plain bash, and it can set:

```sh
RELEVATE_SECRETS_DIR=/path/to/secrets
RELEVATE_DATA_DIR=/path/to/wealthdb/relevate
RELEVATE_DEBUG_DIR=/path/to/cache/relevate-debug
RELEVATE_IMAGE=wealthdb/relevate:<tag>   # default: the checkout's image tag
RELEVATE_CONTAINER=relevate
```

### Docker on macOS

relevate runs in Docker. Under Colima, a `mounts:` list in
`colima.yaml` replaces Colima's default share of your home folder. So
name your home folder in that list too.

## Verbs

| Verb | What it does |
| --- | --- |
| `login` | Signs in, asks for the SMS code, and saves the session's cookies to `relevate-state.json` (chmod 0600). `--check` tests the session and prints `ALIVE`, `DEAD` or `MISSING`, or exits 3 when it cannot tell. It sends no SMS. |
| `download` | Reads the portal with the saved session and writes one new run folder. It never signs in. With no live session, it stops and asks for `login`. |
| `load` | Brings the database's tables up to date, then reads each new run into it. It skips a run whose `run.json` has a status other than `complete`. It skips a run it has read before. |
| `prune` | Deletes unfinished runs, and the HTTP traces of `download --debug`. |

`wealthdb collect relevate help` prints the full list, including `build`
and `sh`.

## Examples

`wealthdb refresh` runs every step for you. Each step is also a command
of its own:

```sh
make build-relevate                                               # from the repo root: the image and its base images
wealthdb collect relevate login --check                           # session alive? no mTAN
wealthdb collect relevate login                                   # sign in; sends an SMS mTAN
wealthdb collect relevate download --dry-run                      # read the two listings, log the plan, write nothing
wealthdb collect relevate download                                # one new run; documents from the last ~90 days
wealthdb collect relevate download --lookback all                 # every document in the archive
wealthdb collect relevate download --lookback 2020-01-01          # an ISO start date works too
wealthdb collect relevate download --no-documents                 # everything except the document index and PDFs
wealthdb collect relevate download --mode portfolios --limit-portfolios 1
wealthdb collect relevate load                                    # read new runs into the database
wealthdb collect relevate prune --dry-run                         # print what prune would delete
```

`--mode {all,accounts,portfolios,documents}` and the `--limit-*` flags
run one part again quickly, for work on the collector.

`--lookback` sets the start of the window:

- The portal gives deposits (`/deposits`) only for a whole year. So
  `download` asks for every year from the window's first year to the
  current one.
- The portal always sends the whole document index. `download` saves
  all of it, then fetches only the PDFs whose `createDate` falls in the
  window.
- A PDF that is the same as one in an earlier complete run is reused
  where that is safe. `--documents-force` turns that off
  ([DESIGN.md §4.1](DESIGN.md#41-flow), step 7).

`download` exits with status 4 when some files failed. The run is
still complete, and `load` reads it. It exits with 6 when there is no
saved session, or the portal refuses it: run `login` again. It exits
with 3 when it cannot tell whether the session is alive, and then
downloads nothing. It exits with 1 when the list of accounts could not
be fetched.

## Output

The files land in relevate's data folder, normally
`~/.local/share/wealthdb/relevate/`:

```
$XDG_DATA_HOME/wealthdb/relevate/
├── 20260101T120000Z/              one bronze dump per run
│   ├── run.json                   manifest: status, windows, accounts, document counts, errors
│   ├── accounts/                  investment overview + small ancillary endpoints
│   ├── portfolios/<slug>/         per-portfolio JSON (slug = sha256 of the account number)
│   └── documents/                 index.json + <docId>.pdf
└── relevate.db                    silver SQLite
```

Each `download` saves its files in a new folder, named by its start
time in UTC. [DESIGN.md §6](DESIGN.md#6-bronze-layout) lists every
file.

`relevate.db` is relevate's own database. Its tables are `accounts`,
`cash_balances`, `positions`, `instruments`, `performance_points`,
`transactions`, `documents`, `historical_position_snapshots` and
`historical_cash_balances`:

- `positions` holds the target allocation of the model portfolio.
- The `historical_*` tables hold the units and values that the
  quarterly reports print.
- `transactions` holds the contributions read from the credit notes.

[DESIGN.md §7](DESIGN.md#7-silver-schema) lists their keys and columns.

`prune` follows the
[rules every collector shares](../README.md#debug-artifacts-run-status-and-pruning-bronze).
[DESIGN.md §6](DESIGN.md#6-bronze-layout) says what it does for
relevate.

## Read-only

Relevate's portal can change an investment strategy, change a
beneficiary and request a payout. relevate does none of that. Beyond the
sign-in it only reads. [AGENTS.md](AGENTS.md) §1 lists the allowed
surface.
