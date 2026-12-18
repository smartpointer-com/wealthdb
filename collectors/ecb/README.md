# ecb

Part of the **wealthdb** suite. See [the architecture overview](../../DESIGN.md)
for the bronze → silver → gold model and [collectors/README.md](../README.md)
for the shared collector conventions.

A collector for the euro foreign exchange reference rates of the
[ECB Data Portal](https://data.ecb.europa.eu/data/datasets/EXR). The ECB
states each currency against the euro, once a business day. That is
about thirty currencies today, and the ones it stopped stating keep
their history. Most rates start on 1999-01-04.

The reports need exchange rates when a bank or broker holds money in
another currency than the reports'. `wealthdb config` adds this source
then, since it needs no key. The `fred` collector states fewer
currencies against the US dollar, with a key.

There is no login and no key. The portal is public. A run reads one
API, the ECB's data API, `https://data-api.ecb.europa.eu/service/data`.

## Tools

| Script | Purpose |
| --- | --- |
| [`download.py`](download.py) | Ask the portal for every currency's rates over the requested window, into bronze (the raw CSV answer + a `run.json` manifest). Read-only. |
| [`load.py`](load.py) | Parse bronze into the silver `fx_rates` table. Rows upsert by date, so a re-fetch overwrites a revised day. Already-loaded runs are skipped. |
| [`prune.py`](prune.py) | Reclaim bronze disk: delete non-complete (crashed or failed) run dirs and `--debug` traces. A complete dump's `load` inputs are never touched. |

`login` is a no-op, since there is no session. `login --check` asks the
portal for the newest rate of the US dollar and reports it. It exits 0
when the portal answers. It exits 3 when it does not: there is no key to
refuse, so a failure gives no verdict. It writes nothing.
`download --dry-run` asks the portal as a download does and writes no
bronze.

## Usage

```sh
wealthdb collect ecb login --check                  # ask for the dollar's newest rate
wealthdb collect ecb download                       # last ~90 days of every currency (default)
wealthdb collect ecb download --lookback all        # the whole history, from 1999
wealthdb collect ecb download --currency CHF,USD    # two currencies only
wealthdb collect ecb load
wealthdb collect ecb prune --dry-run
```

`download` honors the shared
[`--lookback` window](../README.md#collector-cli-conventions). The
first `wealthdb refresh` takes `--lookback all`: a holding older than the
first rate of its currency converts at that first rate
([DESIGN.md §10.6](../../wealthdb/docs/DESIGN.md#106-currency-conversion-with-historic-fx-rates)),
so the history matters. The directory overrides follow the
[shared contract](../README.md#the-wrapper--the-wealthdb-collect-contract).
`--secrets-dir` is accepted but unused.

A run asks the portal once, for every currency. Each `download` writes
one UTC-timestamped bronze run dir under `$XDG_DATA_HOME/wealthdb/ecb/`.
It holds a `run.json` manifest and the CSV answer, `ecb.csv`. The
manifest names each series and its two currencies, so `load` rebuilds
silver from bronze alone. It follows the
[shared `status` lifecycle](../README.md#debug-artifacts-run-status-and-pruning-bronze),
so `load` never ingests a crashed walk. A run fails when the portal does
not answer, or when its answer holds no rate over the window. It exits
`5` and ends `failed`: `load` skips it and `prune` reclaims it. The
silver DB is `ecb.db`, beside the run dirs.

`download --debug` adds `screenshots/http-trace.jsonl` to the run dir.
Each line records one request: its URL, status, timing, size and cache
headers. Bodies are not duplicated. `load` ignores the trace and `prune`
reclaims it.

### In wealthdb.cfg

`wealthdb config banks` adds the `silver_sources` entry; by hand it is
the one below.

```jsonc
"silver_sources": [
  { "id": "ecb", "kind": "ecb", "path": "${WEALTHDB_DATA_ROOT}/ecb/ecb.db" }
]
```

After adding the source, `wealthdb load ecb` merges it into gold. When
two sources state a pair on the same day, the one with the lower
`fx_priority` wins. A source without one ranks below every source with
one. Among equals, the source declared first wins. `fx_priority` is set
by hand: to prefer a bank's own rates, give that source a lower number
than `ecb` (see [config fields](../../wealthdb/docs/DESIGN.md#51-fields)
and [DESIGN.md §13.2](../../wealthdb/docs/DESIGN.md#132-fx-rate-precedence-among-silvers)).

### Reclaiming disk

```sh
wealthdb collect ecb prune --dry-run   # print the deletion plan, delete nothing
wealthdb collect ecb prune             # delete it
```

`prune` works within the
[shared safety envelope](../README.md#debug-artifacts-run-status-and-pruning-bronze).
It removes whole non-complete run dirs and the `screenshots/` trace that
`--debug` leaves in a complete one. Every other file in a complete dump
(`run.json` and `ecb.csv`) is a `load` input and stays.

## Silver schema

One row per `(observation date, currency)` in `fx_rates`: the columns
of the `fred` collector's table of the same name, and `loaded_at`.

| column | meaning |
| --- | --- |
| `snapshot_at` | observation date at 00:00 UTC (Unix seconds) |
| `base_currency_iso` | the currency, e.g. `CHF` |
| `quote_currency_iso` | `EUR`, the currency the ECB states it against |
| `mid` | the currency per euro, as a decimal string, as the ECB states it: `(CHF, EUR, 0.93)` means 1 EUR = 0.93 CHF |
| `payload` | `{"series_id":…,"value":…}`: the series key, e.g. `EXR.D.CHF.EUR.SP00.A` |
| `loaded_at` | the run that last wrote the row (its `dump_runs.snapshot_at`) |

The table upserts by date, so a later fetch overwrites a revised day.
`load --force` rebuilds `ecb.db` from bronze. The old file stays in
place until the new one is complete. The engine reloads only the days
that the runs since its last load wrote (`loaded_at`), so a daily run
costs a few thousand rows, not the whole history.

In gold, each currency also gets its rate against the US dollar on the
same day: C per USD = C per EUR / USD per EUR. Gold converts through
CHF or USD, not through the euro, so these crosses let it convert any
two of the ECB's currencies
([DESIGN.md §10.6](../../wealthdb/docs/DESIGN.md#106-currency-conversion-with-historic-fx-rates)).
Silver keeps only what the ECB published.

## Terms

The Data Portal links the ECB's
[disclaimer and copyright](https://www.ecb.europa.eu/services/disclaimer/html/index.en.html)
page (checked 2026-11-30). It states that "users of this website may
make free use of the information obtained directly from it", provided
that "it must appear accurately and the ECB must be cited as the
source". It adds: "If the information is modified by the user (e.g. by
seasonal adjustment of statistical data or calculation of growth rates)
this must be stated explicitly." The crosses against the US dollar are
such a modification: they are wealthdb's figures, computed from the
ECB's. The page sets no limit on automated access. The ECB's
[reference rates](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html)
page (checked the same day) states that the rates are published "for
information purposes only".

## Caveats

- **Business days only.** There are no weekend or TARGET holiday rows.
  A day with no rate converts at the nearest earlier one.
- **Reference rates, not market quotes.** The ECB sets them once a day,
  at around 14:10 CET, and publishes them at around 16:00 CET. A bank's
  own rate for the same day can differ.
- **A currency the ECB stops stating** keeps its history and gets no
  new rates. A currency the euro replaces ends on its last day.
