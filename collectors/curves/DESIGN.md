# curves — design notes

These notes describe the scripts of `curves`, the basis of its rates
and how its database stores them; [README.md](README.md) says how to
run it.

## Tools

| Script | Purpose |
| --- | --- |
| [`download.py`](download.py) | Ask each portal for its series over the requested window, into bronze (each raw CSV answer + a `run.json` manifest). Read-only. |
| [`load.py`](load.py) | Parse bronze into the silver `rates` table. Rows upsert by date, so a re-fetch overwrites a revised day. Already-loaded runs are skipped. |
| [`prune.py`](prune.py) | Reclaim bronze disk: delete non-complete (crashed or failed) run dirs and `--debug` traces. A complete dump's `load` inputs are never touched. |

## Basis

Every series is a **spot rate**: the zero rate, or yield of a single
payment at the tenor, in percent. Both portals fit a
Nelson-Siegel-Svensson model. Each silver row's payload states the
rate's compounding:

- **EUR, continuous**: `"basis":"spot","compounding":"continuous"`. Each
  series' title on the portal states "Svensson model - continuous
  compounding", and `C` in `SV_C_YM` stands for it. The published rates
  equal the model's, computed from the parameters the ECB publishes
  beside them.
- **CHF, annual**: `"basis":"spot","compounding":"annual"`. The SNB's
  [explanations](https://data.snb.ch/en/topics/ziredev/doc/explanations_ziredev)
  ("Calculation of yields on Swiss franc bonds") state that "the
  published bond yields for various maturities are spot rates". In its
  price equation the spot rate is "the (annualized) interest rate of a
  discount bond". The model itself works with "continuous compounded
  spot rates". The published rates are the annual ones: each equals
  e^(R/100) − 1, in percent, of the model's continuous rate R, computed
  from the parameters the SNB publishes (cube `SNB1A.SNB.NSS.KOF.EID`).
  Checked on 2026-10-21 for 1Y to 20Y over five days.

The engine reads a spot curve as its zero curve. It converts each rate
exactly to the engine's semiannual compounding, and bootstraps nothing.
The ECB also publishes par yields. A par curve would have to be
bootstrapped, which adds interpolation error between the published
tenors. The par yields come from the same fitted model, so they add
nothing.

## Silver schema

One row per `(observation date, series)` in `rates`, the columns of the
`fred` collector's table of the same name:

| column | meaning |
| --- | --- |
| `as_of` | observation date at 00:00 UTC (Unix seconds) |
| `series_id` | the series id, e.g. `YC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y` |
| `value` | the value in percent, as a decimal string, as the portal states it |
| `payload` | `{"currency":…,"tenor":…,"basis":…,"compounding":…}`, the series' meaning from `RATE_SERIES` as the run's manifest records it |

The table upserts by date, so a later fetch overwrites a revised day.
`load --force` rebuilds `curves.db` from bronze. The old file stays in
place until the new one is complete.
