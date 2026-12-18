# Demo household

An invented household that shows every wealthdb report and dashboard.
Two adults and two children have bank accounts, cards, a mortgage,
investments, retirement plans, a private fund, crypto and a house. A
program invents their money day by day, from mid-2023 to the as-of
date.

The program writes each source as a database of its own kind,
`synthetic`. The ordinary `wealthdb init` and `wealthdb load -a` then
build wealthdb's main database from them, as they do from a real
bank's. So everything the load works out runs for real on the demo:

- spending and income are categorized;
- transfers between the family's own accounts are matched;
- the cash flow statement keeps everyday money apart from retirement,
  education and health savings;
- returns are computed.

Nothing in it comes from real data. Every person, institution,
merchant, company, fund and ticker is invented. No name belongs to a
real business, as far as web searches and public registries show. An
ISIN is a security's international identification number. No ISIN in
the demo ends in its check digit, so none can be a real security's.
The two coins keep their real tickers, because they name an asset class
rather than a holding.

## Try it

The demo is built from a checkout:

```sh
make demo                 # build the demo household into the demo folder
make demo-web             # dashboards on http://127.0.0.1:3100/
make demo-roll            # later: add the days since the last build, load only those
make demo-web-stop        # stop the demo's dashboards
make demo-mcp             # MCP on http://127.0.0.1:3400/mcp; prints the token
make demo-mcp-stop        # stop the demo's MCP server
```

`make demo` takes these settings:

- `WEALTHDB_DEMO_ROOT=`, the demo folder (the demo root). By default it
  is the first line of the checkout's git-ignored `.demo-root` file,
  else `~/wealthdb-demo`.
- `AS_OF=YYYY-MM-DD`, the last day of the history. By default it is
  today, in UTC.
- `SEED=` and `FINDINGS=1` (below).

`make demo-roll` takes the same folder and seed as the build it adds
to.

The dashboards' admin password is in `web/admin-password.txt` in the
demo folder, and the MCP server's token in `mcp/token`. The demo uses
the same engine and dashboard images as a real setup. Its make targets
build them from the checkout, as `make all` does.

Its containers take their name from the last part of the demo folder's
path: `wealthdb-metabase-demo` and `wealthdb-mcp-demo` for
`~/wealthdb-demo`, `wealthdb-metabase-other-demo` for
`~/wealthdb-other-demo`. Demo folders whose last parts differ get
their own containers. Every demo serves on the same ports, so one runs
at a time.

To run the reports on the demo, point wealthdb's data folder and config
folder at the demo folder. The shell function below does that. Its web
settings point `demo web …` at the demo's own container, data folder
and secrets file, as the make targets do. `-r` opens the database
read-only.

```sh
demo() {
  WEALTHDB_DATA_ROOT=~/wealthdb-demo XDG_CONFIG_HOME=~/wealthdb-demo \
  WEALTHDB_CONFIG=~/wealthdb-demo/wealthdb.cfg \
  WEALTHDB_WEB_CONTAINER=wealthdb-metabase-demo \
  WEALTHDB_WEB_DATA_DIR=~/wealthdb-demo/web WEALTHDB_WEB_ENV_FILE=~/wealthdb-demo/web.env \
  wealthdb "$@"
}

demo -r status
demo -r status --marks 2025
demo -r holdings accounts
demo -r holdings positions -x CHF
demo -r returns sources --method both --period total
demo -r returns bridge 2025 --period quarterly
demo -r returns private
demo -r spending categories 2025 --period annual
demo -r spending fees 2025
demo -r income summary 2025 --period annual -C +withheld
demo -r cashflow sankey 2025
demo -r cashflow coverage 2025 --period quarterly
demo -r transactions 2026-05-18 2026-05-18
demo -r gains coverage 2025-07-01 today
demo -r exposure sectors
demo -r exposure funds -d 2024-03-31
demo -r exposure credit
demo -r yield global
demo -r yield cash
demo -r income projection -C +principal
```

## The household

Two adults, two children, a house with a mortgage and solar panels. One
earner is paid twice a month, the other monthly. Family abroad means a
multi-currency account for summer trips and some foreign holdings.
History starts on 2023-07-01 and runs to the as-of date.

