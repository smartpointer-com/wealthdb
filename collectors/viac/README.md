# viac

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates the provider's web client and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as VIAC's own web page**. It signs in with your
credentials and your multi-factor confirmations, then asks the portal for
data the way the web page does. The session it holds has **full rights**.
It is the same login a person uses to manage the account. VIAC offers no
login that can only read. Nothing but the way this code is written keeps
the session to reading. If malicious code were ever introduced into this
repository, its dependency chain, or the container images it runs, it
could act on your accounts with your full authority and cause
**irreversible financial damage, up to the total loss of the assets
reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach VIAC's terms of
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
affiliated with, endorsed by, or sponsored by VIAC or any other financial
institution; nothing in this repository is financial, legal, or tax
advice.

viac collects your pillar 3a accounts from [VIAC](https://viac.ch),
through its customer portal at `app.viac.ch`. It fetches:

- the list of your portfolios at VIAC;
- the holdings, strategy and fees of each pillar 3a portfolio;
- every transaction;
- the daily value of all your wealth at VIAC, and the asset allocation
  of all your portfolios together;
- the PDF documents, such as the period-end statements and the receipt
  of each trade, dividend, fee and interest payment.

`load` reads these files into viac's own database, which wealthdb
reads. The period-end statement PDFs also give the holdings from before
the first download
([DESIGN.md §5.1](DESIGN.md#51-historical-positions-from-the-reporting-pdfs)).

VIAC offers its customers no interface for their own programs. So viac
asks the portal for the same data that the portal's own web page shows
([DESIGN.md §1.1](DESIGN.md#11-why-a-scraper)). It needs no browser for
that, and no VNC. [DESIGN.md](DESIGN.md) says how it signs in and what
it asks for.

What you need:

- a VIAC login: the mobile number you sign in with, and your password;
- that phone, for the code (mTAN) that VIAC sends by SMS at each new
  sign-in.

A new sign-in needs the SMS code, so a person starts it. `download`
reuses the saved session, so `wealthdb refresh` downloads with no one
there while the session lasts.

viac is one of wealthdb's collectors. See [the architecture
overview](../../DESIGN.md) for how the parts of wealthdb fit together,
and [collectors/README.md](../README.md) for what every collector
shares. [relevate](../relevate/) works the same way, for Swiss vested
benefits, with a similar sign-in.

## Setup

1. Run `wealthdb config` and pick **VIAC** among your banks.
2. In a checkout, build the image once with `make build-viac`. An
   installed copy fetches it by itself at the first run.
3. Run `wealthdb refresh`. It asks for your mobile number and your
   password, and saves them. Then VIAC sends a code by SMS. Type it in
   the terminal when asked.

### Credentials

`login` reads two variables from `~/.secrets/viac.env`
([env-file rules](../README.md#conventions-shared-across-collectors)):

- `VIAC_LOGIN`: the mobile number in **E.164 form, with the country
  code**, such as `+41XXXXXXXXX`. On the website the country code sits
  in a separate drop-down list. Here it is part of the number.
- `VIAC_PASSWORD`: the VIAC login password.

## Verbs

| Verb | What it does |
| --- | --- |
| `login` | Signs in, asks for the SMS code, and saves the session to `viac-state.json` (chmod 0600). `--check` says whether the session is still alive; it sends no SMS. |
| `download` | Reads the portal with the saved session and writes one new run folder. It never signs in. |
| `load` | Reads the new run folders into the database. It skips a run it has read before. |
| `prune` | Deletes unfinished runs, and the HTTP traces of `download --debug`. |

## Examples

`wealthdb refresh` runs every step for you. Each step is also a command
of its own:

```sh
make build-viac                                           # from the repo root: the image and its base images
wealthdb collect viac login --check                       # session alive? exit 0 yes, 1 no, 3 cannot tell; no SMS
wealthdb collect viac login                               # sign in; sends an SMS mTAN
wealthdb collect viac download --dry-run                  # walk the portal's data; write nothing
wealthdb collect viac download                            # one new run; documents from the last ~90 days
wealthdb collect viac download --lookback all             # every document in the archive
wealthdb collect viac download --no-transaction-documents # skip the receipt PDFs of single events
wealthdb collect viac load                                # read new runs into the database
wealthdb collect viac prune --dry-run                     # print what prune would delete
```

`--lookback` limits both the documents and the transactions:

- `download` fetches only the PDFs whose `timestamp` falls in the
  window.
- VIAC always sends the full transaction history. The run keeps all of
  it, and `load` applies the window that `run.json` records. A run
  whose `run.json` has no window loads every transaction.

The holdings from before the first download come from the old
statements, so a first run uses `--lookback all`.

Within the window, every document is fetched.
`--no-transaction-documents` skips only the receipt PDFs of single
events (TRADE_REPORT, DIVIDEND, FEE_CHARGE, INTEREST,
DIVIDEND_CANCELLATION). `SECURITY_FUSION` PDFs are always fetched,
since only they record which old ISIN became which new one. A PDF that
an earlier run fetched is reused where that is safe. `--documents-force`
turns that off ([DESIGN.md §5](DESIGN.md#5-bronze-layout)).

`download` exits with status 4 when some documents could not be
fetched. The run is still complete, and `load` reads it. It exits with
6 when there is no saved session, or VIAC has ended it: run `login`
again. Any other failure exits with 1.

## Output

The files land in viac's data folder, normally
`~/.local/share/wealthdb/viac/`:

```
$XDG_DATA_HOME/wealthdb/viac/
├── 20260101T120000Z/                    one bronze dump per run
│   ├── run.json                         manifest: status, timestamp, flags, windows, document counts
│   ├── customer.json                    /rest/web/customer/current/<N-N>
│   ├── wealth/
│   │   ├── portfolio-inventory.json     master list (p3a + pvb + inv)
│   │   ├── summary.json                 daily NAV time series across all wealth
│   │   └── allocation.json              cross-portfolio allocation breakdown
│   ├── positions/<portfolio-num>/       p3a portfolios only
│   │   ├── strategy.json                strategy / risk level / custody bank
│   │   ├── assets.json                  current holdings per fund
│   │   └── fees.json                    fee config
│   ├── transactions/all.json            every transaction, keyed by portfolio
│   └── documents/
│       ├── index.json                   document catalog (one entry per document)
│       └── <docid>.pdf                  PDF binaries
└── viac.db                              silver SQLite
```

Each `download` saves its files in a new folder, named by its start
time in UTC. `viac.db` is viac's own database. Its tables are
`accounts`, `positions`, `cash_balances`, `instruments`,
`transactions`, `wealth_history` and `documents`.
[DESIGN.md §6](DESIGN.md#6-silver-schema) lists their keys and columns,
and §7 the columns wealthdb reads.

`prune` follows the
[rules every collector shares](../README.md#debug-artifacts-run-status-and-pruning-bronze).
[DESIGN.md §5.2](DESIGN.md#52-run-status--reclaiming-disk) says what it
does for viac.

## Read-only

VIAC's portal can start a contribution, change a strategy, change a
beneficiary and request a withdrawal. viac does none of that. Beyond
the sign-in it only reads. [AGENTS.md](AGENTS.md) §1 lists the allowed
surface.
