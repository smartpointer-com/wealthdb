# wealthdb

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **The wealthdb suite handles fully privileged financial-account
> credentials. Read this disclaimer in full before configuring any
> credential anywhere in the suite.**

The `wealthdb` engine itself only reads the collectors' databases on
the computer, and it holds no credentials. The
[collectors](../collectors/) that feed it sign in to banks,
brokerages, and pension providers with your credentials and your
multi-factor confirmations. A collector that reads a website **poses
as a person in a web browser**. Its browser is set up so that the
site cannot tell the difference. A collector that uses a provider's
API holds **keys that can also make changes**. Either way, the session
has full rights. It is the same login a person uses to move money. No
provider offers a login that can only read. Nothing but the way the
code is written keeps the collectors to reading. If malicious code
were ever introduced into this repository, its dependency chain, or
the container images it runs, it could act on your accounts with your
full authority and cause **irreversible financial damage, up to the
total loss of the assets reachable from those credentials**.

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
own risk. See [LICENSE](../LICENSE) for the governing terms. This
software is not affiliated with, endorsed by, or sponsored by any
financial institution; nothing in this repository is financial,
legal, or tax advice.

## Overview

This is wealthdb's engine: the `wealthdb` command and its reports. It
reads the database that each [collector](../collectors/) writes, one
per source. It combines them into wealthdb's main database, one DuckDB
file in which every source has the same layout. Every report reads
that database:

- what was held, as of any date;
- time-weighted and money-weighted returns;
- realized and unrealized gains;
- exposure, with every fund looked through to what it holds;
- what the holdings yield;
- spending, income, and the household's cash flow statement.

The repo-root [README](../README.md) describes what each report
answers.

The same reports reach AI agents through an MCP server. The engine's
`mcp-serve` command is that server, and `wealthdb mcp` runs and manages
it ([../mcp/](../mcp/)). The optional Metabase dashboards live in
[../web/](../web/). The engine runs in one Docker image, with no Go to
install on the computer, or as a program on the computer
([docs/NATIVE.md](docs/NATIVE.md)).

## Commands

The commands fall into four groups, the same as in `wealthdb help`:

- **Reports** read the database and change nothing: `holdings`,
  `returns`, `gains`, `exposure`, `yield`, `transactions`, `spending`,
  `income`, `cashflow`, `status` and `snapshots`.
- **Set up and load** write to it:
  - `config` writes the config file, and `init` creates the database.
  - `load` reads a source's new data into the database, and `reset`
    removes a source's data from it. Each takes one source, or every
    source with `-a`.
  - `reload` resets the named sources and loads them again. Then it
    works out, once, the figures that depend on them, such as the
    lots, the exposure and the yield. `reload -a` builds a new
    database file from every source, then puts it in place of the old
    one.
  - `compact` rewrites the database file to reclaim unused space.
  - `lots rebuild` works out the lots from the trades, where a source
    states no cost basis. A lot is one batch of a holding that arrived
    together, such as one purchase, with its own cost and date. Every
    load does this too.
- **Enrich** asks the AI model that the config names:
  - `categorize` finds a category for each merchant and payer that no
    rule could place;
  - `resolve-symbols` fills in missing tickers;
  - `categorizations` and `resolutions` list the stored answers.
- **Other**:
  - `web` and `mcp` run the dashboards and the MCP server;
  - `collect` runs one collector;
  - `refresh` runs every collector, the loads and the dashboards'
    refresh;
  - `mcp-serve` is the MCP server itself;
  - `version` prints the version.

Every report prints a table, CSV or JSON. Money is shown in the
configured currency or in another one, at the exchange rates of each
day. A report can hide amounts and account numbers, for a screen others
may see. `wealthdb help <command>` gives a command's views and flags.

The engine reads every source that has a collector: Swiss, Austrian and
US banks and brokerages, pension providers, crypto, private markets,
and reference data (exchange rates, yield curves, what funds hold).
[`../collectors/README.md`](../collectors/README.md) lists the sources.

Each account has three labels:

- a kind, such as brokerage, cash or mortgage;
- a tax wrapper, such as an IRA or a pillar 3a account;
- a management style, which says who places the trades.

A source's own data sets what it can, and the config sets the rest
([docs/DESIGN.md §13.8](docs/DESIGN.md)).

## Quickstart

These steps build the engine from a checkout, to run in a container.
Docker is all it needs, and no Go has to be installed on the computer.
An install with Homebrew or apt needs neither `make` line
([INSTALL.md](../INSTALL.md)). [docs/NATIVE.md](docs/NATIVE.md)
describes the engine as a program on the computer. From the repo root:

```sh
make build-wealthdb                    # build the engine image (~2 min the first time)
make install                           # put wealthdb on PATH (~/.local/bin)
wealthdb config                        # the setup: currency, banks and brokers, servers
wealthdb refresh                       # collect every source and load it; later, fetch what is new
wealthdb load -a                       # load what the collectors hold, without collecting
wealthdb holdings positions            # every position, in the default currency
wealthdb holdings positions -x CHF     # the same, in CHF
wealthdb holdings positions -f csv     # CSV for scripting
wealthdb returns accounts 2025         # each account's time-weighted return in 2025, by quarter
wealthdb returns global --method both  # time- and money-weighted return of the whole, since the data begins
wealthdb returns bridge 2025           # why net worth moved in 2025, by quarter
wealthdb returns private               # each private holding: paid in, distributed, NAV, TVPI, IRR
wealthdb gains summary 2025            # realized and unrealized gains in 2025, by month
wealthdb gains check 2025              # the rebuilt cost basis against what the statements say
wealthdb exposure sectors              # sector weights, every fund looked through
wealthdb exposure coverage             # what the exposure figures rest on
wealthdb status -v                     # how current each source is
wealthdb status --marks 2025           # how recent the prices were at each month end
```

