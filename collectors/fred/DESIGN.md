# fred — design notes

These notes describe the scripts of `fred`, the FRED endpoint it reads
and how its database stores the figures; [README.md](README.md) says
how to run it.

## Tools

| Script | Purpose |
| --- | --- |
| [`download.py`](download.py) | Fetch each FRED series of both families for the requested window into bronze (raw JSON + a `run.json` manifest). Read-only. |
| [`load.py`](load.py) | Parse bronze into the silver `fx_rates` and `rates` tables. Rows upsert by date (so a re-fetch overwrites FRED revisions); already-loaded runs are skipped. |
| [`prune.py`](prune.py) | Reclaim bronze disk: delete non-complete (crashed or failed) run dirs and `--debug` traces. A complete dump's `load` inputs are never touched. |

## API version

The collector uses FRED's classic ("v1") endpoint
`https://api.stlouisfed.org/fred/series/observations` with the `api_key`
query parameter. The newer v2 API uses `Authorization: Bearer` auth and
offers no advantage for a read-only time-series fetch. `--base-url`
points the download at another endpoint.

## Silver schema

One row per `(observation date, base, quote)` in `fx_rates`:

| column | meaning |
| --- | --- |
| `snapshot_at` | observation date at 00:00 UTC (Unix seconds) |
| `base_currency_iso` / `quote_currency_iso` | `(base, quote, mid)` means **1 unit of quote = mid units of base** (mid = base per quote — the canonical `FxRateChange` convention, same as `ubs-psn`'s `fx_rates`) |
| `mid` | the rate, as a decimal string (FRED H.10 are mid reference rates; no bid/ask) |
| `payload` | `{"series_id":…,"value":…}` |

One row per `(observation date, series)` in `rates`:

| column | meaning |
| --- | --- |
| `as_of` | observation date at 00:00 UTC (Unix seconds) |
| `series_id` | the FRED series ID, e.g. `DGS10` |
| `value` | the value in percent, as a decimal string |
| `payload` | `{"currency":…,"tenor":…,"basis":…}`, the series' meaning from `RATE_SERIES` as the run's manifest records it |

Both tables upsert by date, so a later fetch overwrites a revised day.
`load --force` rebuilds `fred.db` from bronze. The old file stays in
place until the new one is complete.
