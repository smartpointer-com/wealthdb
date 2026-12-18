# cointracking

## ⚠️ Security & liability disclaimer

> [!WARNING]
> **This collector impersonates a human browser user and holds fully
> privileged financial-account credentials. Read this disclaimer in full
> before configuring any credential.**

This collector **poses as a person in a web browser**. It signs in to
CoinTracking with your credentials and your multi-factor confirmations.
The session it holds has **full rights**. It is the same login a person
uses to move money. CoinTracking offers no login that can only read.
Nothing but the way this code is written keeps the session to reading. If
malicious code were ever introduced into this repository, its dependency
chain, or the container images it runs, it could act on your accounts with
your full authority and cause **irreversible financial damage, up to the
total loss of the assets reachable from those credentials**.

**You are solely responsible for a thorough, independent security audit**
of this code, its dependency chain, and its runtime images **before**
entrusting it with credentials, and again after every update or rebuild.
If you cannot perform such an audit, do not hand this software real
credentials. Automated access may additionally breach CoinTracking's terms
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
affiliated with, endorsed by, or sponsored by CoinTracking or any other
financial institution; nothing in this repository is financial, legal, or
tax advice.

This collector reads your crypto from
[cointracking.info](https://cointracking.info). CoinTracking is a
website that tracks crypto holdings and trades across exchanges and
your own wallets. wealthdb reads crypto only through CoinTracking. It
does not connect to an exchange or a wallet itself.

For each portfolio, it fetches:

- every trade, deposit, withdrawal and fee, over the whole history;
- the balance of each wallet;
- CoinTracking's daily balance overview, with its own daily prices.

A portfolio is one CoinTracking account. One sign-in can reach several
linked accounts, and each one is a portfolio. A wallet is an exchange
account or a wallet you hold yourself. `load` then adds a daily US
dollar price for each coin, so that the reports can value it.

What you need:

- a CoinTracking account: its email and password;
- the authenticator app that gives your 6-digit CoinTracking code, for
  the first sign-in only.

CoinTracking has no public interface for programs. So the collector
signs in with a Firefox browser that runs hidden, in a container. At the
first `login`, it asks for the 6-digit code. It then ticks "Don't ask
again", so CoinTracking remembers the device for years. Later runs sign
in without a code.

[collectors/README.md](../README.md) describes what every collector
shares, and [the architecture overview](../../DESIGN.md) how wealthdb
fits together. [DESIGN.md](DESIGN.md) says how this collector works
inside.

## Quick start

The easy way: pick CoinTracking in `wealthdb config`, then run
`wealthdb refresh`. It asks for your email, your password and the code,
then downloads and loads everything. The steps below do the same by
hand.

```sh
# 1. In a checkout only: build the image and its base images, from the
#    repo root. An installed copy needs no build.
make build-cointracking

# 2. Put the credentials in the env file and chmod it 0600. At a
#    terminal, login asks for them when there is no such file yet.
#    cat > ~/.secrets/cointracking.env <<'EOF'
#    COINTRACKING_USERNAME=your-cointracking-email
#    COINTRACKING_PASSWORD=your-cointracking-password
#    EOF

# 3. Sign in once. It asks for the 6-digit code from your authenticator app.
wealthdb collect cointracking login

# 4. Download every linked portfolio.
wealthdb collect cointracking download

# 5. Load the downloads, and fill in missing US dollar prices.
wealthdb collect cointracking load
```

After the first `login`, `download` and `load` need no person until
CoinTracking stops remembering the device.

More examples:

```sh
wealthdb collect cointracking login --check          # exit 0 if the stored session is signed in
wealthdb collect cointracking download --dry-run     # walk the pages, export nothing
wealthdb collect cointracking load --no-fetch-prices # load without fetching prices
wealthdb collect cointracking load --replay-only     # work out the daily holdings again, nothing else
wealthdb collect cointracking load --force           # rebuild the database from every download
wealthdb collect cointracking fetch-prices --missing # fill price gaps only
wealthdb collect cointracking fetch-prices           # fetch every price again
```

`download --dry-run` uses the stored session and never signs in. On an
expired session it fails. `load --force` needs at least one finished
download, and does not go together with `--replay-only`.

## Verbs

| Verb | What it does |
| --- | --- |
| `login` | Signs in with the hidden Firefox and asks for the 6-digit code at the terminal. `--check` asks whether the stored session is still signed in. |
| `download` | Exports three files for each portfolio: the trade history (13 columns), the balance of each wallet, and the daily balance overview. It always reads the full history. |
| `load` | Puts the downloads into the collector's own database. It works out each wallet's holdings day by day from the trades, checks them against CoinTracking's balances, and fills in missing US dollar prices. |
| `fetch-prices` | Fills in US dollar prices: crypto from Binance, and cash in other currencies from the ECB's rates through Frankfurter. It needs no key. |
| `prune` | Frees disk space: downloads that did not finish, and debug files. |
| `recompress` | Compresses old plain `.csv` downloads to `.csv.zst`. Run by hand, once. |
| `explore` | A tool for developers. It records a session driven by hand when CoinTracking changes its site ([DESIGN.md](DESIGN.md#re-discovery)). |

`wealthdb collect cointracking help` and `wealthdb collect cointracking <verb> --help` list the flags.

## When a run is short or fails

- `download` exits 6 when it finds no signed-in session. Run
  `wealthdb collect cointracking login`, then download again.
- A portfolio that fails is named in the log, and the run goes on with
  the next one. When that portfolio is one CoinTracking lists,
  `download` then exits 4: the run came back short. When every
  portfolio fails, it exits 1.
- A failed portfolio that CoinTracking no longer lists does not change
  the exit status. It is known only from `known_portfolios.json`, and is
  most likely no longer linked. A warning says that it can be removed
  from that file.
- `load` compares the holdings it works out with CoinTracking's own
  wallet balances. A difference is a warning in the log, not a failure.
- `fetch-prices` exits 1 when a coin's prices could not be fetched
  ([Prices](#prices)).

## Timezone

CoinTracking writes each trade's date in the time zone set on the
portfolio's account. `load` keeps the date as printed and also converts
it to UTC. Name each portfolio's time zone in
`~/.config/cointracking.cfg` (in `$XDG_CONFIG_HOME` when that is set).
The collector reads that file at each run:

```sh
COINTRACKING_TIMEZONES="cu_1001=Europe/Zurich cu_1002=America/New_York"
```

`cu_<id>` is a portfolio's id. Each download holds a folder of that
name for each portfolio ([Output](#output)).

`load --timezone cu_<id>=<zone>` overrides the file. A portfolio named
in neither is read as UTC. A changed zone applies at the next `load`.
[DESIGN.md](DESIGN.md#timezone) has the details.

## Prices

The reports need a US dollar price for each coin on each day it was
held. `load` ends by filling them in, the same as
`fetch-prices --missing`:

- It prices every coin held on any day in any portfolio, for each day
  from the first it was held. A coin still held is priced up to today.
  Another one is priced up to the day its balance reached zero.
- Crypto takes Binance's public daily prices, in USDT.
- Cash in other currencies (EUR, CHF, …) takes the ECB's exchange
  rates, through the Frankfurter service.
- Stablecoins (USDT, USDC, DAI, …) get a fixed 1.0.
- The ECB rates also cover the currencies CoinTracking quotes its own
  prices in.
- A day with none of these takes CoinTracking's own price for that day.
  Failing that, a day the balance changed takes the next known price
  within 365 days.
- The latest priced day is always fetched again. Its price was taken
  during that day, before the day ended.

`fetch-prices` with no flag fetches all of these days again, and
replaces the prices it fetched before. Use it when a price service sent
wrong prices. A coin whose fetch fails, or that gets no price, keeps the
prices it has, and `fetch-prices` then exits 1. A Binance key in
`BINANCE_API_KEY` is optional. It lets the collector ask Binance more
often. Set it in the shell or in `~/.config/cointracking.cfg`.

Binance prices a coin only through its pair with USDT. When Binance has
no USDT pair for a coin, the collector remembers that, and `load` does
not look for one again. `fetch-prices` with no flag does. Run it once
Binance offers the pair. Until then, the coin is priced only where
CoinTracking states a price.

Binance keeps the name of a coin it no longer trades, but deletes its
price history. Such a coin finds no prices on Binance. It is priced only
on the days CoinTracking states a price.
[DESIGN.md](DESIGN.md#coverage-gap) has the details.

## Output

Everything lands in the collector's data folder
(`$XDG_DATA_HOME/wealthdb/cointracking/` by default):

```
<data-dir>/
├── 20260101T120000Z/            one download per run
│   ├── run.json                 what the run did, and whether it finished
│   └── cu_<id>/                 one folder per portfolio
│       ├── trades.csv.zst
│       ├── balance.csv.zst
│       └── overview.csv.zst
├── known_portfolios.json        every portfolio seen so far
└── cointracking.duckdb          the collector's database, written by load
```

The database is a DuckDB file. [DESIGN.md](DESIGN.md#silver-schema)
lists its tables.

## Reclaiming disk

`prune` frees disk space. It follows the rules that every collector
shares, in
[collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze).
For this collector it removes:

- whole downloads that did not finish;
- `screenshots/` from finished downloads, which `download --debug`
  writes;
- entries of the debug folder, which `explore` writes, once nothing has
  changed them for `--min-age-hours`.

It never touches `known_portfolios.json` or the database.

```sh
wealthdb collect cointracking prune --dry-run           # print the plan, delete nothing
wealthdb collect cointracking prune                     # reclaim
wealthdb collect cointracking prune --min-age-hours 6   # spare anything written in the last 6 hours
```

`download` compresses each file as it saves it. `load` reads compressed
(`.csv.zst`) and plain `.csv` files alike. `recompress` compresses the
plain `.csv` files in finished downloads. It deletes an original only
after the compressed copy unpacks to the same bytes (the same sha256). A
`recompress` that was stopped is safe to run again. It rewrites the
files `load` reads, so it runs only by hand and is never scheduled.

```sh
wealthdb collect cointracking recompress --dry-run   # print the plan, rewrite nothing
wealthdb collect cointracking recompress             # convert, with byte accounting
wealthdb collect cointracking load --force           # check: the database must come out the same
```

## Read-only

The collector only navigates, filters and exports. CoinTracking also
offers pages that change data: manual transaction entry, import
management, account settings. [AGENTS.md](AGENTS.md) lists what is
allowed and what is forbidden.
