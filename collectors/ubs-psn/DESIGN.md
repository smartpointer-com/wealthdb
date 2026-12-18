# ubs-psn: Design notes for downstream consumers

This document captures decisions and contracts that are not obvious from
the operational README — primarily for engineers writing adapters
against this repo's silver schema, such as the `wealthdb` gold-layer
adapter. The README covers how to run the tools; this document covers
what the silver data does and does not contain, and why. The sections
after §8 describe how the scripts fetch the files and read them.

## 1. Account taxonomy and pension accounts

What the silver carries: each `cash_accounts` /
`safekeeping_accounts` row promotes the UBS product code in its
`payload.AcctTpCd` / `AcctTpDesc` fields. This section records what
those values do and do not reveal about pension assets. How gold
interprets these columns is owned by the wealthdb UBS adapter — see
[the adapter doc](../../wealthdb/docs/adapters/ubs.md).

### Why pension assets are unlikely to appear in PSN

PSN is a private-banking custody/cash feed. Swiss pension assets
typically live in legally separate entities from a private-banking
relationship, so they are structurally unlikely to surface in this
feed regardless of a given customer's holdings. A PSN feed that
carries no pension rows cannot, on its own, show whether PSN would
surface them. They may simply never fall within PSN's scope:

- **Pillar 2 (BVG / LPP):** the employer's *Personalvorsorgekasse* /
  *Pensionskasse* — a foundation distinct from UBS AG.
- **Vested benefits (Freizügigkeit):** a *Freizügigkeitsstiftung* —
  e.g. "UBS Freizügigkeitsstiftung" is a separate foundation from
  UBS AG, with its own customer numbers and its own reporting.
