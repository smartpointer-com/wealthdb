# curves

`curves` fetches the public government yield curves of two currencies:

- **EUR**: the euro area yield curve of the
  [ECB Data Portal](https://data.ecb.europa.eu/data/datasets/YC). The
  ECB fits it to the bonds of the euro area governments rated
  triple-A.
- **CHF**: the spot rates of Swiss Confederation bonds from the
  [SNB data portal](https://data.snb.ch/en/topics/ziredev).

A yield curve states the interest rate for each time to maturity, from
a few months to 30 years. Each currency's curve takes one series for
each maturity. The reports read it in two places:

- The yield report takes its benchmark rate from the curve.
- The income projection works out forward rates from it: the rates for
  later periods that today's curve implies.

Both curves work as soon as the source is in the config. The US
dollar's curve comes from the `fred` collector, and the config names
its series.

There is no account, no sign-in and no key: both portals are public. A
run reads two services:

- the ECB's data API, `https://data-api.ecb.europa.eu/service/data`;
- the SNB's warehouse API, `https://data.snb.ch/api/warehouse/cube`.
  It reads a cube's data, and the date of the cube's latest update. A
  cube is the SNB's name for one table of series.

A request names the series and the days wanted, and nothing about the
accounts.

`curves` is one of wealthdb's collectors.
[collectors/README.md](../README.md) describes what every collector
shares, and [the architecture overview](../../DESIGN.md) how data moves
from a collector into the reports.

## Usage

Nothing needs to be set up. `wealthdb refresh` downloads and loads
`curves` with every other source. The commands below run one step by
hand:

```sh
wealthdb collect curves login --check                     # ask each portal for its cheapest answer
wealthdb collect curves download                          # last ~90 days of every series (default)
wealthdb collect curves download --series CHF             # the franc's series only
wealthdb collect curves download --series EUR --lookback 2026-10-01
wealthdb collect curves load
wealthdb collect curves prune --dry-run
```

`login` does nothing, since there is no sign-in. `login --check` asks
each portal for its cheapest answer and shows it:

- the ECB for its newest ten-year rate;
- the SNB for the date of its cube's latest update, since the SNB asks
  clients not to poll its data (see [Terms](#terms)).

It writes nothing. It exits:

- `0` when both portals answer;
- `3` when one does not. No portal has a key to refuse, so a failure is
  no verdict on the setup.

`download --dry-run` asks the portals as a download does, and saves
nothing.

`download` takes the shared
[`--lookback` window](../README.md#collector-cli-conventions). The
first `wealthdb refresh` asks for `--lookback all`, the last 30 years.
An early date such as `--lookback 1950-01-01` fetches each series'
whole history, since each portal answers from its own start. The flags
that move the collector's folders work as for every collector
([shared contract](../README.md#the-wrapper--the-wealthdb-collect-contract)).
`--secrets-dir` is accepted but unused.

A run asks each portal once, for all of its series. It asks the SNB for
the date of its latest update first (see [Terms](#terms)). An earlier
complete run may already hold that same update, for this run's days and
series. The run then skips the SNB's data, and its `run.json` names
that earlier run.

Each `download` writes one folder, named by its UTC time, under
`$XDG_DATA_HOME/wealthdb/curves/`. It holds one CSV answer for each
portal asked, `ecb.csv` and `snb.csv`, and a `run.json` file. That file
records what each series is: its portal, currency, tenor, basis and
compounding. So `load` needs nothing else to rebuild the collector's own
database, `curves.db`, which sits beside these folders. A download that
crashed is marked so, and `load` never reads it
([shared run status](../README.md#debug-artifacts-run-status-and-pruning-bronze)).

`load` reads each new download once. A later download overwrites a day
that a portal revised. `load --force` rebuilds `curves.db` from the
downloads, and the old file stays until the new one is complete.
[DESIGN.md](DESIGN.md) describes the scripts and how `curves.db` stores
the rates.

A portal fails when it does not answer, or when its answer holds no
rate in the window. The window is at least a week, so a portal that
works always has a rate. The exit status says what the run got:

- `4`: one portal failed. The run keeps the other's answer, and `load`
  reads it.
- `5`: no portal answered. The run is marked `failed`. `load` skips it
  and `prune` deletes it.

`download --debug` also saves `screenshots/http-trace.jsonl` in the
download's folder. It has one line for each request: its URL, status,
timing, size and cache headers. It holds no copy of the answers. `load`
ignores the file and `prune` deletes it.

### In wealthdb.cfg

`wealthdb config` adds the source by itself when a bank, or the
reports, use euros or francs. By hand, the entry is this one:

```jsonc
"silver_sources": [
  { "id": "curves", "kind": "curves", "path": "${WEALTHDB_DATA_ROOT}/curves/curves.db" }
]
```

The source gives both curves with nothing more to set: the euro's from
3 months to 30 years, the franc's from 1 to 30 years. To pick other
series, name them in the `curves` map of the `yield` block
([config fields](../../wealthdb/docs/DESIGN.md#51-fields)). An entry
replaces its currency's whole curve:

```jsonc
"yield": {
  "curves": {
    "EUR": { "3M": "curves:YC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_3M",
             "2Y": "curves:YC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_2Y",
             "10Y": "curves:YC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y" }
  }
}
```

After adding the source, `wealthdb load curves` brings its rates into
wealthdb's main database.

### Reclaiming disk

```sh
wealthdb collect curves prune --dry-run   # print the deletion plan, delete nothing
wealthdb collect curves prune             # delete it
```

`prune` keeps to the
[shared safety rules](../README.md#debug-artifacts-run-status-and-pruning-bronze).
It deletes whole downloads that did not complete. It also deletes the
`screenshots/` trace that `--debug` leaves in a complete one. Every
other file of a complete download (`run.json` and each `<portal>.csv`)
is something `load` reads, so it stays.

## Series

A download fetches every series of both currencies. The series are
built into [download.py](download.py), in `RATE_SERIES`.
`download --series` fetches some of them, named with commas. A currency
code (`EUR`, `CHF`) stands for every series of that currency.

| currency | series ids | tenors | from |
| --- | --- | --- | --- |
| EUR | `YC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_<tenor>`, e.g. `…SR_10Y` | 3M, 6M, 9M, then every year from 1Y to 30Y | 2004-09-06 |
| CHF | `SNB1A.SNB.NSS.KZS.EID.J<years>M<months>`, e.g. `…J10M0` (10Y), `…J01M6` (18M) | every half year from 1Y to 30Y | 1988-01-04 |

An EUR id is the ECB's own series key. Its parts are:

- `YC`, the ECB's yield-curve dataset;
- `B`, business days;
- `U2`, the euro area;
- `EUR`, the currency;
- `4F`, the ECB;
- `G_N_A`, the central governments rated triple-A;
- `SV_C_YM`, the Svensson model with continuous compounding, fitted to
  yields;
- `SR_<tenor>`, the spot rate of the tenor.

A CHF id is the SNB's cube, then the time to maturity within it: an
item of the cube's `LAUFZEIT` dimension. The id names the cube with
dots, as the API's paths do. The answer names the same cube
`SNB1A@SNB.NSS.KZS.EID`. A half-year tenor is written in months, as in
the config: `J01M6` is `18M`.

Both portals publish each business day. Each adds a day's rates on the
next business day.

To add a series, add it to `RATE_SERIES` with its portal, currency,
tenor, basis and compounding.

### Basis

Every series is a **spot rate**, also called a zero rate: the yield of
a single payment due at the tenor, in percent. Both portals fit a
Nelson-Siegel-Svensson model, a standard formula for a smooth curve.
Each stored rate records how it compounds:

- **EUR, continuous**: `"basis":"spot","compounding":"continuous"`. The
  ECB states the model's rates as they are.
- **CHF, annual**: `"basis":"spot","compounding":"annual"`. The SNB's
  model works with continuously compounded rates. The SNB publishes
  each as the annually compounded rate of the same discount factor.

wealthdb reads a spot curve as its zero curve. It converts each rate
exactly to its own compounding, twice a year. [DESIGN.md](DESIGN.md#basis)
quotes where each portal states this, and says why the curves are spot
rates and not par yields.

## Terms

**ECB.** The Data Portal links the ECB's
[disclaimer and copyright](https://www.ecb.europa.eu/services/disclaimer/html/index.en.html)
page (checked 2026-10-21). It states that "users of this website may
make free use of the information obtained directly from it", provided
that "it must appear accurately and the ECB must be cited as the
source". It adds: "If the information is modified by the user (e.g. by
seasonal adjustment of statistical data or calculation of growth rates)
this must be stated explicitly." The zero curve and the forward rates
that wealthdb works out are such a modification. They are wealthdb's
figures, computed from the ECB's. The page sets no limit on automated
access.

**SNB.** The data portal links the SNB's
[copyright](https://www.snb.ch/en/srv/disclaimer_copyright) page
(checked 2026-10-21). It states that the SNB's "information and data may
be saved, translated (with reference to the source), transmitted or used
in other ways, for non-commercial purposes, compatible with the purpose
of such information or data". The data portal's API help adds two
things. The data services "should not be used to regularly check the
availability of new data (polling)". And the SNB may block an address
whose use disrupts the portal. So a run asks for the date of the latest
update before it asks for the data, and `login --check` asks for that
date alone.

## Caveats

- **Business days only.** There are no rows for weekends or holidays.
  [YIELD.md §4](../../wealthdb/docs/YIELD.md#4-benchmark-income-and-dividends)
  says how far back the yield report looks for each tenor's rate.
- **No CHF tenor under a year.** The SNB states the Confederation's
  spot rates from 1 year. The benchmark of a franc curve is its shortest
  tenor: 1 year, unless the config names other tenors. So the income
  projection resets a floating-rate franc holding at the one-year
  forward rate, not a three-month one.
- **Gaps in the franc's history.** Before 1998 the SNB holds about one
  rate a week. Its 30-year series starts on 1997-12-29, and some long
  tenors have no rate on some days.
