# ecb — design notes

These notes describe the scripts of `ecb` and how its database stores
the rates; [README.md](README.md) says how to run it.

## Tools

| Script | Purpose |
| --- | --- |
| [`download.py`](download.py) | Ask the portal for every currency's rates over the requested window, into bronze (the raw CSV answer + a `run.json` manifest). Read-only. |
| [`load.py`](load.py) | Parse bronze into the silver `fx_rates` table. Rows upsert by date, so a re-fetch overwrites a revised day. Already-loaded runs are skipped. |
| [`prune.py`](prune.py) | Reclaim bronze disk: delete non-complete (crashed or failed) run dirs and `--debug` traces. A complete dump's `load` inputs are never touched. |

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