| Source | Accounts | What it shows |
| --- | --- | --- |
| `brindlecove` | checking, savings, a term deposit, a rewards card, the home loan | payroll, bills, the card cycle, ATM cash, savings sweeps, a tiered savings rate, a term deposit that rolls every year, the mortgage split into interest and amortization |
| `quayvane` | joint brokerage, two Roth IRAs, a rollover IRA, a 529 plan | monthly buying, dividends with foreign withholding, a 2-for-1 split, a fund rename, tax-loss selling, bonds held directly, a ladder of discount notes, a money-market fund, retirement and education vehicles |
| `tamberlow` | two 401(k) plans, a health savings account | payroll contributions that never touch household cash, HSA reimbursements, a yearly fee inside a plan, which the spending report counts and the cash flow statement does not |
| `aubervane` | a discretionary mandate in one portfolio | four currencies, currency conversions, coupons, withholding, management fees |
| `emberwright` | a venture fund interest and an SPV, in one account | capital calls against a commitment, a distribution, quarterly NAV marks (valuations), each dated by the day it values (`valued_at`), with the manager's capital accounts, an SPV that exits in listed shares |
| `tessarite` | a crypto exchange account | staking income, a deposit from and a withdrawal to a wallet nothing tracks, and no stated cost basis (what was paid for a holding): wealthdb rebuilds it from the trades |
| `driftwren` | a multi-currency account in EUR and GBP | spending abroad, a yearly USD wire paired across currencies, interest on the euro balance |
| `homestead` | the family home | a holding known only by its value, from yearly appraisals, each dated by the day it values (`valued_at`), so the Mark age tile moves |
| `fx` | none | daily USD rates for EUR, GBP and CHF, and a US dollar yield curve |
| `refdata` | none | what the funds hold, every month-end, what the directly held stocks and bonds are, the bond funds' yields and rate risk, the money-market fund's filings, the companies' reported figures and two companies' dividend calendars |

One account is declared in the config rather than collected:
`kids-savings`, a children's savings account at a bank that no
collector reads. A monthly transfer goes to it. It is a move between
the family's own accounts, so it stays inside the household.

A tax lot is one batch of a holding that arrived on one day, with its
units and its cost. A buy adds one, and so do a deposit and shares paid
out in kind. Every holding counted in units keeps its tax lots: shares,
fund units, bonds, gold and coins. A private fund, the SPV and the home
are valued by marks and have none. A buy's lot is at its cost, with the
trading fee where there is one. A sale uses up the oldest lots first.
It writes one realized lot for each lot, or part of a lot, that it
uses up. A taxable account states its sales on a Form 1099-B, without
the gain. The `aubervane` mandate and the tax-advantaged accounts state
them on a statement, with the gain.

`tessarite` states neither a cost basis nor its lots, as many crypto
exchanges do not. The config's `lots` block tells wealthdb to rebuild
them. So every load rebuilds its cost basis and its realized sale from
the trades. `wealthdb gains coverage` shows this as
`rebuilt/fifo/unknown`. The coins deposited from the untracked wallet
have no known cost. `wealthdb gains summary --missing-basis zero`
counts that cost as 0.

The config records what no provider states. Some of it is in ledgers,
CSV files that the config names. The rules are in `wealthdb.cfg`
itself:

- The SPV's exit pays in shares, not cash. Two rows in the
  equity-transfer ledger record it: the SPV out of the venture account,
  the shares into the brokerage.
- Two payments have their category set by hand in the spending pins
  ledger (pinned).
- Three spending rules and one income rule in `wealthdb.cfg` give a
  category to rows the provider does not categorize.
- A row in the transfer-override ledger matches each yearly wire, sent
  in one currency and received in another, as a move between the
  family's own accounts.

The `refdata` source states what each fund holds at every month-end, as
the refdata collector's sources do. wealthdb uses it to look through
each fund to what it holds. The demo's funds cover each case this
look-through handles:

- The two target-date funds hold three of the other funds.
- The emerging-markets fund is swap-based: it holds a basket and lists
  the index it tracks.
- The international fund is a share class hedged to the US dollar.
- The dividend fund has a six-month gap, and its weights leave a
  remainder.
- The real-estate fund's lists of holdings start a year after it is
  first held.
- One stock carries a sector name that wealthdb does not know.
- A structured note has neither a list of holdings nor a row in the
  declarations ledger (below), so `wealthdb exposure coverage` lists it
  as `undeclared`.

