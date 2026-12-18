# ecb

`ecb` fetches the euro foreign exchange reference rates of the
[ECB Data Portal](https://data.ecb.europa.eu/data/datasets/EXR). The
European Central Bank states each currency against the euro, once each
business day. That is about thirty currencies today. A currency it
stopped stating keeps its history. Most rates start on 1999-01-04.

The reports need exchange rates when a bank or broker holds money in
another currency than the reports'. `wealthdb config` then adds this
source, since it needs no key. wealthdb converts through the US dollar
or the Swiss franc, not through the euro. So it also works out each
currency's rate against the US dollar on the same day. With these, it
can convert between any two of the ECB's currencies
([DESIGN.md §10.6](../../wealthdb/docs/DESIGN.md#106-currency-conversion-with-historic-fx-rates)).
The `fred` collector states fewer currencies, against the US dollar,
and needs a key.

There is no account, no sign-in and no key: the portal is public. A run
reads one service, the ECB's data API,
`https://data-api.ecb.europa.eu/service/data`. A request names the
currencies and the days wanted, and nothing about the accounts.

`ecb` is one of wealthdb's collectors.
[collectors/README.md](../README.md) describes what every collector
shares, and [the architecture overview](../../DESIGN.md) how data moves
from a collector into the reports.

## Usage

Nothing needs to be set up. `wealthdb refresh` downloads and loads
`ecb` with every other source. The commands below run one step by
hand:

```sh
wealthdb collect ecb login --check                  # ask for the dollar's newest rate
wealthdb collect ecb download                       # last ~90 days of every currency (default)
wealthdb collect ecb download --lookback all        # the whole history, from 1999
wealthdb collect ecb download --currency CHF,USD    # two currencies only
wealthdb collect ecb load
wealthdb collect ecb prune --dry-run
```

`login` does nothing, since there is no sign-in. `login --check` asks
the portal for the US dollar's newest rate and shows it. It writes
nothing. It exits:

- `0` when the portal answers;
- `3` when it does not. There is no key to refuse, so a failure is no
  verdict on the setup.

`download --dry-run` asks the portal as a download does, and saves
nothing.

`download` takes the shared
[`--lookback` window](../README.md#collector-cli-conventions). The
first `wealthdb refresh` asks for `--lookback all`. The history matters:
a holding older than the first rate of its currency converts at that
first rate
([DESIGN.md §10.6](../../wealthdb/docs/DESIGN.md#106-currency-conversion-with-historic-fx-rates)).
The flags that move the collector's folders work as for every collector
([shared contract](../README.md#the-wrapper--the-wealthdb-collect-contract)).
`--secrets-dir` is accepted but unused.

A run asks the portal once, for every currency. Each `download` writes
one folder, named by its UTC time, under `$XDG_DATA_HOME/wealthdb/ecb/`.
It holds the portal's answer, `ecb.csv`, and a `run.json` file that
names each series and its two currencies. So `load` needs nothing else
to rebuild the collector's own database, `ecb.db`, which sits beside
these folders. A download that crashed is marked so, and `load` never
reads it
([shared run status](../README.md#debug-artifacts-run-status-and-pruning-bronze)).

`load` reads each new download once. A later download overwrites a day
that the ECB revised. `load --force` rebuilds `ecb.db` from the
downloads, and the old file stays until the new one is complete.
[DESIGN.md](DESIGN.md) describes the scripts and how `ecb.db` stores
the rates.

A run fails when the portal does not answer, or when its answer holds no
rate in the window. It exits `5` and is marked `failed`. `load` skips it
and `prune` deletes it.

`download --debug` also saves `screenshots/http-trace.jsonl` in the
download's folder. It has one line for each request: its URL, status,
timing, size and cache headers. It holds no copy of the answers. `load`
ignores the file and `prune` deletes it.

### In wealthdb.cfg

`wealthdb config banks` adds the `silver_sources` entry. By hand, it is
the one below.

```jsonc
"silver_sources": [
  { "id": "ecb", "kind": "ecb", "path": "${WEALTHDB_DATA_ROOT}/ecb/ecb.db" }
]
```

After adding the source, `wealthdb load ecb` brings its rates into
wealthdb's main database. When two sources state a pair on the same
day, the one with the lower `fx_priority` wins. A source without one
ranks below every source with one. Among equals, the source listed
first wins. `fx_priority` is set by hand. To prefer a bank's own rates,
give that source a lower number than `ecb` (see
[config fields](../../wealthdb/docs/DESIGN.md#51-fields) and
[DESIGN.md §13.2](../../wealthdb/docs/DESIGN.md#132-fx-rate-precedence-among-silvers)).

### Reclaiming disk

```sh
wealthdb collect ecb prune --dry-run   # print the deletion plan, delete nothing
wealthdb collect ecb prune             # delete it
```

`prune` keeps to the
[shared safety rules](../README.md#debug-artifacts-run-status-and-pruning-bronze).
It deletes whole downloads that did not complete. It also deletes the
`screenshots/` trace that `--debug` leaves in a complete one. Every
other file of a complete download (`run.json` and `ecb.csv`) is
something `load` reads, so it stays.

## Terms

The Data Portal links the ECB's
[disclaimer and copyright](https://www.ecb.europa.eu/services/disclaimer/html/index.en.html)
page (checked 2026-11-30). It states that "users of this website may
make free use of the information obtained directly from it", provided
that "it must appear accurately and the ECB must be cited as the
source". It adds: "If the information is modified by the user (e.g. by
seasonal adjustment of statistical data or calculation of growth rates)
this must be stated explicitly." The rates against the US dollar that
wealthdb works out are such a modification. They are wealthdb's
figures, computed from the ECB's. The page sets no limit on automated
access. The ECB's
[reference rates](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html)
page (checked the same day) states that the rates are published "for
information purposes only".

## Caveats

- **Business days only.** There are no rows for weekends or for TARGET
  holidays, the days the euro area's payment system is closed. A day
  with no rate converts at the nearest earlier one.
- **Reference rates, not market quotes.** The ECB sets them once a day,
  at around 14:10 CET, and publishes them at around 16:00 CET. A bank's
  own rate for the same day can differ.
- **A currency the ECB stops stating** keeps its history and gets no
  new rates. A currency the euro replaces ends on its last day.