`wealthdb config` asks for:

1. the default output currency (`-x` overrides it per query);
2. the banks and brokers to read, picked by number from a list;
3. whether the dashboards and the MCP server are on.

Each answer is saved in the config file at once. `wealthdb refresh`
then collects the data of each bank and broker picked. wealthdb looks
for the config file in this order:

1. the file that `-c <path>` names;
2. `$WEALTHDB_CONFIG`;
3. `${XDG_CONFIG_HOME:-~/.config}/wealthdb.cfg`.

Once every step has an answer, `wealthdb config` shows a menu of the
config's sections. The menu also sets the AI model, the reports'
options and the ledger files, which hold records kept by hand, such as
a category pinned to one transaction. The menu lists the other settings
too, with their docs. Those are edited in the file. After an edit by
hand, check the file:

```
wealthdb config validate                         # is the config valid?
wealthdb -c ~/experiments/test.cfg config validate  # another file
```

A config other than the default file is a setup of its own, kept in
the config's folder. The example above reads and writes its data in
`~/experiments`, and its servers have names of their own
([docs/DESIGN.md §4.2](docs/DESIGN.md#a-setup-of-its-own)).

[docs/DESIGN.md §5](docs/DESIGN.md) describes every setting, and §4.9
the setup.

## Where the data goes

wealthdb's main database and each collector's own database live under
one folder, the data root:

- for the default config, `$WEALTHDB_DATA_ROOT` when it is set, else
  `${XDG_DATA_HOME:-~/.local/share}/wealthdb`;
- for any other config, the config's folder.

The engine reads the collectors' databases and never writes to them.
Reports print to standard output.

`wealthdb config` points each source at its collector's own folder in
the data root. A collector moved elsewhere with its `<PREFIX>_DATA_DIR`
variable needs its entry in the config edited by hand. The setup itself
names only files in the data root, because the container engine can
read no others.

With the container engine on a Mac, Docker runs in a virtual machine
that sees only the folders it shares. Colima shares only the home
folder, so the config and the data root belong there, or in a folder
listed under `mounts:` in `~/.colima/default/colima.yaml`. The engine
refuses to run on a folder Docker does not share, and says which one.

## Build and run

From the repo root, the `Makefile` builds and tests the engine
(`make build-wealthdb`, `make test-wealthdb`). Underneath, this folder
has wrapper scripts of its own.

With the container engine, all commands run inside a single Docker
image. The wrapper mounts the config file and the data root at the
same paths inside the container, so paths in the config mean the same
on both sides.

```sh
./wealthdb build               # build the engine image (wealthdb:latest, or the checkout's tag)
./wealthdb <subcommand> ...    # run wealthdb in the container
./wealthdb-test ./...          # run `go test` inside the container
./wealthdb-go mod tidy         # any `go` subcommand, same toolchain
```

[docs/DESIGN.md §12](docs/DESIGN.md) describes the container model
and the read-only sharing pattern.

The code that reads each source, its adapter, lives in
[`internal/silver/`](internal/silver/). An adapter ships for every
collected source.

## Documentation

- **[docs/DESIGN.md](docs/DESIGN.md)** — the engine in full: how it is
  built, its database layout, its commands, the contract every adapter
  meets, how loading works, how to query it, and where the code lives.
- **[docs/NATIVE.md](docs/NATIVE.md)** — the engine, the dashboards
  and the MCP server as programs on the computer, in place of
  containers.
- **[docs/RETURNS-NOTES.md](docs/RETURNS-NOTES.md)** — how
  time-weighted and money-weighted returns are computed, and why.
- **[docs/GAINS.md](docs/GAINS.md)** — realized and unrealized gains:
  what each figure is, and the quality flags.
- **[docs/EXPOSURE.md](docs/EXPOSURE.md)** — exposure: the
  look-through, the views and the quality flags.
- **[docs/YIELD.md](docs/YIELD.md)** — yield: what each holding earns,
  its duration and rate risk, and the views.
- **[docs/LOTS.md](docs/LOTS.md)** — how a cost basis that no source
  states is rebuilt from the trades, and how far to trust it.
- **[docs/SPENDING.md](docs/SPENDING.md)**,
  **[docs/INCOME.md](docs/INCOME.md)**,
  **[docs/CASHFLOW.md](docs/CASHFLOW.md)** — how a transaction gets its
  category, its payer, and its place in the cash flow statement.
- **[docs/TAXONOMY.md](docs/TAXONOMY.md)** — how each holding is
  classified: by what it is invested in (`asset_class`) and by how it
  is held (`vehicle`).
- **[docs/adapters/](docs/adapters/)** — how the engine reads each
  source, one file for each adapter that needs one.