Duration is how much a bond's price moves when interest rates move. The
bond fund's holdings state each bond's coupon, duration and yields,
priced off the `fx` source's yield curve. One bond floats, one is
inflation-linked and one is callable. The fund states its duration,
yields and credit quality every month-end, and its rate and
credit-spread risk every quarter-end. Every fund with a payout states
its distribution yield. The directly held US companies state their
quarterly and yearly figures, each about 40 days after its period
ends. Not every company pays a dividend, and one reports a loss.

The household holds what every view of `wealthdb yield` reads:

- The joint brokerage holds three bonds: a callable fixed-coupon bond
  above par, a zero and a floating note. The fx source's curve prices
  them.
- It holds a ladder of discount notes. Each one matures after 26 weeks.
  Its discount is booked as interest, and its face value buys the next
  note.
- Its cash earns a sweep rate, so a maturing note earns that rate once
  it lands in cash.
- Its money-market fund keeps a price of one dollar and pays the
  month's yield. The fund's filings state its seven-day yield and the
  maturity of its holdings.
- The rollover IRA holds a high-yield fund that publishes its page but
  not its holdings. The config's `yield.rating_funds` gives its credit,
  and its page gives its maturity bands. With no holdings to look
  through, `wealthdb exposure coverage` lists it and the money-market
  fund as `unmatched`.
- The savings balance states two tiers of rates, and the term deposit
  its rate and its end. Both follow the format of the UBS export.
- The euro bond prices off the dollar curve, at a spread below zero.
  The demo publishes no euro curve, so its euro holdings have no
  benchmark.
- A stock paid twice a year pays nothing in the first months of
  history. So its dividend there is the one its filings report.
- Two companies' filings state a dividend calendar: each dividend's
  record day and pay day, as the SEC's EDGAR filings do. One calendar
  states every payment. wealthdb works out each ex-dividend day from
  the record day, and counts the shares held as that day began. The
  other calendar stops early. For its later payments, wealthdb takes
  the record day from the pattern of the issuer's earlier dividends.
  `wealthdb yield coverage` counts both in its `record_day` section.

The 529 plan's portfolio states no holdings of its own. The config
names a target-date fund to stand in for it, as its proxy. The
declarations ledger is a file where the config states what no source
knows. Its rows:

- The home and its loan are in the US, in US dollars.
- The SPV is a US industrial company, in US dollars.
- The private fund declares a split from its offering document: three
  regions, two currencies, and two asset classes, private equity and
  infrastructure. `wealthdb exposure classes` shows the fund in both
  classes. It declares its legal situs too, Luxembourg, which
  `wealthdb exposure situs` shows.
- The rates on the euro balance and on the brokerage's cash, which no
  source states.
- A German company's dividend, as its annual meeting resolves it each
  year.
- The terms and ratings that the demo's input files hold. The generator
  writes each one as the household takes the holding on: the loan's
  terms, two bonds' ratings, the floating note's coupon kind, the
  callable bond's call date, and each discount note's terms.

## Benchmarks

A benchmark is a plain fund mix that the reports set beside the
household's own returns. The config redefines the built-in benchmarks
over three invented funds, so no real fund enters the demo. Each
fund's quarterly filing states the total return of each of its three
months. The returns come from the fund's `benchmark` drift and
volatility in the catalog, and depend on the month alone. So a month
reads the same in any build. The months stop at the last quarter's end,
so the newest months are missing, as they are in real filings.

```sh
demo -r returns global --benchmark "Global 60/40" --period annual
```

## How it is built

