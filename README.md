# wealthdb

A personal-finance and investment-performance data suite.

It collects holdings, transactions and documents from banks,
brokerages, pension providers and private-market platforms. It
consolidates them into one local database. From that database,
one CLI and an optional set of dashboards answer:

- what was held, anywhere, as of any date;
- what is really owned, every fund looked through to what it holds;
- what the holdings yield, and how they move with interest rates;
- what each account, each portfolio and the whole returned;
- what came in and what went out, typed and categorised;
- where the cash went, as a cash flow statement with the household's
  own internal moves taken out.

The collectors download, the engine consolidates, the reports read.
All data stays on the local machine, and no service sits in between,
with four exceptions:

- A login linked through [Plaid](collectors/plaid/). Plaid reads that
  institution and keeps a copy of its data. Its sign-in page asks to
  share data with "wealthdb on your computer": that is your own
  installation, through your own Plaid account.
- The model that `wealthdb categorize` and `resolve-symbols` ask. When
  it runs on a remote endpoint, it receives the merchant, payer and
  instrument names it is asked about
  ([SPENDING.md §5](wealthdb/docs/SPENDING.md#5-what-leaves-the-machine)).
- The [`refdata`](collectors/refdata/) collector. It asks public
  sources about each fund and security held, by its identifier. They
  see which securities are asked about. Each source also sees who asks,
  FINRA by the API client its requests carry. No amount, account or
  bank is sent.
- The images of an installed copy. A Homebrew or Debian install
  fetches the image of each collector that runs in a container from
  GitHub's registry, ghcr.io, the first time it runs. GitHub sees
  which collectors are fetched. No account data is sent.

None of these sends anything to SmartPointer AG, which publishes
wealthdb. wealthdb has no cloud service.

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **The wealthdb suite handles fully privileged financial-account
> credentials. Read this disclaimer in full before configuring any
> credential anywhere in the suite.**

The [collectors](collectors/) sign in to banks, brokerages, and
pension providers with your credentials and your multi-factor
confirmations. The web-scraping collectors **impersonate a human
browser user** (a stealth-hardened browser session), and the API
collectors hold **write-capable credentials**; in both cases the
session is fully privileged — the same login a human uses to move
money — and no provider offers a read-only sub-scope. Nothing but
the codebase's own discipline restricts the collectors to reading.
Plaid is the exception: its tokens read data and cannot move money.
Plaid's keys and tokens still expose the data of every linked login.
If malicious code were ever introduced into this repository, its
dependency chain, or the container images it runs, it could act on
your accounts with your full authority and cause **irreversible
financial damage, up to the total loss of the assets reachable
from those credentials**.

**You are solely responsible for a thorough, independent security
audit** of this code, its dependency chain, and its runtime images
**before** entrusting the suite with credentials, and again after
every update or rebuild. If you cannot perform such an audit, do
not hand this software real credentials. Automated access may
additionally breach a provider's terms of service; verifying that
your use is permitted is likewise your responsibility.

**No warranty; no liability.** This software is provided “AS IS”,
without warranty of any kind, express or implied, including but
not limited to the implied warranties of merchantability, fitness
for a particular purpose, title, and non-infringement. To the
maximum extent permitted by applicable law, **SmartPointer AG and
the contributors accept no responsibility for, and shall not be
liable for, any claim, damages, or other liability** — whether in
an action of contract, tort, or otherwise — arising from, out of,
or in connection with this software or its use, including without
limitation unauthorized or erroneous transactions, loss of funds
or other assets, credential or data compromise, account suspension
or termination, and any direct, indirect, incidental, special,
consequential, or punitive damages. Your use is entirely at your
own risk. See [LICENSE](LICENSE) for the governing terms. This
software is not affiliated with, endorsed by, or sponsored by any
financial institution; nothing in this repository is financial,
legal, or tax advice.

## What it does

wealthdb gives one private, complete view of a household's money,
across every account it collects, and answers the questions a household
asks of it.

**Net worth and allocation, as of any day.** What is held, where, and
what it is worth, in one currency at that day's rates. Holdings are
classified by what they are exposed to and how they are held, so the
answer can be "a third listed equity, a fifth real estate, a tenth of
it inside retirement plans" rather than a list of tickers.

**Investment performance.** Time-weighted and money-weighted returns
for each account, each portfolio, each provider and the whole, over any
period. Money moved between the household's own accounts is not counted
as gain or loss, and every figure carries its own caveats. A bridge
says why net worth moved: what was saved, what was gained, and what
joined or left the tracked accounts. A benchmark, a plain mix of
public funds, can stand beside the returns, the allocation, the
exposure and the yield. Realized and unrealized gains come from the
cost basis and tax lots the providers state. A crypto exchange or an
old brokerage statement often states none. There a lot engine rebuilds
them from the trades, first in first out by default. Every rebuilt
figure says so.

**Exposure.** What is really owned: every fund looked through to the
stocks and bonds it holds, added to what is held directly, by asset
class, sector, size, country, currency, credit, maturity and issuer,
and where each holding legally sits. The fund data comes from public
sources the `refdata` collector reads. Where nothing describes a fund,
a proxy the config names stands in, and every gap is listed.

**Yield.** What the holdings earn, and how their value moves with
interest rates. Each holding gets its yields. Each bond, fund and
deposit also gets its duration and its rate sensitivity. Cash is set
against its currency's benchmark rate. The public yield curves come
from the `fred` and `curves` collectors.

**Income and spending.** What arrived — wages, interest, dividends,
rent — and what left, grouped by category, across all cards and
accounts, and what the holdings are expected to pay. The household's
own transfers are taken out, so a move from checking to savings never
looks like spending.

**Cash flow.** A cash flow statement for the household: what came in,
what went out, what was invested or sold, what went into or came out of
retirement plans and trusts, and what was left. As a table, and as a
Sankey diagram.

A few of the questions it answers, and the commands behind them:

```sh
wealthdb holdings global -d 2024-12-31 -x CHF        # net worth at the end of 2024, in CHF
wealthdb returns portfolios 2025                     # how each portfolio did in 2025
wealthdb returns global --benchmark "Global 60/40"   # the whole against a plain 60/40 mix
wealthdb returns bridge 2025 --period annual         # why net worth moved: saved, onboarded, gained
wealthdb gains realized 2025                         # every lot sold in 2025, with its gain
wealthdb exposure countries                          # where the money is, every fund looked through
wealthdb yield global -x CHF                         # what the holdings yield, by currency
wealthdb spending categories 2025 --period annual    # last year's spending by category
wealthdb spending fees 2025                          # what each portfolio cost in fees
wealthdb income summary 2025-01 2025-03 -C +withheld # Q1 income, with the tax withheld beside it
wealthdb cashflow sankey 2025                        # the year's cash flow as a diagram
wealthdb cashflow projection --period quarterly      # the next twelve months' cash flow projected, by quarter
```

Every report is available in three places:

- the command line, as a table, CSV or JSON;
- a set of local dashboards (`wealthdb web`) for net worth, allocation,
  returns, gains, spending, income, cash flow, exposure, yield and
  private markets;
- AI agents, over MCP (`wealthdb mcp`).

A privacy mode hides amounts and account numbers, for a screen others
may see. The CLI's `-p` redacts them, and most dashboards have a twin
that shows shares instead. What is held stays legible.

`wealthdb help` lists every command with its flags; the topic documents
under [Documentation](#documentation) cover each feature in depth.

## Use with AI agents

The same reports are safe to put in front of an AI agent. An agent is
genuinely useful when it can answer questions over a complete financial
picture. It is genuinely dangerous when the way to get there is handing
it banking credentials: a fully privileged e-banking login in the hands
of a probabilistic, prompt-injectable system is a standing invitation
for irreversible damage. wealthdb keeps the two apart:

1. **Credentials are handled only by static, reviewable code.**
   The collectors are deterministic scripts that can be audited line
   by line. A person starts each run and answers each MFA challenge.
   No agent drives a banking session, and no agent ever sees a
   credential. A login linked through Plaid is handled by
   Plaid's code instead. Its sign-in starts on a page Plaid hosts,
   and Plaid holds the access to the institution. The collector
   keeps Plaid's keys and one token per login. A token reads data
   and cannot pay.
2. **The collectors only read.** Their contract is navigate,
   filter, export. No code path submits a form, places an order or
   changes a setting, and no CLI flag can enable one.
3. **The data lands locally.** Everything is parsed into local
   databases and consolidated into one queryable gold store.
   Nothing is sent to any third-party service, with the four
   exceptions named at the top: Plaid, a remote model that
   `categorize` and `resolve-symbols` ask, the public sources
   `refdata` asks about each holding, and the registry an installed
   copy fetches its images from.
4. **Agent access is read-only by construction.** The MCP server
   (`wealthdb mcp`, [mcp/README.md](mcp/README.md)) serves the
   reports as tools. It has no tool that writes, and it opens the
   database read-only for one call at a time. As a container it also
   mounts the data read-only. An agent with a shell can run the CLI
   instead, with `--read-only`.
   [skills/wealthdb-ro/SKILL.md](skills/wealthdb-ro/SKILL.md) teaches
   an agent which commands to run. Either way, an agent sees only
   consolidated, local, read-only queries.

The result is a clean separation. An agent runs the same reports a
person does, through the MCP server or `wealthdb --read-only`. The
server's privacy endpoint, or `-p` on the CLI, keeps amounts and
account numbers out of a transcript. No agent is ever given write
access to the financial data, let alone the banking credentials that
produced it.

## Data sources

There is one collector per provider.
[collectors/README.md](collectors/README.md) has the full table.

- **Banks** — [UBS](collectors/ubs-web/) (netbanking and the
  [PSN feed](collectors/ubs-psn/)), [Swissquote](collectors/swissquote/),
  [Raiffeisen Austria](collectors/raiffeisen_at/),
  [Erste Bank Austria](collectors/erstebank_at/),
  [Chase](collectors/chase/), [First Citizens](collectors/firstcitizens/);
  [American Express](collectors/amex/) cards.
- **Brokerages** — [Schwab](collectors/schwab-api/) (the Trader API and
  the [client web](collectors/schwab-web/)), [Fidelity](collectors/fidelity-web/).
- **Pensions** — [VIAC](collectors/viac/) (pillar 3a),
  [Relevate](collectors/relevate/) (pillar 2 vested benefits).
- **Crypto** — [CoinTracking](collectors/cointracking/).
- **Aggregators** — [Plaid](collectors/plaid/) reaches the banks,
  brokers and card issuers it covers, one linked login at a time.
- **Private markets** — [AngelList](collectors/angellist/),
  [Carta](collectors/carta/), [EquityZen](collectors/equityzen/).
- **Archives and reference** — [SVB](collectors/svb/) statement
  archives (load-only); [`manual`](collectors/manual/) for holdings
  with no portal, such as property, private loans and escrow claims;
  [ECB](collectors/ecb/) exchange rates, with no key;
  [FRED](collectors/fred/) for historic FX rates and the Treasury curve;
  [`curves`](collectors/curves/) for the euro and franc government
  yield curves; [`refdata`](collectors/refdata/) for what each fund
  holds and states about itself, what each company reports, and the
  distributions each fund and share pays.

## Adding a data source

wealthdb is designed to be extensible. Adding a bank, brokerage or
pension provider means writing one collector and its adapter. The
rest of the suite is untouched.

- Every collector is a self-contained program with the same four
  verbs: `login`, `download`, `load` and `prune`. It owns its raw
  downloads (bronze) and its parsed, source-shaped SQLite (silver).
  It never touches gold.
- The gold engine reads that silver through an adapter: one Go
  package that implements one interface and yields canonical records.
  An adapter never sees the gold schema.
- The shared [`collectorkit`](shared/collectorkit/) library supplies
  the common parts: the CLI, credential files, browser sessions and
  two-factor prompts, bronze and silver plumbing, and statement
  parsers. A new collector adds only what is specific to its source.

[NEW-COLLECTOR-PROMPT.md](NEW-COLLECTOR-PROMPT.md) is the playbook
for building a collector with an AI coding agent. It has a kickoff
prompt template, a phased build plan, the protocol for the person who
drives the live banking sessions, and the lessons from the existing
fleet. Almost every collector in this repository was built that way.
The agent never sees a credential; the person answers the login and
two-factor prompts.

## How it is built

Four parts, and a demo, in one repository:

| Part | What it is | Runs as |
| --- | --- | --- |
| [`collectors/`](collectors/) | One program per source. Each logs in, downloads the raw files (bronze) and parses them into a source-shaped SQLite database (silver). | Docker, or a Python venv |
| [`wealthdb/`](wealthdb/) | The gold engine. It reads every silver database into one canonical DuckDB store and serves the reports. | Go, in Docker or as a program |
| [`web/`](web/) | The optional dashboards: Metabase over a read-only snapshot of gold. | Docker, or a Java program |
| [`mcp/`](mcp/) | The optional MCP server: the reports as tools for AI agents, read-only over live gold. | the engine, in Docker or as a program |
| [`demo/`](demo/) | An invented household, generated into synthetic silver sources, for trying wealthdb without a bank. | Python, stdlib only |

```
collectors/<source>/         wealthdb/
  download  → bronze            load  ─┐
  load      → silver  ────────────────┼─→ gold (DuckDB)  →  wealthdb holdings | returns | gains | exposure
  (one SQLite per source)             │                     wealthdb yield | spending | income | cashflow
                                      │                     wealthdb transactions
                                      │                     wealthdb web  (Metabase, over a snapshot)
                                      │                     wealthdb mcp  (AI agents, read-only)
```

Sources only meet at gold. A collector never reads another collector's
data and never touches gold; the engine reads silver and never writes
it. Every part has a `README.md` (usage). Most add a `DESIGN.md`
(internals; the engine's is under `wealthdb/docs/`) and an `AGENTS.md`
(rules for coding agents). [DESIGN.md](DESIGN.md) describes the
bronze → silver → gold model.

## Getting started

There are three ways to install wealthdb. Each one gives the two
commands, `wealthdb` and `wealthdb-collect`.

**On a Mac with Apple silicon**, with [Homebrew](https://brew.sh):

```sh
brew install smartpointer-com/tap/wealthdb
```

**On Ubuntu 22.04, 24.04 or 26.04 (x86-64)**, with the package of the
[latest release](https://github.com/smartpointer-com/wealthdb/releases/latest):

```sh
sudo apt install ./wealthdb_<version>_amd64.deb
```

Both run the engine, the dashboards and the MCP server as programs on
the computer, with no Docker. Most collectors that sign in to a bank
run in a container. On a Mac, wealthdb starts a small container engine
of its own for them. When Colima or Docker is missing, it asks before
it installs them. On Ubuntu, such a collector needs Docker
(`sudo apt install docker.io`, and this account in the `docker`
group).

An installed copy does not run the collectors that need Python
packages: refdata, svb and ubs-psn. Nor does it run the verbs of
schwab-api and fidelity-web that run outside a container, such as
their `load`. These run from a checkout.

**From a checkout**, to develop or to run the newest code. Needs
`git`, `make`, Docker and Python 3.10 or newer, on macOS or Linux. No
Go toolchain: the engine builds inside its container. The engine, the
dashboards and the MCP server can run as programs on the computer here
too: [wealthdb/docs/NATIVE.md](wealthdb/docs/NATIVE.md).

```sh
git clone <this repo> && cd wealthdb
make all                          # build the engine, the dashboards and every collector
make install                      # put wealthdb and wealthdb-collect on PATH (~/.local/bin)
```

Then, whichever way it was installed:

```sh
wealthdb config                   # pick the currency and the banks; each answer is saved at once
wealthdb init                     # create the gold database
wealthdb-collect viac login       # the collect commands the setup names, here for VIAC
wealthdb-collect viac download    # fetch the raw data (bronze)
wealthdb-collect viac load        # parse it into the source's database (silver)
wealthdb load -a                  # consolidate every source (gold)
wealthdb holdings global          # the first report
wealthdb web start                # the dashboards (optional; see web/README.md)
wealthdb mcp start                # the reports for AI agents (optional; see mcp/README.md)
```

`wealthdb config` asks a few questions and names the next command at
each step. Ctrl+C stops it, and the next run starts from the saved
answers. A bank in another currency than the reports' needs exchange
rates, and the setup adds the ECB's, which need no key. Once every
step holds an answer, it is a menu that changes one part of the setup
at a time, the AI model included. After an edit of the file by hand,
`wealthdb config validate` checks it.

Later, `wealthdb refresh` fetches new data from every bank of the
config. It loads the data and refreshes the dashboards in one go. The
banks that need a person to sign in run first, then the rest.
`wealthdb refresh --unattended` never waits for a person, so it suits
a nightly job. At the end it names each bank whose sign-in needs a
person again
([collectors/README.md](collectors/README.md#every-collector-at-once-wealthdb-refresh)).

Credentials go in `~/.secrets/<source>.env`; a collector's `login`
names the variables. Data lands under `$XDG_DATA_HOME/wealthdb`, which
defaults to `~/.local/share/wealthdb`. `make` alone lists every build
and test target. [collectors/README.md](collectors/README.md) has the
flags all collectors share — data locations, the `--lookback` window —
and [wealthdb/README.md](wealthdb/README.md) the engine's subcommands.

A second setup is another config file. `wealthdb -c <file> …` keeps
its data in the config's folder and runs servers of its own
([wealthdb/docs/DESIGN.md §4.2](wealthdb/docs/DESIGN.md#a-setup-of-its-own)).

The yield report and the income projection run with no setup of their
own. A `yield` block in the config adds the benchmark curves and the
withholding rates ([wealthdb/docs/YIELD.md](wealthdb/docs/YIELD.md)
§8). The `quality` column says what each figure rests on, and the
coverage view lists what is missing and what would fill it:

```sh
wealthdb yield global             # what the holdings yield, by currency, and what each yield rests on
wealthdb income projection        # what the holdings are expected to pay, month by month
wealthdb yield coverage           # what the figures rest on, and what is missing
```

## Try it without a bank

A demo household shows every report and dashboard before a single
source is set up. It is invented from end to end. A generator writes a
family's banking, investing and spending, from mid-2023 to today, into
synthetic sources, and the ordinary `load` builds gold from them. The
demo is built from a checkout:

```sh
make demo                         # build the demo into ~/wealthdb-demo
make demo-web                     # its dashboards on http://127.0.0.1:3100/
make demo-mcp                     # its reports for an AI agent, on http://127.0.0.1:3400/mcp
make demo-roll                    # later: add the days since the last build
```

The demo keeps to its own directory, its own gold and its own
dashboard and MCP containers, so its data never mixes with a real
setup's. It shares the engine and dashboard images, which the demo
targets build from the checkout, as `make all` does. [demo/README.md](demo/README.md)
describes the household and how to query it from the command line.

## Documentation

- **[DESIGN.md](DESIGN.md)** — suite-wide pipeline,
  layer ownership, canonical model.
- **[wealthdb/docs/DESIGN.md](wealthdb/docs/DESIGN.md)** — the gold
  engine: schema, configuration, adapter contract, load semantics,
  every subcommand.
- **[RETURNS-NOTES.md](wealthdb/docs/RETURNS-NOTES.md)** — the returns
  method and its conventions; **[SPENDING.md](wealthdb/docs/SPENDING.md)**,
  **[INCOME.md](wealthdb/docs/INCOME.md)** and
  **[CASHFLOW.md](wealthdb/docs/CASHFLOW.md)** — the three readings of
  the enrichment engine; **[GAINS.md](wealthdb/docs/GAINS.md)** —
  realized and unrealized gains; **[EXPOSURE.md](wealthdb/docs/EXPOSURE.md)**
  — the look-through and its views; **[YIELD.md](wealthdb/docs/YIELD.md)**
  — what the holdings yield and their rate risk;
  **[LOTS.md](wealthdb/docs/LOTS.md)** —
  the lot engine that rebuilds a cost basis no provider states;
  **[TAXONOMY.md](wealthdb/docs/TAXONOMY.md)** —
  the `asset_class` × `vehicle` classification.
- **[NATIVE.md](wealthdb/docs/NATIVE.md)** — the engine, the
  dashboards and the MCP server as programs on the computer, in place
  of containers.
- **[AGENTS.md](AGENTS.md)** — agent ground rules shared across
  every component (security, PII, read-only access).
- **[SECURITY.md](SECURITY.md)** — where to report a security problem,
  and what counts as one.
- **[CONTRIBUTING.md](CONTRIBUTING.md)** — what a pull request needs:
  a sign-off on every commit, passing tests, no real data.
- **[skills/wealthdb-ro/SKILL.md](skills/wealthdb-ro/SKILL.md)** — a
  skill that teaches an AI agent which read-only reports to run.
- **[.claude/skills/wealthdb-pii-review/SKILL.md](.claude/skills/wealthdb-pii-review/SKILL.md)**
  — the privacy review a contributor's agent runs over a branch before
  it is pushed.
- **[NEW-COLLECTOR-PROMPT.md](NEW-COLLECTOR-PROMPT.md)** — the
  playbook for building a collector with a coding agent.
- **[collectors/README.md](collectors/README.md)**,
  **[wealthdb/README.md](wealthdb/README.md)**,
  **[web/README.md](web/README.md)**,
  **[mcp/README.md](mcp/README.md)** — usage of each part; the
  `DESIGN.md` beside each covers its internals.

## License

Released under the [MIT License](LICENSE).
Copyright (c) 2026 SmartPointer AG.