- **Pillar 3a (Säule 3a):** a *Vorsorgestiftung* (e.g. "UBS AG
  Stiftung 3. Säule") or a 3a-licensed insurance product. Again
  legally separate.

PSN is bound to a UBS AG banking relationship (`ClntId`, a
14-digit numeric relationship-number form, distinct from the IBAN
and MT535 `AcctId`). Those pension foundations have their own customer-
number and reporting plumbing. It is therefore *likely* — but not
verified — that PSN does not deliver pension data even when a UBS
customer has pension assets in a UBS-affiliated foundation. The
pension-shaped marker values to watch for, should they ever appear
in `AcctTpDesc`, are German `Vorsorge` / `Säule` / `Freizügigkeit`,
English `pension` / `pillar` / `vested`, French `prévoyance` /
`pilier`.

## 2. Account identifier canonicalization

Documented in detail under [load.py](#loadpy) ("Identifier
canonicalization") and in the header of
[migrations/0002](migrations/0002_canonicalise_ids_and_promote_portfolio_columns.sql).
Short form for adapter authors:

- `account_external_id` on `cash_accounts`, `cash_balances`, and on
  cash-side `events` rows is always the IBAN.
- `account_external_id` on `safekeeping_accounts` and on
  safekeeping-side `events` rows (kinds `trade_confirmation`,
  `corporate_action_confirmation`) is the MT535 `:97A::SAFE//` /
  UBS-internal `AcctId` form.
- The wealthdb adapter does **not** need a per-relationship lookup
  table to bridge cash or safekeeping IDs across silver tables — the
  loader has already done it.

## 3. Portfolio model

Portfolios and accounts are two separate entities:

- `portfolios` is the UBS wealth-management wrapper (mandate, strategy,
  product wrapper). It has a `base_currency` (`PrtflCcyIsoCd`) and a
  `portfolio_external_id` (`PrtflId`). Portfolios never own positions
  or balances directly.
- `cash_accounts` and `safekeeping_accounts` each carry a nullable
  `portfolio_external_id` pointing at their parent portfolio.
  `NULL` means "standalone bank account, not enrolled in any
  wealth-management portfolio" — common for current/savings accounts.
- The PSN-specific edge case where forwards / money-market / OTC
  contracts are attributed directly to a portfolio (rather than to a
  sub-account) is preserved as PSN delivers it; see the relevant
  contract tables.

## 4. `snapshot_at` is the per-file as-of date, not the dump-retrieval timestamp

Every PSN file inside a dump zip carries a `YYYY-MM-DD_` filename
prefix that is its data's as-of date. Silver's `snapshot_at` columns
(everywhere except `dump_runs`) come from that prefix, **not** from
the bronze dump-directory name.

Practical consequence for adapters: a single bronze dump can produce
silver rows at multiple `snapshot_at` values, when `download.py` was
skipped for a day and the next dump bundles a catch-up batch. Treat
`snapshot_at` as the trustworthy "as-of" coordinate; treat
`dump_runs.snapshot_at` as an audit trail of when each dump was
processed.

## 5. What silver deliberately omits

Where the gold-layer adapter should not look for data because silver
does not try to surface it:

- **MT950 (`ZAY.zip`).** Bank-to-bank statement format; a duplicate of
  MT940 for the same accounts in a retail PSN setup. Bronze
  keeps the raw zip; silver does not ingest. See migration 0001's
  header.
- **MT536, MT568, MT590, MT599, MT600, MT608, MT900/910, MT942,
  MT990.** No loader reads them. Bronze keeps every zip; silver
  skips them.
- **Empty XML containers** (`TDOPT`, `TDMM`, `TDOTC` when the
  relationship is not provisioned for, or holds none of, those product
  types; `TDCAPI` on days with no service-charge or interest bookings;
  `TDPOPF` between monthly emissions). Silver does not insert empty
  rows.
- **Computed / derived columns.** No FX-converted values, no
  realized-PnL, no settled flags. Those live in the gold layer. The
  cost columns of §8 are figures the source states, not derived ones.

## 6. Reload contract

Silver is intended to be entirely rebuildable from bronze. Whenever
the loader's interpretation of bronze changes (a new MT type added, a
canonicalization rule changed, a `snapshot_at` derivation changed),
the operationally-correct response is:

1. Add a migration if the schema changes.
2. Rebuild with `load --force`, which builds a fresh silver DB from
   all bronze and puts it in place of the old one.

`dump_runs.snapshot_at` (= the dump-directory timestamp) provides
idempotency on re-runs that do not change loader semantics, but for
loader-semantics changes a `load --force` rebuild is the only
consistent path.

## 7. Bronze layout and pruning

```
<bronze-root>/
├── 20260524T120000Z/
│   ├── run.json                      status marker: "in-progress" at
│   │                                 run-dir creation, "complete"/"empty"
│   │                                 once the pull finishes; "mode" is
│   │                                 "download" or "recover"; "failed"
│   │                                 names the order types whose listing
│   │                                 failed or that hold a refused file
│   ├── listing.json                  the full pre-pull SFTP listing (per
│   │                                 order type: filenames + sizes),
│   │                                 the accepted host-key fingerprint,
│   │                                 a capture stamp; provenance, never
│   │                                 a load input
│   ├── ZMD.zip                       PSN XML master data (SDCL/SDCA/SDSA/…)
│   ├── ZME.zip                       PSN XML rates / contracts (TDFXR/…)
│   ├── ZAH.zip                       MT535 holdings
│   ├── Z40.zip                       MT940 cash balances + movements
│   ├── …                             one <ORDERTYPE>.zip per queued type;
│   │                                 a --recover run lands
│   │                                 <ORDERTYPE>_<YYYYMMDD>.zip instead
│   ├── <name>.zip.part               a transfer that broke off or did not
│   │                                 validate as a zip; never a load input
│   ├── HAC.zip / PTK.zip             EBICS admin zips (raw bronze; not
│   │                                 load inputs, but never debug artifacts)
│   └── screenshots/                  legacy --debug capture of the SFTP
│                                     listing; never a load input
├── 20260525T120000Z/
│   └── …
└── ubs-psn.db                        silver SQLite (default location)
```

A run dir is a flat set of zips plus the two JSON records. A normal
pull lands `<ORDERTYPE>.zip` queue files; a `--recover` run lands
`<ORDERTYPE>_<YYYYMMDD>.zip` dated archive copies. Every `Z*.zip` is a
`load` input (the loader globs `Z*.zip` for both its XML and MT passes
and routes a dated stem to the same order-type loader); the non-`Z`
admin zips (`HAC`/`PTK`) are raw bronze the loader ignores but that
`prune` still keeps. A fetched queue zip cannot be fetched again — UBS
deletes it server-side on a successful download — but a dot-prefixed
dated archive copy of each batch stays on the server for roughly two
months and survives fetching, which is what `--recover` replays;
beyond that window a batch is irreplaceable.

A transfer is written as `<name>.part` and takes its name once it
validates as a zip. A transfer that breaks off, or a file that does not
validate, keeps the `.part` name. The loader does not read it, and
nothing removes it: it is all that is left of a consumed queue file.

`prune` therefore treats any run dir containing a zip or a `.part` file
as complete and untouchable — the check short-circuits *before* the
`run.json` `status` field is consulted, so even a crash that left
`status` at `"in-progress"` alongside already-fetched zips is kept
whole. The one thing it reclaims from such a dump is a legacy
`screenshots/` capture
(`debug_subdirs`), which holds no load input; `listing.json` is
provenance and stays. Otherwise it can delete only a zip-less shell,
and only once quiescent: a crash shell (a run dir minted before the
first `sftp.get`), or the `status: "empty"` dump a pull leaves when
nothing was queued — kept so its `listing.json` can be read, since
discarding it would hide the listing in exactly the case it explains.
The verb stays safety-first; its value is guaranteeing a fleet-wide
prune never deletes a load input.

## 8. Cost basis

### Holdings

An MT535 holding states its cost. Silver promotes it to columns on
`holdings` (migration 0005). Each value is stored as printed, with no
conversion. NULL means the holding does not state the value; silver
never derives one.

| Column | MT535 source | Meaning |
| --- | --- | --- |
| `cost_basis` | `:19A::BOOK//<CCY><amount>` | total book cost |
| `cost_currency` | the currency of BOOK | currency of `cost_basis` and `average_cost` |
| `average_cost` | `AVER` in the `:70C::SUBB//` narrative | average cost per unit |
| `acquisition_fx_rate` | `AEXR` in the narrative | average FX rate of the purchases |
| `acquisition_fx_from` | first currency of `AEXR` | the instrument currency |
| `acquisition_fx_to` | second currency of `AEXR` | the reference currency |

How to read them:

- BOOK and AVER are in the instrument currency. `holdings` has no
  currency column of its own, so `cost_currency` is set whenever a
  cost figure is.
- One unit of `acquisition_fx_from` is `acquisition_fx_rate` units of
  `acquisition_fx_to`.
- The narrative also carries `AHOD`. It restates BOOK and is not
  promoted.
- An `AVER` that is not a currency amount, such as a percent of
  nominal, is not promoted. Its raw text stays in `payload.fields`.
- A holding that states no BOOK keeps `cost_basis` NULL.

### Trade confirmations

The MT515 payload structures the trade's charges as
`transaction_tax_*` (`:19A::TRAX//`), `stamp_duty_*` (`:19A::STAM//`)
and `charges_*` (`:19A::CHAR//`). Each is an `_amount` and a
`_currency` key, both null when the confirmation states no such
charge. An amount carrying ISO 15022's `N` sign is negative.

### Rows loaded before migration 0005

The migration only adds the columns. On every run, `load.py` fills the
rows that predate them from what silver already stores: a holding's
FIN block in `payload.fields`, a confirmation's block 4 in
`payload.raw_fields`. The pass reads no bronze, and a filled row equals
a freshly loaded one. Once every such row is filled, the pass finds
nothing to do. The exception is a holding whose cost field the parse
cannot read: it stays NULL and the pass reads it again on each run.

## Tools

| Script | Purpose |
| --- | --- |
| [`download.py`](download.py) | Fetches all pending PSN data from UBS over SFTP Pull and stores the per-order-type zips locally, organized by UTC timestamp. `--recover` replays the server's ~2-month dated archive instead. |
| [`load.py`](load.py) | Parses bronze dumps into a queryable SQLite silver database. Applies pending migrations on startup; each dump loads atomically. Idempotent — already-loaded dumps are skipped. |
| [`prune.py`](prune.py) | Reclaims bronze disk by removing zip-less shells (crashed runs, pulls that found nothing queued) and legacy debug captures. A run dir holding any zip is never a deletion candidate. See [Reclaiming disk](README.md#reclaiming-disk). |

Each script lists its flags with `--help`, for example
`wealthdb collect ubs-psn download --help`.

## download.py

### How it works

Per the UBS PSN SFTP Pull factsheet, each authorized order type is exposed
at `download/<TYPE>/<TYPE>.zip`. UBS materializes a given queue zip only
when new data is queued for that type, and removes it from the server
after a successful download. Next to the queue file the server retains
dot-prefixed dated archive copies (`.<TYPE>_<YYYYMMDD>.zip`) reaching back
roughly two months; fetching one of those does *not* consume it.
`download.py` therefore:

1. Connects to the UBS SFTP server (defaults: Switzerland endpoint).
2. Verifies the server's host-key SHA-256 fingerprint against
   `host_fingerprints.txt`.
3. Authenticates with an RSA key (UBS only supports RSA).
4. Lists every `download/<TYPE>/` dir once and records the full listing
   (filenames, sizes, the accepted host-key fingerprint) in the run
   dir's `listing.json`, before anything is fetched.
5. Fetches every undotted file the listing named: the expected
   `<TYPE>.zip`, plus any unexpectedly-named undotted file, with a
   warning, under its server filename. Bronze keeps every zip, because a
   queued file left behind risks being lost. Dot-prefixed archive copies
   are never fetched by a normal pull.
6. Refuses an unexpected name that would escape the run dir or overwrite
   a file the run holds (`run.json`, `listing.json`, any order type's
   queue file, a file already fetched, a `.part` name). It logs a
   warning and leaves the file on the server.
7. Validates each fetched file as a zip. The check reads the content,
   never the size: the served stream can undercut the listed size and
   still be a complete zip. A transfer is written as `<name>.part` and
   takes its name once it validates. A corrupt fetch aborts the run
   loudly. Its file keeps the `.part` name and is never removed.

An absent `download/<TYPE>/` dir is normal (order type not provisioned),
as is a dir with nothing queued; both are recorded in `listing.json` and
skipped.

A listing that fails, and a file refused in step 6, leave data on the
server. The run names those order types in `run.json` (`failed`) and
exits 4. A request that UBS does not answer within five minutes ends
the run with exit 1.

## load.py

### How it works

Parses bronze dump directories produced by `download.py` and inserts
their content into a SQLite silver database. The schema is defined in
the `migrations/` directory; the loader applies any pending migrations
on startup before loading data, so the silver database is always at
the latest schema version.

Each dump is loaded atomically — a failure mid-load rolls back to the
prior state, and a re-run retries the whole dump. Already-loaded dumps
are detected via the `dump_runs` table and skipped, so the loader is
safe to point at a `--bronze-dir` containing a mix of new and already-
processed snapshots. The loader reads every zip a run dir holds,
whatever its `run.json` status. Two things are left out. An in-progress
run written to within the last hour waits for a later load, because a
download may still be filling it. A zip that does not read whole is
skipped with a warning, and the rest of its dump loads.

Each dump loads:

| Source | Target |
| --- | --- |
| `ZMD.zip` → `SDCL` / `SDCA` / `SDSA` / `SDPO` / `SDFI` XML | `account_holders` / `cash_accounts` / `safekeeping_accounts` / `portfolios` / `instruments` |
| `ZME.zip` → `TDFXR` / `TDFWD` XML | `fx_rates` / `forward_contracts` |
| `ZME.zip` → `TDOPT` / `TDMM` / `TDOTC` XML | `option_contracts` / `money_market_contracts` / `otc_contracts` |
| `ZME.zip` → `TDCAPI` cash-account pricing / interest bookings | `cash_account_pricing` |
| `ZME.zip` → `TDPOPF` monthly portfolio performance | `portfolio_performance` |
| `ZAH.zip` → MT535 holdings | `holdings` |
| `ZM5.zip` → MT537 pending | `pending_securities` |
| `Z40.zip` → MT940 statement headers + `:61:` lines | `cash_balances` + `events` (`kind='cash_movement'`) |
| `ZAG.zip` → MT515 trade confirmations | `events` (`kind='trade_confirmation'`) |
| `ZAN.zip` → MT566 corporate action confirmations | `events` (`kind='corporate_action_confirmation'`) |

`ZAY.zip` (MT950 bank-to-bank statements) is intentionally **not**
loaded — for retail PSN it duplicates MT940. `ZMH` (MT536 statement of
transactions) and the other MT types are not loaded either. Bronze
still keeps every retrieved zip for auditability.

A dated zip (`<ORDERTYPE>_<YYYYMMDD>.zip`, landed by `download
--recover`) routes to the same per-order-type handling as
`<ORDERTYPE>.zip` — it is the same batch content under an archive name.
Re-delivered content converges rather than duplicating: every silver
table either upserts on its natural key or dedups on payload (see
below), and the per-file `snapshot_at` comes from the filename prefix
*inside* the zip, which the archive copy shares with the original
delivery.

Reload semantics:

- **`snapshot_at` is the per-file as-of date**, parsed from the
  `YYYY-MM-DD_` prefix that every PSN file inside a dump zip carries.
  A single bronze dump can therefore land data at multiple `snapshot_at`
  values — important for catch-up dumps where `download.py` was skipped
  for a day and UBS bundles two nights' worth of master data into the
  next zip. `dump_runs.snapshot_at` is separately the dump-retrieval
  timestamp (the bronze-directory name), kept as an audit trail of
  when each dump was processed.
- **Snapshots** (`holdings`, `cash_balances`, `pending_securities`,
  `fx_rates`, `forward_contracts`, contract tables) upsert on their
  natural key (`INSERT OR REPLACE` on the snapshot-scoped primary
  key), so the same batch content arriving twice — a queue-file pull
  plus a recovered archive copy — lands identical rows once.
- **Slow-changing master data** (`account_holders`, `cash_accounts`,
  `safekeeping_accounts`, `portfolios`, `instruments`) dedups against
  each entity's most recent row at or before the file's as-of date:
  insert only when the canonical-JSON payload differs, after stripping
  UBS header noise (`DWHMsgId` / `MsqSeqNo` / `CrtnDtTm`). Bounding the
  compare at the as-of date keeps a recovered archive copy of a batch
  whose content has since changed from re-inserting old state as a new
  change-point; a redelivery carrying a different payload for an
  already-loaded as-of date replaces that date's row.
- **Events** (`events`) use either statement-DELETE-then-INSERT
  (cash_movement) or row-level `INSERT OR REPLACE` on
  `event_external_id` for events the upstream retracts only by sending
  a new CANC message (trade_confirmation, corporate_action_confirmation).
  A cash movement records the statement that booked it (payload
  `statement`: the MT940 `:60F:`/`:62F:` period and the `:28C:`
  statement number), and re-loading a statement deletes exactly the
  rows carrying that mark. So a re-delivery converges, and an entry the
  bank has amended away disappears, whatever the entries were
  value-dated to. A delete keyed on a value-date range would miss
  entries the bank value-dated outside the statement that carried them.
  Two entries the bank booked under one `:61:` bank reference — its own
  charge alongside the transfer that incurred it — are told apart by
  their position in the statement, the second taking a `#1` suffix on
  the shared id. An entry whose id a row of another statement holds
  takes the next free suffix the same way. A statement that runs over
  several messages is read page by page: the intermediate balances
  (`:60M:`, `:62M:`) bound a page's period and give no balance row.

Identifier canonicalization (migration 0002):

- `account_external_id` on the **cash** side is always the IBAN. MT940
  `:25:` arrives in UBS's internal padded-account-number form and is
  translated via `cash_accounts.payload.AcctId` inside the same dump
  transaction. Cash-side `events.account_external_id` rows for
  `cash_movement` use the IBAN too.
- `account_external_id` on the **safekeeping** side is the MT535
  `:97A::SAFE//` / UBS-internal `AcctId` form. `holdings`,
  `pending_securities`, and `events` of kinds `trade_confirmation` /
  `corporate_action_confirmation` use that form.
- `cash_accounts.portfolio_external_id` and
  `safekeeping_accounts.portfolio_external_id` are nullable promoted
  columns — UBS legitimately omits portfolio linkage on standalone
  bank accounts (e.g. plain current/savings accounts not enrolled in
  a wealth-management portfolio).
- `portfolios.base_currency` is the portfolio's UBS reporting
  currency (`PrtflCcyIsoCd`).

The cost-basis columns on `holdings` and the charge keys of a trade
confirmation are described in [DESIGN.md §8](DESIGN.md#8-cost-basis).

### Schema migrations

Migrations follow the fleet convention
([collectors/README.md](../README.md#loadpy--silver)). A backfill that
needs the loader's own SWIFT parse runs as a pass in `load.py` instead
of in SQL (see [DESIGN.md](DESIGN.md) §8). Silver databases are always
at the latest schema, so code never handles "if column X exists".

### Caveats

- **A new MT/XML loader needs a rebuild to backfill.** `dump_runs`
  records "this dump was loaded", so a plain re-run skips
  already-processed dumps. `load --force` rebuilds silver from all
  bronze.
- **Some "static" UBS XML feeds (SDCA, SDSA) carry daily-varying
  fields** (book balance, accrued interest, market value). Content
  dedup correctly captures these as new rows on each batch.