`demo/generate.py` reads `demo/household.json` (the household's accounts,
amounts, schedules, dated events), `demo/catalog/` (merchants,
instruments, payers, the funds' holdings and sizes, and the bonds' and
companies' terms) and the `synthetic` kind's schema file in the engine's
source tree. It reads nothing else: no environment, no real config, no
network. The code is in `demo/demohouse/`:

| Module | Does |
| --- | --- |
| `spec.py` | loads the spec and the catalog, and hashes them and the generator's code |
| `keyed.py` | randomness keyed by (seed, stream, the draw's own keys), so adding days never changes an earlier day |
| `market.py` | four price factors (stocks, bonds, gold, crypto), instrument prices, exchange rates |
| `rates.py` | the US dollar yield curve, from the calendar and the seed |
| `bonds.py` | a bond's price, yield and duration off the curve, and its coupon dates |
| `book.py` | the ledger: every balance is the running sum of its transactions, and every holding the sum of its lots |
| `household.py` | the day-by-day simulation |
| `reference.py` | the funds' month-end compositions, the bond funds' and the money-market fund's figures, the securities' facts and the dividend calendars, from `catalog/funds.json` and the instruments |
| `filings.py` | the companies' reported figures, each written once it is filed |
| `silver.py` | writes a full build, or appends the new days to an earlier one |
| `config.py` | renders `wealthdb.cfg`, the ledger CSVs and the declarations ledger |
| `dates.py`, `money.py` | the calendar and timestamps, and Decimal rounding and formats |

The demo folder then holds:

- `silver/<source>.db`, each source's database;
- `wealthdb.cfg`, with every path in it relative to the folder;
- `overrides/`, the ledger CSVs and the declarations ledger;
- wealthdb's main database file (the gold file);
- a `.wealthdb-demo` marker.

The generator writes only into a folder that is new, empty or marked.
The web and MCP targets run only against a marked folder.

A full build also removes the folder's main database file. Each run
carries a change number, and a load reads only the runs whose number is
above the last one it read. A run's change number is its as-of date. So
a rebuild at the same as-of date carries a number the old database
already read, and the old database would skip it. A rebuild at an
earlier as-of date would look like the source data going backwards.

**Determinism.** Two builds with the same inputs, seed and as-of date
are byte-identical. The default seed is `harlow-19`, whose market looks
ordinary: no crash, no boom, no instrument below half its starting
value.

**Appending.** `--append` replays the whole history in memory and adds
only the rows dated after the as-of date the files already reached. A
company's reported figure is added on the day it is filed, not the day
its period ends. A dividend is added on the day it is declared, before
it is paid. Each append records a run that covers the new days, and a
load reads only the runs since the last load. A `refdata` run that
adds a filed figure reaches back to the end of its period. The load
then reads that source's rows of those days again, unchanged. So
`make demo-roll` loads the new days and changes nothing older, and the
result matches a fresh build at the same date in every report.

An append refuses an earlier as-of date. It also refuses when any of
these differ from the ones that wrote the files: the generator, the
spec, the catalog, the seed or the findings switch. A full build is the
way past that.

## The findings switch

`FINDINGS=1` (or `--with-findings`) adds four flaws, so the reports and
dashboards that find problems have something to show:

- about 2% of card purchases are from merchants no provider files, so
  the uncategorized share is not zero;
- one transfer goes to a brokerage the config does not declare, so one
  row sits in `Unpaired transfers`;
- one month is missing from the multi-currency account's statements,
  so coverage shows a gap;
- the venture account's snapshots stop 45 days before the as-of date,
  so Data Freshness shows a stale source.

A findings build is a one-off picture: it cannot be appended to.

## Checks

- `make test-demo` runs the generator's tests. They cover determinism,
  the append contract, the ledger and calendar rules, and the bond
  arithmetic. They check every value against the lists of values the
  engine knows (read from its Go source). Then the tests load the
  household's first months through the engine image, in a scratch
  folder under the cache folder. They also build and load the whole
  history to today, because the income projection starts from today's
  holdings. That case takes the longest. What it expects follows the
  catalog's maturities on the day it runs.
- `demo/check_dashboards.py` runs every card of every dashboard of a
  running demo Metabase through its API. It covers each time window,
  each source, every currency the Currency picker offers, and the
  investing grain, section, start year, as-of, missing cost basis, asset
  class and tax wrapper pickers. It also varies each of the projection's
  pickers on its own; the script's docstring lists them. It also fails
  a tile whose click opens a dashboard that is not there, passes a
  picker either side does not carry, or passes a column the card does
  not return. A click whose card has not run yet has no stored columns,
  so the script counts it as not checked. It uses a temporary API key,
  so no filter values stay behind on the admin account. Its defaults
  are the demo's port and the demo folder `make demo` uses. Another
  folder needs `--password-file`. `--save-rows FILE` keeps every tile's
  rows, and `--compare FILE` lists the rows that differ from that file.
- `demo/disjoint.py --demo <gold> --live <gold>` lists every
  identifying value that a demo database shares with another wealthdb
  database: ids, names, symbols, keys, descriptions, the ledger's notes,
  (date, amount) pairs and bonds' (maturity, coupon) pairs. The script's
  docstring lists every field it compares. A table that one database
  lacks is reported and skipped. It prints counts and values only, at
  most N values per field with `--show N`. It needs the `duckdb`
  command-line tool on PATH.
