# wealthdb

wealthdb puts all of a household's money in one picture. It collects
holdings, transactions and documents from banks, brokerages, pension
providers and private-market platforms. A small program for each
provider, called a collector, does the downloading. wealthdb combines
everything into one database on the computer, and answers questions
like these:

- What was held, in every account, on any date?
- What is really owned, with every fund opened up to what it holds?
- What do the holdings earn, and how does their value move with
  interest rates?
- What did each account, each portfolio and everything together return?
- What came in and what went out, by kind and by category?
- Where did the cash go? This is a cash flow statement, with the moves
  between the household's own accounts taken out.

The answers come from one command, `wealthdb`, and from an optional set
of dashboards in the web browser.
[wealthdb.smartpointer.com](https://wealthdb.smartpointer.com) shows the
dashboards with invented data.

The data stays on the computer. The collectors fetch it from each
provider, and no service sits in between. Nothing goes to SmartPointer
AG, which publishes wealthdb. Beyond that, a few parts send something
off the computer.
[What leaves the computer](#what-leaves-the-computer) lists each one
and what it sends.

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **The wealthdb suite handles fully privileged financial-account
> credentials. Read this disclaimer in full before configuring any
> credential anywhere in the suite.**

The [collectors](collectors/) sign in to banks, brokerages, and
pension providers with your credentials and your multi-factor
confirmations. A collector that reads a website **poses as a person
in a web browser**. Its browser is set up so that the site cannot
tell the difference. A collector that uses a provider's API holds
**keys that can also make changes**. Either way, the session has full
rights. It is the same login a person uses to move money. No provider
offers a login that can only read. Nothing but the way the code is
written keeps the collectors to reading.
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
across every account it collects. It answers the questions a household
asks about that money.

**Net worth and allocation, as of any day.** What is held, where, and
what it is worth, in one currency at that day's exchange rates.
Holdings are grouped by what they are invested in and by how they are
held. So the answer can be "a third listed equity, a fifth real estate,
a tenth of it inside retirement plans" rather than a list of tickers.

**Investment performance.** The return of each account, each portfolio,
each provider and everything together, over any period. wealthdb shows
two kinds of return:

- the time-weighted return, which measures how the investments did,
  whatever money was added or taken out along the way;
- the money-weighted return, which measures what the money actually
  invested earned, counting when it went in and when it came out.

Money moved between the household's own accounts does not count as a
gain or a loss. Every figure carries its own caveats.

The `returns bridge` report says why net worth changed. It splits the
change into what was saved, what was gained, and what simply joined or
left the tracked accounts.

A benchmark can stand beside the returns, the allocation, the exposure
and the yield. A benchmark is a plain mix of public funds to compare
against.

Realized gains (on what was sold) and unrealized gains (on what is
still held) come from the cost basis and the tax lots that the
providers state. The cost basis is what was paid for a holding. A tax
lot is one batch of it that arrived together, such as one purchase,
with its own cost and date. A crypto
exchange or an old brokerage statement often states neither. Then
wealthdb rebuilds them from the trades. By default it counts the oldest
purchase as sold first ("first in, first out"). Every rebuilt figure
says that it is rebuilt.

**Exposure.** What is really owned. wealthdb opens up every fund to the
stocks and bonds it holds, and adds them to what is held directly. This
is called look-through. The result is broken down by asset class,
sector, company size, country, currency, credit quality, maturity and
issuer. It also shows where each holding legally sits. The data on what
each fund holds comes from public sources, which the `refdata`
collector reads. Where no source describes a fund, the config can name
a similar fund to use in its place. Every gap is listed.

**Yield.** What the holdings earn, and how their value moves with
interest rates. Each holding gets its yields. Each bond, fund and
deposit also gets its duration and its rate sensitivity. Both say how
much its value falls when interest rates rise. Each cash balance is set
beside its currency's benchmark rate, the risk-free rate of that
currency. The public yield curves come from the `fred` and `curves`
collectors.

**Income and spending.** What came in, such as wages, interest,
dividends and rent. What went out, grouped by category, across all
cards and accounts. And what the holdings are expected to pay. The
household's own transfers are left out, so a move from checking to
savings never looks like spending.

**Cash flow.** A cash flow statement for the household. It shows what
came in, what went out, what was invested or sold, what went into or
came out of retirement plans and trusts, and what was left. It comes as
a table, and as a Sankey diagram, a picture of the money flowing from
where it came from to where it went.

A few of the questions it answers, and the commands behind them:

```sh
wealthdb holdings global -d 2024-12-31 -x CHF        # net worth at the end of 2024, in CHF
wealthdb returns portfolios 2025                     # how each portfolio did in 2025
wealthdb returns global --benchmark "Global 60/40"   # the whole against a plain 60/40 mix
wealthdb returns bridge 2025 --period annual         # why net worth moved: saved, joined or left, gained
wealthdb gains realized 2025                         # every lot sold in 2025, with its gain
wealthdb exposure countries                          # where the money is, every fund looked through
wealthdb yield global -x CHF                         # what the holdings yield, by currency
wealthdb spending categories 2025 --period annual    # 2025's spending by category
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
- AI agents, through MCP, the standard way for an agent to call tools
  (`wealthdb mcp`).

A privacy mode hides amounts and account numbers, for a screen others
may see. On the command line, `-p` hides them. Most dashboards have a
twin that shows percentages in place of amounts. What is held still
shows.

`wealthdb help` lists every command, and `wealthdb help <command>` its
views and flags. The topic documents under
[Documentation](#documentation) cover each feature in depth.

## What leaves the computer

All data stays on the computer, and no service sits in between. These
are the exceptions:

- A login linked through [Plaid](collectors/plaid/). Plaid reads that
  institution and keeps a copy of its data. Its sign-in page asks to
  share data with "wealthdb on your computer". That is your own
  installation, through your own Plaid account.
- The AI model that `wealthdb categorize` and `wealthdb resolve-symbols`
  ask. `categorize` sorts merchants and payers into categories.
  `resolve-symbols` looks for the ticker of a security that has none.
  When the model runs anywhere but on this computer, it receives what
  it is asked about:
  - from `categorize`, the names of merchants and payers, each with a
    count of its transactions. A setting can add the statement lines
    behind them. A wider one adds each transaction's date, amount,
    currency and kind of account.
  - from `resolve-symbols`, each security that has no ticker: its
    name, its identifier, its currency and the id of the source that
    holds it. A transaction line that names no security is sent as the
    source wrote it, and it can hold a date or an amount.

  Both also send examples that are already answered: merchants and
  payers with their category, and securities with their ticker
  ([SPENDING.md §5](wealthdb/docs/SPENDING.md#5-what-leaves-the-machine)).
- The [`refdata`](collectors/refdata/) collector. It asks public
  sources about each fund and security held, by its identifier. They
  see which securities are asked about. Each source also sees who
  asks. The SEC sees the contact address in the collector's settings.
  FINRA sees the API client that the collector signs in with. No
  amount, account or bank is sent.
- The prices of the [`cointracking`](collectors/cointracking/)
  collector. Each load asks Binance for the price of each coin held,
  by its symbol, for the days it was held. It also asks Frankfurter, a
  service that serves the European Central Bank's exchange rates, about
  the currencies it holds or quotes prices in. No amount is sent.
  `wealthdb collect cointracking load --no-fetch-prices` asks neither.
- What an installed copy fetches. A Homebrew or Debian install fetches
  each part the first time it runs:
  - the image of each collector that runs in a container, from
    GitHub's registry, ghcr.io;
  - the Python packages of a few collectors, from PyPI;
  - the dashboards' program, from Metabase, and its database driver,
    from GitHub.

  Each of them sees what is fetched, and so which collectors and
  servers are in use. No account data is sent. The dashboards send
  no usage statistics and do not check for updates.
- An AI agent that reads the reports. What it reads goes to wherever
  its model runs. The MCP server's privacy address and the `-p` flag
  of the command line keep amounts and account numbers out of it
  ([Use with AI agents](#use-with-ai-agents)).

The collectors of public rates (`ecb`, `fred` and `curves`) ask for the
same rate series, whatever is held.

None of these sends anything to SmartPointer AG, which publishes
wealthdb. wealthdb has no cloud service.

## Use with AI agents

The same reports are safe to show an AI agent. An agent is genuinely
useful when it can answer questions about the whole financial picture.
It is genuinely dangerous when the way to get there is to hand it a
banking login. Such a login can do everything a person can, including
moving money. An agent does not always act the same way twice, and text
it reads can trick it. Damage done with such a login cannot be undone.
wealthdb keeps the agent and the login apart:

1. **Only code that can be reviewed handles credentials.**
   The collectors are fixed scripts that do the same thing on every
   run, and anyone can check them line by line. A person signs in and
   answers each MFA challenge, the extra code or approval a bank asks
   for. A nightly run reuses a session or a trusted device that a
   person set up, and stops where the bank asks for more. No agent
   drives a banking session in normal use, and no agent ever sees a
   credential. A login linked through Plaid is handled by Plaid's
   code instead. Its sign-in starts on a page Plaid hosts, and Plaid
   holds the access to the institution. The collector keeps Plaid's
   keys and one token per login. A token reads data and cannot pay.
2. **The collectors only read.** They open pages, filter and export,
   and nothing more. Apart from the sign-in and the request for an
   export, no code submits a form, places an order or changes a
   setting. No command-line flag can turn such an action on.
3. **The data lands on the computer.** Everything is read into
   databases on the computer, and combined into one database that the
   reports query. Nothing is sent to an outside service, except what
   [What leaves the computer](#what-leaves-the-computer) lists.
4. **Agents can only read.** The MCP server
   (`wealthdb mcp`, [mcp/README.md](mcp/README.md)) offers the
   reports to an agent as tools. None of its tools writes, and it opens
   the database read-only, for one call at a time. When it runs in a
   container, the container can only read the data too. An agent with
   a shell can run the command line instead, with `--read-only`.
   [skills/wealthdb-ro/SKILL.md](skills/wealthdb-ro/SKILL.md) teaches
   an agent which commands to run. Either way, an agent only runs
   read-only queries, on the computer, over the combined data.

So an agent runs the same reports a person does, through the MCP server
or `wealthdb --read-only`. The server's privacy address
(`/mcp/privacy`), or `-p` on the command line, keeps amounts and
account numbers out of what the agent sees. No agent is ever given
write access to the financial data, let alone the banking credentials
that produced it.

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
  the [client web](collectors/schwab-web/)), [Fidelity](collectors/fidelity-web/),
  [Trump Account](collectors/trumpaccount/) (530A accounts for minors).
- **Pensions** — [VIAC](collectors/viac/) (pillar 3a),
  [Relevate](collectors/relevate/) (pillar 2 vested benefits).
- **Crypto** — [CoinTracking](collectors/cointracking/).
- **Aggregators** — [Plaid](collectors/plaid/) reaches the banks,
  brokers and card issuers it covers, one linked login at a time.
- **Private markets** — [AngelList](collectors/angellist/),
  [Carta](collectors/carta/), [EquityZen](collectors/equityzen/).
- **Archives and reference**
  - [SVB](collectors/svb/) statement archives, read from saved files
    with no sign-in;
  - [`manual`](collectors/manual/) for holdings with no portal, such as
    property, private loans and escrow claims;
  - [ECB](collectors/ecb/) exchange rates, with no key;
  - [FRED](collectors/fred/) for historic exchange rates and the US
    Treasury yield curve;
  - [`curves`](collectors/curves/) for the euro and franc government
    yield curves;
  - [`refdata`](collectors/refdata/) for what each fund holds and states
    about itself, what each company reports, and the distributions each
    fund and share pays.
- **Testing** — the [practice bank](collectors/practice/), a stand-in
  bank with invented data, to try wealthdb without a real bank. It uses
  no network and needs no account.

## Adding a data source

wealthdb is built to grow. Adding a bank, brokerage or pension provider
means writing one collector and its adapter. The rest of wealthdb stays
as it is.

- Every collector is a program of its own, with the same four verbs:
  `login`, `download`, `load` and `prune`. It keeps its raw downloads
  and its own SQLite database, laid out the way the source lays out its
  data. It never touches wealthdb's main database.
- The engine reads each collector's database through an adapter. An
  adapter is one Go package. It implements one interface, and turns the
  source's records into the records every source shares. An adapter
  never sees how the main database is laid out.
- The shared [`collectorkit`](shared/collectorkit/) library supplies
  the common parts: the command line, credential files, browser
  sessions and two-factor prompts, the handling of raw downloads and
  collector databases, and statement parsers. A new collector adds
  only what is specific to its source.

[NEW-COLLECTOR-PROMPT.md](NEW-COLLECTOR-PROMPT.md) is the playbook
for building a collector with an AI coding agent. It holds:

- a prompt to start the agent with;
- a build plan in phases;
- the steps for the person who runs the live banking sessions;
- a review checklist;
- the lessons learned from the existing collectors.

Almost every collector in this repository was built that way. The
agent never sees a credential. The person answers the login and
two-factor prompts.

## How it is built

wealthdb keeps its data in three layers. The design documents call
them bronze, silver and gold:

- **Bronze** is the raw downloads: the files as each provider sent
  them.
- **Silver** is a collector's own database, one per source. It holds
  what the collector read from its raw files, laid out the way the
  source lays it out.
- **Gold** is wealthdb's main database. It holds every source in one
  common layout, and every report reads it.

Four parts, and a demo, in one repository:

| Part | What it is | Runs as |
| --- | --- | --- |
| [`collectors/`](collectors/) | One program per source. Each signs in, downloads the raw files (bronze) and reads them into a SQLite database of its own (silver). | Docker, or a Python venv |
| [`wealthdb/`](wealthdb/) | The engine. It reads every silver database into gold, one DuckDB database in one common layout, and serves the reports. | Go, in Docker or as a program |
| [`web/`](web/) | The optional dashboards: Metabase, over a read-only copy of gold. | Docker, or a Java program |
| [`mcp/`](mcp/) | The optional MCP server. It offers the reports to AI agents as tools, and reads the live gold database without writing to it. | the engine, in Docker or as a program |
| [`demo/`](demo/) | An invented household, written as made-up silver databases, for trying wealthdb without a bank. | Python, with its standard library only |

```
collectors/<source>/         wealthdb/
  download  → bronze            load  ─┐
  load      → silver  ────────────────┼─→ gold (DuckDB)  →  wealthdb holdings | returns | gains | exposure
  (one SQLite per source)             │                     wealthdb yield | spending | income | cashflow
                                      │                     wealthdb transactions
                                      │                     wealthdb web  (Metabase, over a snapshot)
                                      │                     wealthdb mcp  (AI agents, read-only)
```

Sources meet only in gold. A collector never reads another collector's
data and never touches gold. The engine reads silver and never writes
to it.

Every part has a `README.md` that says how to use it. Most parts also
have:

- a `DESIGN.md`, which says how the part works inside (the engine's
  is under `wealthdb/docs/`);
- an `AGENTS.md`, with the rules for coding agents.

[DESIGN.md](DESIGN.md) describes the bronze → silver → gold model in
full.

## Getting started

There are three ways to install wealthdb. Each one gives the same
command, `wealthdb`.

**On a Mac with Apple silicon**, with [Homebrew](https://brew.sh):

```sh
brew install smartpointer-com/tap/wealthdb
```

**On Ubuntu 22.04, 24.04 or 26.04 (x86-64)**, with apt and wealthdb's
apt repository:

```sh
sudo wget -qO /etc/apt/sources.list.d/wealthdb.sources \
    https://apt.smartpointer.com/wealthdb.sources
sudo apt update && sudo apt install wealthdb
```

**From a checkout**, to develop or to run the newest code:

```sh
git clone https://github.com/smartpointer-com/wealthdb.git && cd wealthdb
make all && make install
```

[INSTALL.md](INSTALL.md) says what each way needs, what is verified,
where the data goes, and how to upgrade or remove it.

Then, whichever way it was installed:

```sh
wealthdb config                   # pick the currency and the banks; each answer is saved at once
wealthdb refresh                  # collect them, and later fetch what is new
wealthdb holdings accounts        # each account and what it is worth
wealthdb help                     # every other report
```

`wealthdb refresh` is the one command to remember. It works out what is
left to do, asks for the sign-ins it needs, loads the data and shows the
accounts. Stop it at any time and run it again: it goes on from there.
Once every bank has data, it fetches what is new and refreshes the
dashboards. Credentials go in `~/.secrets/<source>.env`, and the data
lands under `~/.local/share/wealthdb`.

To try this without a real bank, pick the practice bank at the end of
the setup's list ([INSTALL.md](INSTALL.md#the-first-run)).

The yield report and the income projection need no setup of their own.
Two things add to them:

- The `curves` collector brings the yield curves of the euro and the
  franc, which serve as their benchmarks. The setup adds it when you
  need it.
- A `yield` block in the config adds the dollar's curve and the rates
  of tax withheld on income
  ([wealthdb/docs/YIELD.md](wealthdb/docs/YIELD.md) §8).

Each row's `quality` column says what its figures are based on, such as
a rate a source states or a yield computed from the price. The
`coverage` view lists what is missing and what would fill it:

```sh
wealthdb yield global             # what the holdings yield, by currency, and what each yield rests on
wealthdb income projection        # what the holdings are expected to pay, month by month
wealthdb yield coverage           # what the figures rest on, and what is missing
```

## Try it without a bank

A demo household shows every report and dashboard before any bank is
set up. It is invented from end to end. A program makes up a family's
banking, investing and spending, from mid-2023 to today, and wealthdb
loads it the same way it loads a real bank's data. The demo is built
from a checkout:

```sh
make demo                         # build the demo into ~/wealthdb-demo
make demo-web                     # its dashboards on http://127.0.0.1:3100/
make demo-mcp                     # its reports for an AI agent, on http://127.0.0.1:3400/mcp
make demo-roll                    # later: add the days since the last build
```

The demo has its own folder, its own database, and its own dashboard
and MCP containers, so its data never mixes with a real setup's. It
uses the same engine and dashboard images as a real setup. The demo's
`make` targets build them from the checkout, as `make all` does.
[demo/README.md](demo/README.md) describes the household and how to
query it from the command line.

## Documentation

- **[INSTALL.md](INSTALL.md)** — the three ways to install, the
  first run, upgrading and removing.
- **[DESIGN.md](DESIGN.md)** — how data moves from the banks to the
  reports, which part owns which layer, and the data model every
  source shares.
- **[wealthdb/docs/DESIGN.md](wealthdb/docs/DESIGN.md)** — the engine
  in full: its database, its configuration, how it reads and loads each
  source, and every command.
- **[RETURNS-NOTES.md](wealthdb/docs/RETURNS-NOTES.md)** — how returns
  are computed, and the conventions behind them.
- **[SPENDING.md](wealthdb/docs/SPENDING.md)**,
  **[INCOME.md](wealthdb/docs/INCOME.md)** and
  **[CASHFLOW.md](wealthdb/docs/CASHFLOW.md)** — how each transaction
  gets its spending category, its kind of income, and its place in the
  cash flow statement.
- **[GAINS.md](wealthdb/docs/GAINS.md)** — realized and unrealized
  gains.
- **[EXPOSURE.md](wealthdb/docs/EXPOSURE.md)** — the look-through,
  every fund opened up to what it holds, and the views that show it.
- **[YIELD.md](wealthdb/docs/YIELD.md)** — what the holdings yield and
  their interest rate risk.
- **[LOTS.md](wealthdb/docs/LOTS.md)** — how a cost basis that no
  provider states is rebuilt from the trades.
- **[TAXONOMY.md](wealthdb/docs/TAXONOMY.md)** — how each holding is
  classified: by what it is invested in (`asset_class`) and by how it
  is held (`vehicle`).
- **[NATIVE.md](wealthdb/docs/NATIVE.md)** — the engine, the
  dashboards and the MCP server as programs on the computer, in place
  of containers.
- **[AGENTS.md](AGENTS.md)** — the ground rules for coding agents,
  shared across every part: security, privacy, read-only access.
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
  **[mcp/README.md](mcp/README.md)** — how to use each part. The
  `DESIGN.md` beside each says how it works inside.

## License

Released under the [MIT License](LICENSE).
Copyright (c) 2026 SmartPointer AG.
