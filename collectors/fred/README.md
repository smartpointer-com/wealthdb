# fred

`fred` fetches two kinds of public daily figures from the US Federal
Reserve, through the [FRED API](https://fred.stlouisfed.org/docs/api/):

- **Exchange rates** from the Federal Reserve's **H.10** release. They
  state the major currencies against the US dollar, each business day,
  back to 1971 (1999 for the euro).
- **US Treasury yields** from the **H.15** release: the yield curve of
  US government debt, from one month to thirty years.

The reports need both:

- Money held in another currency than the reports' converts at each
  day's exchange rate. A daily bank feed such as `ubs-psn` brings fresh
  rates, but no deep history. `fred` fills in that history.
- The `curves` map in the `yield` block of `wealthdb.cfg` picks one of
  the Treasury series for each maturity of the US dollar's yield curve
  ([config fields](../../wealthdb/docs/DESIGN.md#51-fields)). wealthdb
  works out forward rates from that curve.

`fred` needs a FRED API key. The key is free, and comes with a free
FRED account. The collector itself never signs in: it only sends the
key. A request sends FRED the key, the name of one series, such as
`DEXSZUS`, and the days wanted. Nothing about the accounts or holdings goes to
FRED.

`fred` is one of wealthdb's collectors.
[collectors/README.md](../README.md) describes what every collector
shares, and [the architecture overview](../../DESIGN.md) how data moves
from a collector into the reports.

## Usage

First, get a free key. Open a free FRED account, then ask for a key at
<https://fred.stlouisfed.org/docs/api/api_key.html>. The key lives in
`~/.secrets/fred.env`, as the line `FRED_API_KEY=...`. The first time
`wealthdb refresh` or `wealthdb collect fred login` runs at a terminal,
it asks for the key and writes that file for you. Without a terminal,
`login` says how to get a key and where to store it. No command-line
flag takes the key, so it never shows in the shell history. Run
directly, `download.py` reads the key from the environment or from
`--env-file`.

`wealthdb collect fred login --check` tests the key. It asks FRED for a
single figure and writes nothing. A key that is there but refused fails
here, not at the next download. The check exits:

- `1` when the key is missing or FRED refuses it;
- `3` when FRED does not answer, or its answer says neither. That is no
  verdict on the key.

`download --dry-run` fetches with the key, as a download does, and
saves nothing. Neither command signs in or sends a code.

`wealthdb refresh` downloads and loads `fred` with every other source.
The commands below run one step by hand:

```sh
wealthdb collect fred download                       # last ~90 days (default)
wealthdb collect fred download --lookback 1950-01-01 # each series' whole history
wealthdb collect fred download --lookback all        # the last 30 years
wealthdb collect fred download --lookback 2010-01-01 # explicit backfill start
wealthdb collect fred download --series DEXSZUS,DEXUSEU
wealthdb collect fred download --series DGS2,DGS10,DTB3
wealthdb collect fred load
```

`download` takes the shared
[`--lookback` window](../README.md#collector-cli-conventions). FRED
starts each series no earlier than its own first day. The first
`wealthdb refresh` asks for `--lookback all`. The flags that move the
collector's folders work as for every collector
([shared contract](../README.md#the-wrapper--the-wealthdb-collect-contract)).

Each `download` writes one folder, named by its UTC time, under
`$XDG_DATA_HOME/wealthdb/fred/`. It holds the raw answer for each
series, `<series_id>.json`, and a `run.json` file. That file records
what each series is: an exchange rate's two currencies, or a yield's
currency, tenor and basis. So `load` needs nothing else to rebuild the
collector's own database, `fred.db`, which sits beside these folders. A
download that crashed is marked so, and `load` never reads it
([shared run status](../README.md#debug-artifacts-run-status-and-pruning-bronze)).

`load` reads each new download once. A later download overwrites a day
that FRED revised. `load --force` rebuilds `fred.db` from the downloads,
and the old file stays until the new one is complete.
[DESIGN.md](DESIGN.md) describes the scripts and how `fred.db` stores
the figures.

A series fails when FRED does not answer for it, or states no value in
the window. The window is at least three weeks, so a series that FRED
still publishes always has a value. The exit status says what the
download got:

- `4`: some series failed. The download keeps the others, and `load`
  reads them.
- `5`: every series failed. The download is marked `failed`. `load`
  skips it and `prune` deletes it.

`download --debug` also saves `screenshots/http-trace.jsonl` in the
download's folder. It has one line for each request to FRED: the
status, the time it took, the size and any rate-limit headers. It holds
no copy of the answers. The key is blanked out of each line, and never
saved. `load` ignores the file and `prune` deletes it. A `--dry-run`
saves no folder, so it records nothing.

### Reclaiming disk

```sh
wealthdb collect fred prune --dry-run   # print the deletion plan, delete nothing
wealthdb collect fred prune             # delete it
```

`prune` keeps to the
[shared safety rules](../README.md#debug-artifacts-run-status-and-pruning-bronze).
It deletes whole downloads that did not complete. It also deletes the
`screenshots/` trace that `--debug` leaves in a complete one. Every
other file of a complete download (`run.json` and each
`<series_id>.json`) is something `load` reads, so it stays.
`--min-age-hours` protects a long download that is still running.

## Series

A download fetches every series of the two tables below. They are built
into [download.py](download.py). `download --series` fetches some of
them, named with commas. One list may mix the two kinds.

### FX rates

The exchange rates cover the major reserve and reference currencies
against the US dollar. Each FRED series states one currency against the
dollar, so a setup that reports in US dollars needs no cross rates.
wealthdb stores each pair as `(base, quote, mid)`, which means
"**1 quote = mid base**". `ubs-psn` stores its rates the same way round.

| FRED series | base / quote | Meaning |
| --- | --- | --- |
| `DEXSZUS` | CHF / USD | Swiss Francs per USD (1 USD = mid CHF) |
| `DEXUSEU` | USD / EUR | USD per Euro (1 EUR = mid USD) |
| `DEXJPUS` | JPY / USD | Yen per USD |
| `DEXUSUK` | USD / GBP | USD per Pound |
| `DEXCAUS` | CAD / USD | Canadian Dollars per USD |
| `DEXUSAL` | USD / AUD | USD per Australian Dollar |
| `DEXCHUS` | CNY / USD | Chinese Yuan per USD |
| `DEXHKUS` | HKD / USD | Hong Kong Dollars per USD |

To add a currency, add its FRED H.10 series to `FX_SERIES` in
`download.py`, and check which way round it is quoted. Some examples:
`DEXSDUS` SEK, `DEXNOUS` NOK, `DEXDNUS` DKK, `DEXUSNZ` NZD, `DEXSIUS`
SGD, `DEXKOUS` KRW, `DEXINUS` INR, `DEXSFUS` ZAR.

### Rates

The rates are the US Treasury yield curve, in percent, as FRED serves
them. Each series has a currency, a tenor (its time to maturity) and a
basis:

- `constant_maturity` is the par yield of a Treasury at a fixed
  maturity. It is bond-equivalent and compounds twice a year.
- `discount` is a Treasury bill's rate in the secondary market, on a
  discount basis.

| FRED series | currency | tenor | basis |
| --- | --- | --- | --- |
| `DGS1MO` | USD | 1M | constant_maturity |
| `DGS3MO` | USD | 3M | constant_maturity |
| `DGS6MO` | USD | 6M | constant_maturity |
| `DGS1` | USD | 1Y | constant_maturity |
| `DGS2` | USD | 2Y | constant_maturity |
| `DGS3` | USD | 3Y | constant_maturity |
| `DGS5` | USD | 5Y | constant_maturity |
| `DGS7` | USD | 7Y | constant_maturity |
| `DGS10` | USD | 10Y | constant_maturity |
| `DGS20` | USD | 20Y | constant_maturity |
| `DGS30` | USD | 30Y | constant_maturity |
| `DTB3` | USD | 3M | discount |

To add a rate, add its FRED series to `RATE_SERIES` in `download.py`,
with its currency, tenor and basis.

## Which exchange rate wins

`fred` works best as the source of past exchange rates, and as a
fallback. It reaches back to 1971, but FRED adds new days only once a
week, so the last few days lag (see [Caveats](#caveats)). Where a setup
also has a source with fresher daily rates, that source should win on
the days both cover. `fred` should fill in the rest.

The **`fx_priority`** field of each source in `wealthdb.cfg` picks the
winner. A lower number wins. A source without one ranks last. `fred`
has no priority of its own. wealthdb applies the ranking for each UTC
day; see
[wealthdb/docs/DESIGN.md §13.2](../../wealthdb/docs/DESIGN.md#132-fx-rate-precedence-among-silvers).

For example, a setup whose daily rates come from `ubs-psn` gives `ubs`
a lower number than `fred`. The bank's same-day rate then wins, and
`fred` fills in the history:

```jsonc
"silver_sources": [
  { "id": "ubs",  "kind": "ubs",  /* … */ "fx_priority": 0 },
  { "id": "fred", "kind": "fred", "path": "${WEALTHDB_DATA_ROOT}/fred/fred.db", "fx_priority": 1 }
]
```

A setup with no other daily source can add `fred` and set no
priorities. `fred` then supplies every rate. `wealthdb config banks`
adds the `fred` entry. `fx_priority` is set by hand in the file. After
adding the source, `wealthdb load fred` brings its figures into
wealthdb's main database.

## Caveats

- **Weekly refresh.** FRED updates the daily H.10 series once a week,
  so the newest days lag by up to about 9 days. A daily source such as
  `ubs-psn` covers the newest days, and `fred` covers the history.
- **Business days only.** There are no rows for weekends or holidays.
  FRED writes `.` for a missing day, and `load` skips it. wealthdb
  converts with the latest rate on or before each day.
- **Fixing.** A fixing is the time of day a rate is taken. FRED's H.10
  rates are taken at noon in New York. `ubs-psn` uses UBS's own fixing.
  The two differ during the day, so wealthdb takes one source per day
  and never blends them.
