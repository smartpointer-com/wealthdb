# fidelity-web — design

Design document for the `fidelity-web` toolkit. The audience
is the engineer (current author, future contributor) implementing
and maintaining `download.py` and the silver loader
against the live `www.fidelity.com` UI. It is also the contract
between this silver and the wealthdb Fidelity adapter
([`wealthdb/internal/silver/fidelity/`](../../wealthdb/internal/silver/fidelity/)).

A revised decision is revised here, in place. §11 lists the known
limits.

Part of the **wealthdb** suite — see [the architecture
overview](../../DESIGN.md) for the bronze → silver → gold
model and [collectors/README.md](../README.md) for shared collector
conventions. This document only covers what is Fidelity-specific.

## 1. Context and non-goals

### 1.1 Why a web scraper

Fidelity's OFX Direct Connect host (`ofx.fidelity.com`) returns
**NXDOMAIN**, while `www.fidelity.com` and `oltx.fidelity.com` still
resolve. The channel desktop finance tools read Fidelity data through
is retired.

The official consumer-facing path for 2026 is **Fidelity Access /
Akoya** (FDX-JSON over OAuth). It is B2B-only: data-recipient
registration is geared toward fintechs and family offices, not
individual users reading their own data.

A personal Plaid account can link a Fidelity login, where Plaid covers
it. The [plaid](../plaid/README.md) collector then reads its balances,
holdings and transactions. It reads no statements or tax forms. This
collector reads them, beside the positions and the transaction
history. Gold cannot tell two copies of one account apart, so a
Fidelity login read here stays unlinked in Plaid
([adapters/plaid.md](../../wealthdb/docs/adapters/plaid.md)).

That leaves the client-web channel as the only realistic surface for
the documents: `www.fidelity.com`, driven under Camoufox (a
stealth-patched Firefox; rung 3 of §6).

### 1.2 Account-category model

Fidelity's account selector groups accounts under section
labels rendered as `<section aria-label="…">` blocks. The
toolkit captures the label at bronze time
(`account_dimensions[*].portfolio`) and silver classifies it
into a stable `portfolios.kind`:

| Section label                  | `portfolios.kind` | Notes |
| ---                            | ---               | --- |
| `Education`                    | `529`             | 529 College Investing Plan participant accounts. Statement PDFs are generated and surface in the document center's Statements sub-page. |
| `Authorized`                   | `trust_managed`   | Accounts under a trust agreement whose investments a third-party manager runs, with Fidelity as custodian (see §1.3). The web document center may serve no statement PDFs for this group; statements supplied out-of-band are ingested separately (see §4.5). Its tax forms surface in the read-through view. |
| `Fidelity Charitable® Giving`  | `daf`             | Donor-Advised Fund. Ingested by the DAF walk phase (§12) over the Fidelity Charitable JSON REST API, reached by an SSO hop; the retail phases auto-exclude it by its 7-digit id length (it has no brokerage-side surfaces). Gold: `account_kind = donor_advised_fund`, `tax_wrapper = charitable`, `management_style = automated` (§12.3). |
| any other label                | `other`           | Fall-through so future Fidelity labels do not need a schema migration. |

### 1.3 Third-party managers and institutional feeds

A `trust_managed` account can be run by a third-party investment
manager, with Fidelity as custodian. Such a manager usually reads
Fidelity's institutional feed into its own system. A feed of that
kind belongs in its own collector, not in this one. The `manual/`
bronze subdirectory holds documents that arrive out-of-band.

### 1.4 Non-goals

- **Real-time / near-real-time pull.** MFA gates every truly-fresh
  login.
- **MFA automation.** A human enters the code on every truly-fresh
  login.
- **Trade execution, money movement, account configuration.** See
  [AGENTS.md](AGENTS.md) §1 — the contract is read-only.
- **OFX.** Retired (§1.1).
- **Akoya / FDX / SnapTrade.** B2B-only.
- **Balances, holdings and transactions through Plaid.** The
  [plaid](../plaid/README.md) collector's scope (§1.1).
- **Prospectuses / fund supplements / disclosures.** Out of
  document-center scope (AGENTS.md §1).
- **Third-party investment-manager feeds.** Their own collector
  (§1.3).
- **Cross-bank semantic alignment.** `wealthdb` gold's job.

## 2. Bronze layout

```
<bronze-root>/
├── 20260524T120000Z/
│   ├── run.json                                manifest (CLI config,
│   │                                           account_dimensions, per-phase results) — NOT compressed
│   ├── positions/
│   │   ├── positions_summary.csv.zst           Overview view (all accounts in one CSV)
│   │   └── positions_dividend.csv.zst          DividendView (ex-date, yield, est. annual income)
│   ├── lots/                                   the positions phase's lot step (§8.3.1)
│   │   ├── index.json.zst                      every lot-eligible position, with the dump its
│   │   │                                       lots were fetched in and their record ids
│   │   └── lots.jsonl.zst                      every response of the step, one JSON line each:
│   │                                           positions and closed-positions queries, open-lot
│   │                                           table pages, closed lots
│   ├── activity/
│   │   └── activity_<YYYYMMDD>__<YYYYMMDD>.csv.zst one CSV per Custom-range window,
│   │                                           consolidated across accounts, Account Number
│   │                                           column inside.
│   ├── documents/
│   │   ├── <name-from-row-label>.pdf           statement PDFs (where served) +
│   │   │                                       per-year, per-account tax-form PDFs
│   │   │                                       (Consolidated 1099, 1099-Q, etc.) — NOT compressed
│   │   └── …
│   ├── balances/
│   │   └── balances.html.zst                   full-page DOM (no CSV export available;
│   │                                           per-account totals in
│   │                                           data-testid$='-totalaccountvalue-label')
│   ├── performance/
│   │   └── performance.html.zst                full-page DOM (no structured export;
│   │                                           return % surface only via rendered text)
│   ├── daf/                                    Donor-Advised Fund phase (§12); only when the
│   │   │                                       account selector lists a Fidelity Charitable section
│   │   ├── accounts.json                       giving-account roster — NOT compressed
│   │   └── <account_key>/                      one per giving account (sha256(acctNbr)[:16])
│   │       ├── account.json                    balance + pending buckets + establish date
│   │       ├── pool_balances.json              investment-pool positions (today's snapshot)
│   │       ├── grants.json / contributions.json / gifts.json
│   │       ├── pool_exchanges.json / adjustments.json   (unioned across active years)
│   │       ├── documents_index.json            listing metadata for the PDFs below
│   │       ├── exports/*.csv.zst               server-side CSV exports (corroborating)
│   │       └── documents/*.pdf                 statements, grant/contribution confirmations,
│   │                                           Form 8283 — NOT compressed
│   └── screenshots/                            only with `download --debug` / `--explore`
│       └── <ts>-<label>.{html,png}             per-landmark diagnostics for selector drift
│                                               (+ <ts>-<label>.dominv.json with --explore) — NOT compressed
├── 20260525T120000Z/
│   └── …
├── manual/                                     hand-dropped artifacts (documents that arrive out-of-band)
├── supplied-statements/                        statement PDFs supplied out-of-band (→ historical_position_snapshots + transactions + closed_lots, §4.5)
└── fidelity-web.db                             silver SQLite (default location)
```

(HTML/CSV shown as `.zst`; pre-compression dumps carry the plain
names, and both forms load — see **Bronze compression** below.)

**Bronze compression.** Each HTML/CSV artifact is zstd-compressed in
place as it lands (`collectorkit.compress.compress_best_effort`: atomic
tmp+rename, decompress-and-sha256-verify before the plain file is
unlinked, mtime carried over). HTML/CSV-shaped bronze compresses to a
small fraction of its raw size. The compressed forms are
`positions/*.csv`, `activity/*.csv`, `balances/balances.html`,
`performance/performance.html`, `lots/index.json`, `lots/lots.jsonl`,
any `documents/Statement*.csv` companions, and the DAF's
`exports/*.csv`. **PDFs are never compressed**
(already internally compressed; excluding them avoids spending CPU to
grow the file), nor is `run.json` (it must stay greppable — it is the
status-lifecycle handshake `prune` keys on), nor the `--debug`
`screenshots/` tree (debug artifacts `prune` owns).

Compression failures downgrade to a warning and leave the plain file in
place: every reader resolves the on-disk variant via
`compress.resolve_variant` (plain wins when both forms coexist), so a
half-adopted tree is a valid tree, not an error state.

Unlike cointracking — whose DuckDB loader streams `.csv.zst` natively,
so nothing is ever materialized — fidelity-web's silver is SQLite and
the loader parses HTML/CSV **in Python**, so the loader itself
decompresses (`compress.open_text`). That is why fidelity-web is a
**hybrid** collector (Docker image for the Camoufox `download`; a host
venv carrying `zstandard` for the host-side `load` / `recompress`; see
§5). The convergence guarantee: a `documents` row is keyed on the
DECOMPRESSED content (`content_sha256`, `size_bytes`) and the LOGICAL
name (`balances.html`, never `balances.html.zst`), and the activity
`source_sha256` is the decompressed hash — so `load --force` on a
compressed tree yields byte-identical silver to `load --force` on the
same tree uncompressed, and the `content_sha256` dedup still collapses
the same artifact across runs regardless of compression state.

Pre-compression run dirs are converted by the manual `recompress` verb
(thin wrapper over `collectorkit.recompress`: prune-grade safety
envelope, verify-then-unlink per file, byte accounting; reuses prune's
completeness predicate; never scheduled) — after a sweep, a
`load --force` rebuild must produce identical silver.

Everything in a run dir except `screenshots/` is a `load` input.
The captures are diagnostic-only and opt-in (`--debug`, implied by
`--explore`): a full-page DOM dump plus PNG at every navigation
landmark is far larger than the structured load inputs of the same
run. `prune` deletes them, along with non-complete dumps, under the
fleet rules in
[collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze).
A `--dry-run` creates no run dir at all.

Filename conventions:

- Activity / positions CSV filenames are content-keyed (date
  window or view name) — no account discriminator in the name.
  `run.json` keys `account_dimensions` by
  `sha256(account_external_id)[:16]`. It also lists the account
  numbers (`accounts_enumerated`, `accounts_in_scope`), and the
  loader maps a key back through them. So treat `run.json` as
  private, like the CSVs.
- Positions: TWO CSVs, one per view, **each containing all
  in-scope accounts**. Fidelity's positions Download exports the
  consolidated all-accounts view; per-account navigation does not
  filter the output. Account dimension lives in the CSV's
  `Account Number` column.
- Activity: one CSV per date-window, **each containing all
  in-scope accounts** (consolidated; account-selector state does
  NOT scope the export). Account dimension lives in the CSV's
  `Account Number` column, same shape as positions. Every run
  splits its `--lookback` window (default 90 days) into
  `MAX_ACTIVITY_WINDOW_DAYS` chunks and drives the page's Custom
  range once per chunk. The chunk is narrower than Fidelity's own
  per-export cap, for a correctness reason given in §8.4.2. One
  CSV per chunk, named `activity_<YYYYMMDD>__<YYYYMMDD>.csv`. A
  window reaching past Fidelity's retention is clamped (§8.4.3).
- Documents: the file name is built from the row's label (§8.5).
  A tax-form PDF can carry an account or agreement number in its
  name (from the label; not redacted, and bronze is gitignored).

`run.json` records the CLI config, account inventory, and
per-phase results (success + file paths, or per-failure error
strings).

### 2.1 Coverage, status and the exit code — three different questions

A run answers three questions that must not be conflated. Merge
any two, and a phase can fail run after run while every signal
reads healthy.

**`coverage` — did each phase get what it went for?** One entry per
phase the run *attempted*, always written, each with a `complete`
flag and a `gaps` list. The gaps list is written even when empty, so
an empty list is a positive statement of coverage rather than the
absence of a field — ubs-web's `csv_gaps` / `mt940_gaps` convention,
applied per phase. A gap is named the way ubs-web names one:
`YYYY-MM-DD..YYYY-MM-DD` for a window, otherwise whatever identifies
the attempt. A phase the run never requested has **no entry at all**,
so "not asked for" can never be read as "asked for and came back
empty". The account enumeration has an entry of its own, `accounts`,
which is a gap when the walk found no account (§3.5).

**`status` — did the walk finish?** `in-progress` at run-dir
creation, `complete` at the end, and it stays `complete` however the
phases fared. That is deliberate. `complete` is what keeps a dump
loadable and out of `prune`'s delete path, and a dump whose activity
phase failed still holds good positions, balances, documents and DAF
artifacts. Downgrading the status would hand all of that to prune and
block the positions load besides. Phase completeness and *dump*
completeness are different axes and live in different fields.

Each phase runs under `_run_phase`. An exception in one phase,
a navigation timeout for example, becomes a failed result in that
phase's own shape. The walk goes on to the later phases, writes the
manifest, and `coverage` shows the gap.

**The exit code — should a human be told?** `download` exits
`EXIT_PHASE_INCOMPLETE` (4) when any attempted phase has
`complete: false`, and 0 when every one of them covered its ground —
including a phase that legitimately had nothing to fetch. It is
emitted *after* the manifest is finalized, so the alarm never costs
the dump its loadability, and it is distinct from the credential (2)
and login (3) codes so a nightly summary tells "the session died"
apart from "a phase quietly died". The propagation chain carries it
unchanged: `entrypoint.sh` execs python, the wrapper execs `docker
run`, `wealthdb collect` execs the wrapper.

The loader adds guards of its own on the same reasoning. It skips a
dump whose `status` says it never finished; a dump with no status is
loaded. After each load, `validate` warns in three cases:

- positions-covering dumps keep landing while the retail positions
  table stops advancing;
- activity-covering dumps keep landing while the newest transaction
  stops moving. This catches the one case an exit code cannot: an
  export that succeeds but parses to nothing. It is a warning and
  never a gate, because a quiet account legitimately produces no
  transaction for weeks;
- a non-cash transaction has no `instrument_key`.

## 3. Identifier strategy

### 3.1 `account_external_id`

Fidelity uses **9-character account numbers** for brokerage /
trust / 529 accounts: nine digits, or one capital letter and eight
digits. The DAF has a 7-digit number. Surfaces:

| Surface | Format | Notes |
| --- | --- | --- |
| Account-selector `data-testid` | `NNNNNNNNN` or `ANNNNNNNN` (no dash) | `[data-testid="ap143528-accounts-selector-account-link-NNNNNNNNN"]`. The enumeration leaves out a link whose id has another form, with a warning that counts such links. |
| CSV exports (`Account Number` column) | `NNNNNNNNN` (no dash) | |
| Statement PDF header | `NNN-NNNNNN` (with dash) | Parser strips the dash on the way into silver |

**Canonical form: 9 characters, no dash.** Promoted as
`account_external_id`; the dashed form lives only in PDF payloads.
The statement and 1099 patterns read digits only.

The DAF's 7-digit id is the in-built exclusion criterion: walk()
auto-excludes any account whose id is not exactly 9 characters.

### 3.2 `instrument_external_id`

CUSIP when present, ticker otherwise. Fidelity's CSVs surface
CUSIP for bonds (9-char alphanumeric in the `Symbol` column) and
ticker for equities / ETFs / mutual funds. Money-market core
positions use Fidelity-internal codes (`CORE_X**` and similar; the
asterisks are footnote markers, not part of the ticker). 529-plan
positions use plan-internal codes (e.g. `XXX######` for state
529-plan target-date sleeves).

The gold adapter also reads the CUSIP the lots state for each
instrument (`instrumentCUSIPs`, wealthdb/internal/silver/fidelity/lots.go).

Some activity exports leave `Symbol` blank for a security and name it
only in the `Action` text, by CUSIP. The loader then takes the
transaction's `instrument_key` from that text:

- a CUSIP in parentheses after the security's name
  (`YOU BOUGHT <name> (<CUSIP>) (Cash)`), the last valid one when
  there are several;
- else a bare CUSIP right after a trade or income verb
  (`YOU BOUGHT <CUSIP> (Cash)`).

A token counts only when its check digit is valid. The activity id
hashes no security column (§3.3), so reading the CUSIP moves no id.
Each load also fills rows loaded before with a blank `Symbol`
(`_fill_instrument_keys`). A row whose text names no security keeps a
NULL `instrument_key`.

### 3.3 `transaction_external_id`

Fidelity activity CSVs do NOT carry a stable per-row identifier
across exports. `activity_id` is a deterministic SHA-256 prefix
over the row's economic columns (account, timestamp, kind,
quantity, price, amount, settlement date) plus a per-file
occurrence index. The text columns, the `Symbol` cell and the
source-file hash are deliberately excluded: they vary between exports
and would split one transaction into two rows. Fidelity fills `Symbol`
in one export and leaves it blank in another, naming the security only
in the Action text (migration 0014). Silver-internal only; gold
does not attempt cross-source per-row matching on it.

### 3.4 Trust and personal accounts

Silver has no owner column. A trust account and a personal one differ
by the account selector's portfolio label, captured by
`enumerate_account_dimensions()` (§3.5), and by the `portfolios.kind`
silver classifies it into (§4.4). The label is stable across logins:

- `Authorized` → `trust_managed`; the gold adapter gives it a trust
  tax wrapper.
- `Education` → `529`.
- `Fidelity Charitable® Giving` → `daf`, ingested by the DAF phase
  (§12); the retail phases exclude it by account-id length.

### 3.5 `account_dimensions` capture

At the start of every walk, before any phase runs, the walk reads the
account-selector's `<section aria-label="<portfolio>">` blocks
to capture three dimensions per account:

- `portfolio` — the section's `aria-label` (e.g. `Authorized`,
  `Education`); silver classifies it into `portfolios.kind`
  (§4.4). Mirrors UBS PSN's `relationship_id`
  dimension: a single login, multiple parallel ownership
  contexts.
- `nickname` — the user-visible link text inside each
  `apex-kit-web-link`, with the account id
  stripped (so e.g. a display name
  `<Nickname> NNNNNNNNN , balance: $...` becomes just `<Nickname>`).
  Several accounts can share one nickname; `account_id` tells
  them apart.
- `account_id` — the account number from the `data-testid`
  (`ap143528-accounts-selector-account-link-<id>`, §3.1).

Persisted in `run.json` under `account_dimensions`, keyed by
`account_key(account_id)`. `accounts_enumerated` in the same file
maps a key back to its number.

A walk that enumerates no account still runs its phases. `coverage`
then has an `accounts` entry with the gap `no account enumerated`, so
the run exits 4, and the loader holds the dump's positions back
(§12.3): with no account the lot step walks nothing and the DAF phase
is not attempted.

## 4. Silver schema

Materialized in `migrations/0001_initial.sql`, evolved by numbered
migration files in the same directory. The loader (`load.py`)
applies any pending numbered migration on every run, so silver
databases always conform to the latest schema.

### 4.1 Tables

| Table | Archetype | PK | Promoted columns |
| --- | --- | --- | --- |
| `schema_meta` | meta | `silver_schema_version` | `applied_at` |
| `dump_runs` | meta | `snapshot_at` | `silver_schema_version`, `run_dir`, `mode`, `activity_since`, `activity_until`, `positions_present`, `activity_present`, `documents_present`. A `*_present` flag says the phase left artifacts in the dump. `positions_present` is 0 for a dump whose positions the completeness gate held back (§12.3). |
| `portfolios` | snapshot | `(snapshot_at, portfolio_external_id)` | `kind` (`529` / `trust_managed` / `daf` / `other`); rest in `payload` |
| `accounts` | snapshot | `(snapshot_at, account_external_id)` | `portfolio_external_id`, `nickname`, `management_style`; rest in `payload` |
| `positions` | snapshot | `(snapshot_at, account_external_id, instrument_key)` | `description`, `quantity`, `last_price`, `current_value`, `cost_basis_total`, `average_cost_basis`, `type`, `currency`, `asset_class`, `is_core_position`; dividend-view fields (`ex_date`, `amount_per_share`, `pay_date`, `distribution_yield`, `sec_yield`, `est_annual_income`); rest in `payload` |
| `transactions` | event | synthetic `activity_id` (SHA-256 prefix over the row's structural columns + a per-file occurrence index; §3.3 — file-independent so overlapping windows collapse) | `timestamp`, `account_external_id`, `kind`, `instrument_key`, `quantity`, `price`, `amount`, `settlement_date`, `currency`, `source_sha256` |
| `documents` | event | `content_sha256` | `snapshot_at` (first observation), `file_path`, `file_name`, `size_bytes`, `doc_kind` (`statement` / `tax_form` / `balances_html` / `performance_html`, or a `daf_*` kind, §12.3), `file_format`, `tax_year`, `account_external_id` |
| `historical_position_snapshots` | snapshot | `(as_of_date, account_external_id, description)` | `instrument_key` (cross-walked from `positions.description` when available; NULL otherwise), `quantity`, `price`, `market_value`, `percent_of_total`, `cost_basis` and `unrealized_gain_loss` (USD as printed; supplied statements only, NULL where the statement states none), `currency`, `source_sha256`; rest in `payload`. Populated from three PDF archives — scraped 529 statements (`pdf_parsers.parse()`), statements supplied out-of-band under `<bronze-dir>/supplied-statements/` (`pdf_parsers_supplied.parse()`), and the DAF's Giving Account statements (`pdf_parsers_daf`). See §4.5. |
| `closed_lots` | event | synthetic `lot_id` (content plus an occurrence index within the document) | `document_kind` (`form_1099b` / `statement` / `closed_positions`), `account_external_id`, `tax_year`, `form_prepared`, `security_name`, `instrument_key`, `cusip`, `action`, `quantity`, `acquired_date` (ISO, or the form's own `Various` / `Unknown`), `disposed_date`, `settlement_date`, `proceeds`, `cost_basis`, `accrued_market_discount`, `wash_sale_disallowed`, `realized_gain_loss`, `fees`, `federal_tax_withheld`, `term` (`SHORT` / `LONG`), `covered`, `form_8949_box`, `specific_share_id`, `corrected`, `currency`, `source_sha256`; rest in `payload`. One row per realized lot as a source states it: the Form 1099-B lots of a Consolidated 1099 (§4.6), the sales of a supplied statement (§4.5), and the positions page's closed lots for a tax year (§8.3.1). The names and values match schwab-web's `closed_lots`. The same sale in two sources stays twice. Gold keeps every row and marks one kind per account and tax year as primary: the 1099-B, else the closed positions, else the statements. A statement sale has no `tax_year`, so gold takes its settlement year. A sale that settled in January after a December trade takes December's year, read off the 1099-B or the closed positions. |
| `open_lots` | snapshot | `(snapshot_at, account_external_id, instrument_key, lot_index)` | `cusip`, `quantity`, `unit_cost`, `cost_basis`, `acquired_date` (ISO), `unrealized_gain_loss`, `current_value`, `term` (`SHORT` / `LONG`), `covered` (not stated; NULL), `currency`, `source_sha256`; the printed cells in `payload`. One row per open lot, as the positions page's lot table prints it (§8.3.1). `snapshot_at` is the dump that fetched the table; an unchanged position keeps the rows of its last fetch. Gold gives a position the lots of its latest fetch while their quantities and costs still sum to the position's. A lot carried past its fetch has no market value, and keeps its term only while that cannot have changed. |
| `stated_periods` | snapshot | `(period_end, account_external_id, source_sha256)` | `period_start`, `beginning_value`, `ending_value`, `accrual`, `net_additions` (signed: in positive), `net_gain`, `income`, `fees` (positive), `currency`; the cells as read in `payload`. One account's period summary as a document states it; NULL where it states nothing. fidelity-web writes no row; the svb month-end workbook fills it in svb's brokerage DB. |
| `document_derivations` | meta | `(content_sha256, scope)` | `generation`, `derived_at`, `row_count`. Which generation of a document parser read each document a pass has read, and the rows it gave (`collectorkit.derivations`) — the same namespace the parse cache is keyed on. See §4.5. |

Notes:
- `currency` defaults to `'USD'` on both `positions` and
  `transactions`. Fidelity US is USD-only today; the column is
  load-bearing the day a foreign-fund holding shows up.
- `asset_class` is the loader's best-effort classification from
  the Symbol shape: `money_market` / `bond` / `plan_fund` /
  `mutual_fund` / `equity`. See §4.3.
- `is_core_position` is `1` for money-market core sweep funds.
  Bronze emits these with a `*` / `**` suffix on the Symbol
  column; the loader strips the suffix so `instrument_key` joins
  cleanly across `positions` and `transactions` and promotes the
  channel signal to this flag. See §4.3. Gold reads a core position
  as the account's cash. Its `sec_yield` (a fraction) is that cash's
  credit rate, from the dividend view's "SEC yield as of" day.

### 4.2 Snapshots vs events

`portfolios`, `accounts`, `positions` follow the snapshot
archetype: PK begins with `snapshot_at`, INSERT OR REPLACE per
load. Every dump's view of the master data is preserved.

`transactions` follows the event archetype: idempotent INSERT
OR REPLACE on the synthetic `activity_id`. The ID is derived
purely from the row's structural columns (§3.3) plus a per-file
occurrence index — **not** from the
source-file sha256 or the CSV row index, both of which vary
between download windows. This is what lets the same transaction
re-downloaded across overlapping windows / repeated runs collapse
onto one row. The per-file occurrence index preserves genuinely-
repeated identical rows within a single export (e.g. two same-day,
same-amount fills): every file covering a given day sees that
day's complete row set, so the Nth identical copy is assigned the
same occurrence index in every file.

`documents` follows the event archetype: PRIMARY KEY on
`content_sha256` so the same PDF / HTML across multiple dumps
collapses to one row whose `snapshot_at` is the first dump that
observed it. PDF regeneration (same logical doc, different bytes)
is unverified (§11.1).

### 4.3 Cash routing + asset_class

Fidelity surfaces money-market core positions (`CORE_X`, `CORE_Y`,
`CORE_Z`, similar) as ordinary rows on the positions CSV with a
`*` or `**` suffix on the Symbol column — a channel signal
marking the cash-sweep core. The loader **strips** the suffix
on the way into silver and promotes the signal to a separate
`is_core_position INTEGER` column. Without this normalization the
same fund would have two identities across tables (`CORE_X**` in
positions, `CORE_X` in transactions); with it, `instrument_key`
joins cleanly.

`asset_class` is the loader's best-effort classification of the
Symbol shape into a small enum:

| `asset_class`  | Heuristic                                        | Example          |
| --- | --- | --- |
| `money_market` | `is_core_position = 1`                           | `CORE_X`          |
| `plan_fund`    | `[A-Z]{3}[0-9]{6}` (529 plan investment option)  | (3-letter prefix + 6-digit code) |
| `bond`         | 9-char alphanumeric, trailing digit (CUSIP-9)    | (8-char base + check digit) |
| `mutual_fund`  | 5-char ticker ending in `X` (industry convention) | `FXAIX`         |
| `etf`          | word-boundary `ETF` in the Description (Fidelity groups ETFs with stocks; the security name is the only signal — the boundary keeps N-ETF-LIX out) | `SPY` "S&P 500 ETF" |
| `equity`       | default fall-through (stocks, ADRs, name-shy ETPs) | `AAPL`          |

The classifier is order-sensitive: `plan_fund` is checked before
`bond` because the plan-fund shape is a stricter subset of
CUSIP-9. Anything Fidelity adds in the future that does not match
the above falls into `equity` — the wealthdb config's
`instrument_overrides` pins the class of any holding the shapes
misjudge (e.g. an exchange-traded commodity trust whose name
never says "ETF"). The gold adapter further refines `etf` rows
by underlying exposure (crypto / metal / bond ETFs leave the
`etf` bucket — see wealthdb docs/DESIGN.md §6.8).

The `Type` column on `positions` carries `Cash` / `Margin` — that is
the account margin bucket, NOT an instrument category; it stays
promoted separately on `positions.type`. An account can hold one
security in both buckets, one row each. The holding then loads as one
row: quantity, current value, cost basis total and estimated income
add up, the average cost is the summed cost over the summed quantity,
and `type` is NULL. Its payload keeps the rows of each view as a list.
The open lots of both positions load under the holding, numbered on.

The `wealthdb` gold adapter re-routes money-market positions per its
per-broker convention.

### 4.4 Portfolio classification

Fidelity's account selector renders accounts under labeled
groups (`<section aria-label="…">` blocks). `download.py`
captures the label as `portfolio` on each account_dimensions
entry. The loader maps the literal label to a stable `kind`:

| Selector label | `portfolios.kind` |
| --- | --- |
| `Education` | `529` |
| `Authorized` | `trust_managed` |
| anything else | `other` |

`accounts.portfolio_external_id` is the literal label (so gold
can re-derive the mapping if it wants a different taxonomy);
`portfolios.kind` is the loader's normalized classification.
Any future Fidelity group label drops cleanly into `other`
without a schema change.

`accounts.management_style` is derived from the same `kind` —
silver pins what is structurally implied without needing per-
account UI signals (Fidelity emits none — see §11.6):

| `portfolios.kind` | `accounts.management_style` |
| --- | --- |
| `529`            | `automated`                 |
| `trust_managed`  | `discretionary`             |
| `other` / NULL   | NULL                        |

A Fidelity 529 is `automated`, not `self_directed`: the plan offers
only percentage-wise allocation across a small menu of funds and
age-based strategies — a model portfolio, not free security
selection (migration 0006).

### 4.5 Historical reconstruction — three PDF sources

`historical_position_snapshots` is populated from **three distinct
statement-PDF archives**, each with its own parser, all feeding
the same silver table — the two below, plus the Donor-Advised
Fund's Giving Account statements (`pdf_parsers_daf`; see §12.3):

**(a) Document-center statements — auto-scraped.** Fidelity's *web
document center* exposes monthly / quarterly statement PDFs for the
account groups it serves statements for, such as 529 plan accounts.
`download.py` scrapes these into
`<dump>/documents/Statement_<period>.pdf`, parsed by `pdf_parsers.parse()`.
`load.py` sends every statement through the run's parse pool
(`collectorkit.parsecache.ParsePool`), because PDF text extraction is
CPU-bound. The SQLite inserts stay on the main thread.
The cross-walk from the human-readable fund description to an
`instrument_key` queries the live `positions` table per (account,
description); when the fund has not appeared in any live snapshot
yet the row lands with `instrument_key` NULL and the description
preserved for downstream resolution. The engine's adapter links such
a row to the key the rest of the silver uses. It reads the ticker the
statement prints, else the name a live position, a trade or a keyed
statement row carries. From a corporate action's day, it takes the key
the action moved the shares to. A row it cannot settle to one security
keeps a synthetic key
([histlink.go](../../wealthdb/internal/silver/fidelity/histlink.go)).

**(b) Supplied statements — sourced out-of-band.** An account group
the web document center serves no statements for can still have
statement PDFs supplied out-of-band and dropped in. These use a
different layout (`pdf_parsers_supplied.py`) and are loaded from a
directory rather than the scraped dump tree.

They carry three things. **Holdings** rebuild the position
archive (`historical_position_snapshots`), with each holding's cost
basis and unrealized gain or loss as printed. A bond's holding also
keeps its terms in `payload`. **Account-level activity**
goes to `transactions`: the statement's `Withdrawals`, `Deposits` and
`Fees and Charges` sections — wires, checks, tax payments and
account fees. The scraped activity feed omits these rows, and for
the era before the first scrape the statement is the only source.
The feed's own `REDEMPTION FROM CORE ACCOUNT` row books the cash
being RAISED for such a payment but never the payment. **Sales** go to
`closed_lots` (`document_kind = 'statement'`): each sale the
`Securities Bought & Sold` section lists, with its printed basis,
transaction cost (`fees`) and amount, the term and gain or loss
printed under it, and the `s` that marks Specific Share
identification. The section prints a settlement date and no trade or
acquired date, so a sale row has only `settlement_date`. The price
stays in `payload`, because a bond prints it in percent of par.
The text extraction drops an empty cell, so a sale with a blank basis
or a blank transaction cost prints one figure between price and
amount. The row's arithmetic tells which one it is: quantity × price
+ transaction cost = amount. A bond's price is read in percent of par,
and its amount can add accrued interest. When both readings close
equally well, a figure that lowers the amount is the transaction
cost, since a basis is never negative. A figure no reading places
stays NULL, so a transaction cost never lands as a basis. A
sale whose lots span both terms prints one gain line per term; its
`realized_gain_loss` is their sum and its `term` NULL, with the lines in
`payload`. A sale and the `Cancelled Sell` that reverses it on the
same statement are both left out.

A bond's terms come from the metadata line below its row
(`FIXED COUPON MOODYS Aa2 S&P AA- SEMIANNUALLY CUSIP: …`). It gives
`coupon_kind` (the word before COUPON), `rating_moodys`, `rating_sp`
and `rating_fitch` (the grade after each agency) and `coupon_frequency`,
each as printed. The row's coupon column gives `interest_rate`, a
number of percent. A metadata line wrapped over two lines reads whole,
also where a boilerplate line stands between it and the row. The search
for a row's CUSIP stops at the next holding's row, so a row with no key
of its own never takes its neighbor's CUSIP or terms. Gold's yield pass
reads these keys (wealthdb docs/YIELD.md §3).

Everything else the statement prints under Activity is deliberately
left alone, because the feed does carry it: dividends and interest,
the corporate actions under `Other Activity In` / `Out`, the
inter-account journals under `Exchanges In` / `Out`, and the purchases
under `Securities Bought & Sold`.

Two rows for one event are avoided twice over. Within the statement
archive an id derived from the row's own content converges the
monthly and the year-end statement (the year-end repeats the whole
year). Against the scraped feed, a statement row is dropped when the
feed already carries the same account and the same **signed** amount to
the cent. The feed row must lie within three days, or fourteen for a
fee. A fee is dated when it is assessed and debited later. Each feed row
absorbs at most one statement row. The amount is signed because a
`+450.00` redemption and the `-450.00` fee it funds are not the same
event.

> **Reproducible-from-bronze.** The supplied PDFs default to
> **`<bronze-dir>/supplied-statements/`** — *under* the bronze tree —
> precisely so `load --force` (which wipes silver and rebuilds from
> bronze) re-ingests them automatically. Do not move the default
> outside bronze: sourcing them from an arbitrary external dir
> reachable only via `--supplied-statements-dir` means every `--force`
> rebuild or flag-less nightly reload silently drops that entire
> history, since it would live only in silver with nothing under
> bronze able to rebuild it. Bronze residency is what upholds the
> "silver is reproducible from bronze alone" invariant that
> `silver.reset()` depends on. The flag still works as an override.
>
> A misfiled PDF (a statement for an unrelated account) is rejected by
> a page-1 **signature** check — a substring (the account registration)
> that must appear in the document. The signature is read from `--statement-signature` or, when
> omitted, the first line of **`<supplied-statements-dir>/signature.txt`**
> so the registration (PII) stays in the local data dir, never in
> argv / shell history / a committed orchestration script.

An account that appears in historical statements but in no live
download gets a placeholder `accounts` (+ `portfolios`) master row.
The loader synthesizes it at the account's last historical
`as_of_date`, so gold's historical-account projection has something
to join against. Gold then ends the account at the first later
snapshot that reports again the accounts it was last reported with,
once the source has run one and a half of the account's cadences past
it, else once the source has run for a year past it
([wealthdb/docs/DESIGN.md](../../wealthdb/docs/DESIGN.md) §10.7).

#### 4.5.1 A re-parse replaces its rows

The three statement passes key their rows on text read off the page: a
holding's description is part of the `historical_position_snapshots`
primary key, and an activity row's description is inside its
`activity_id`. Editing a parser therefore re-keys the rows it
produces, and `INSERT OR REPLACE` has nothing left to replace — the
old rows simply stay beside the new ones, and silver holds both
copies of the same holding or the same payment. The scraped feed
avoids this by keeping every text column out of its id (§3.3).

Each pass therefore drops what it is about to re-derive, at whichever
grain that family of rows can be named at:

- **Activity rows** — scope-wide, when the supplied pass's generation
  has moved. The `stmt_` id prefix names exactly the rows
  the supplied pass writes, so nothing escapes the purge, including a
  row whose statement has since left the tree. The purge is held until
  the first statement has actually parsed: spending it ahead of the
  walk would empty the ledger on a run where PDF extraction broke and
  then re-derive nothing. Unspent it leaves the older records in place,
  so the next load tries the whole thing again.
- **Holdings rows** — per document, every time the document is
  re-parsed. Three passes share that table and only `source_sha256`
  says which PDF a row came from, so the document is the largest
  scope that can be named without reaching into another pass. The
  residual: a row whose last writer was a statement since removed
  from bronze keeps that statement's sha, so the statement still
  present will not delete it. `load --force` is the repair.
  When the 529 or the DAF statement parser changes, the next load
  re-parses that pass's statements in every dump loaded before, oldest
  first, and the supplied pass re-parses its statements on every load.
  A statement cross-walks to the positions its own dump's load had
  seen, so a re-derived row is the row `load --force` writes.
- **Closed lots** — by `document_kind`, which names the pass that
  wrote them. The supplied pass drops its `statement` rows together
  with its activity rows, under the same held purge. The 1099 pass
  (§4.6) keeps its own generation; when it moves, the pass reads every
  dump in bronze again and drops its `form_1099b` rows once the first form
  has parsed.

A document is dropped only once its parse has **succeeded**. One that
fails to parse, fails its signature guard or fails reconciliation
keeps whatever it wrote before — stale rows beat no rows when nothing
can re-derive them.

Each pass records each document it has read in `document_derivations`
(`collectorkit.derivations`): its scope, the parser generation and the
rows it gave. A statement that fails reconciliation or its signature
guard is recorded with none. A parse that fails leaves the document's
rows as they are:

- The supplied pass records nothing for it. It reads every PDF at each
  load, so it tries such a document again then.
- A dump pass records it with no rows. The 1099 pass does the same for
  a copy whose account, tax year or prepared date it cannot read. A
  dump pass tries such a document again once its parser moves, also
  when no document of its scope ever parsed.
- A re-derivation in which no document parses records no failure. The
  older records stay, and the next load tries again.

A generation has moved when a document of its scope is recorded under
another one. Once a pass has re-derived every document it can still
read, it drops the records of its scope left under another generation.
They are documents gone from bronze, whose rows stay, and the supplied
statements that did not parse.

The generation itself is not hand-maintained: it is the namespace the
parse cache is already keyed on. It holds three things:

- the parser's code: `collectorkit.srcfp.parser_fingerprint` of the
  parser module's first-party import closure;
- the extraction: `collectorkit.extract.extraction_key` of the engine
  that reads the kind, with its arguments and versions;
- for the supplied statements, the signature guard.

A parser module reads an extracted document and imports nothing that
extracts. `pdf_readers.py` does the extraction and keeps each document's
text and words in the `extract/` directory beside the parse cache. So a
parser edit re-parses from there without opening a PDF, and an engine
upgrade reads every PDF again.

### 4.6 Tax-form structured data

Fidelity's Consolidated 1099 is available as **PDF only** from
the Tax forms sub-page. Every download anchor carries an aria-label
ending in ` (pdf)`; no CSV or XML variant is offered. Silver
stores the PDFs in `documents` keyed by `content_sha256` with
`doc_kind='tax_form'`. `tax_year` is set when the file name
states it (`<YYYY>-<nickname>-<NNNN>-Consolidated-Form-1099.pdf`);
the `Consolidated_Form_1099__<n>.pdf` naming states none. The 1099
pass below reads each copy's account and tax year off the form and
fills the copy's `account_external_id` and `tax_year` where the row
holds NULL. A year the file name states stays. A column the form does
not state stays NULL.

The Form 1099-B pages are parsed into `closed_lots`
(`document_kind = 'form_1099b'`, `pdf_parsers_1099.py`): one row per lot
with its quantity, acquired and sold dates, proceeds, cost basis,
accrued market discount, wash sale loss disallowed, gain or loss and
federal withholding. The section a lot prints under names its Form
8949 box (A, B, D, E), and with it the term and whether the basis is
reported to the IRS (`covered`). A section whose term is unknown names
no single box.

The form leaves an empty cell blank rather than printing a zero, so
two rows can print the same number of figures in different columns.
The parser therefore reads placed words, not text, and assigns each
figure to the column whose box label (`1d`, `1e`, `1f`, `1g`,
`Gain/Loss`, `4`) it sits under.

**One form, many copies.** Fidelity re-renders a Consolidated 1099
on every download: the same form arrives in each dump with new bytes,
so the documents table holds one row per copy and a form cannot be
keyed on its sha. The pass keys a form on its account and tax year,
both read off the form, and keeps the copy prepared latest (the page
footer's date). A corrected form is prepared later than the original
and so replaces its lots. Of the copies prepared the same day, the
first one loaded stays, so a `load --force` keeps the copy the
routine loads kept. Each copy is first read only far enough to
learn which form it is; the lots are parsed for the copy kept, and
only when it is newer than the one silver holds. The pass reads the
dumps a load ingests, or every dump in bronze when its parser
generation has moved (§4.5.1).

### 4.7 Balances + Performance pages

Two surfaces beyond positions / activity / documents. Neither has a
structured export, so the walk saves the rendered page and silver
indexes it in `documents` (`balances_html` / `performance_html`).

- **Balances** — per-account totals sit in
  `data-testid$='-totalaccountvalue-label'` elements. The actions
  menu offers 'Create Balance Letter', 'Print' and 'Glossary of
  terms'. The letter is a multi-step wizard (letter type → accounts
  → Generate → PDF) whose letters are eligibility artifacts, not a
  snapshot of the balance table, so the walk never opens it.
- **Performance** — a Highcharts SVG plus collapsible tiles of
  return percentages and benchmark deltas. The only download-shaped
  action is "Print". Most return metrics are derivable from
  positions + activity, so the missing export costs little.

## 5. Architecture: one-shot model

**Fidelity binds its session to the Firefox-process lifetime.**
After a successful login writes the profile dir, closing Camoufox
and reopening the same profile dir lands on a signin redirect.
Fidelity treats the cookie as dead even though the file persists.
The [schwab-web session model](../schwab-web/README.md#session-lifecycle)
is the same.

Consequence: **login and scrape share one continuous Camoufox
process.** The sibling-tool "login mints `storageState.json`,
download reuses it across runs" pattern (UBS, Swissquote) does
not apply.

`wealthdb collect fidelity-web download` is a one-shot:

```
wealthdb collect fidelity-web download [flags]
    → docker spawn → Camoufox launch
    → IUA accept (if non-US locale) → signin
    → MFA auto-skip via device-trust cookie, or stdin prompt
    → walk(): positions / activity / documents / balances / performance
    → logout (best-effort) → Camoufox teardown → exit
```

The wrapper mounts `$HERE:/app` so edits to `download.py` on the
host land in the next container spawn — no image rebuild during
iteration. The device-trust cookie suppresses MFA across spawns
for ~30 days, so iteration on the walk phases does not burn MFA
pushes.

**Hybrid: Docker `download`, host-venv `load` / `prune` /
`recompress`.** `download` needs Camoufox + Xvfb, so it runs in the
image. The file-only verbs never touch a browser. They run on a host
venv that the `.host-venv` marker tells the Makefile to build, which
carries `zstandard` and `pdfplumber` for `load` (§2). Running
host-side bypasses the single-writer safety guard, so a `load` can
run while a `download` container is mid-flight. The wrapper runs them
via `host_python` (`shared/wrappers/host-lib.sh`).

### 5.1 Session timeout

**Fidelity's idle timeout is about 15 minutes.** Each run is bounded
by login + walk + logout, so this matters only when the session sits
idle that long, such as at a human-paced 2FA prompt. A phase whose
page never loads fails on its own and the later phases still run
(§2.1). The documents phase reads a landing outside the portfolio
and document-center hosts as a session timeout. The DAF hop does the
same for a bounce to the sign-in page.

### Build

```sh
make build-fidelity-web    # the Docker image and the host venv
make test-fidelity-web
```

fidelity-web is a hybrid collector. `download`, `vnc-login` and
`explore` run in the Docker image. `load`, `prune` and `recompress` run
on a host venv built from `requirements.txt`.
`wealthdb collect fidelity-web build` builds the image alone, once its
base images are built. The image builds on the shared
`wealthdb/base-camoufox`
([`shared/images/base-camoufox.Dockerfile`](../../shared/images/base-camoufox.Dockerfile)),
which pins Camoufox and the Playwright release that matches it.

## 6. Anti-bot configuration (Camoufox + behavioral mimicry)

The working config: **Camoufox + `os="macos"` + `humanize=True` +
`geoip=True`**, headed against Xvfb. This combination gets the
login flow past Akamai Bot Manager (Fidelity's bot-detection
vendor). The configurations and their results at credential submit:

| Rung | Configuration | Result |
| --- | --- | --- |
| 1 | Vanilla Playwright Chromium | Akamai blocks credential submit (`dom-system-error-header` "Sorry, we can't complete this action right now"). |
| 3a | Camoufox + `os="macos"`, no behavioral mimicry | Same block. The static fingerprint stack alone is not enough. |
| 3b | + `humanize=True` (cursor trajectories) + `geoip=True` (locale/tz match egress IP) + **one initial VNC-driven login** to seed the Akamai trust cookie | Works. Subsequent auto-driven logins (CLI-MFA or auto-MFA-skip via device-trust cookie) succeed. |

The first-ever login on a fresh profile dir requires the VNC
handoff — clicking "Log in" by hand in a VNC client generates
real Firefox-sourced mousedown/mouseup events that satisfy
Akamai's behavioral-score gate. Once Akamai's trust cookie is
in the profile dir, automated clicks on the button work fine.

`vnc-login` (the `--vnc` flag) drives this: it pre-fills the
credentials, prints a READY banner, and polls for the post-auth URL
while the login + 2FA are completed by hand over VNC. The wait
defaults to five minutes (`--mfa-timeout 300`).

## 7. Login + MFA flow

Default flow (`wealthdb collect fidelity-web download`), assuming a profile
dir that already has Akamai trust + Fidelity device-trust
cookies:

1. Launch Camoufox (rung 3b).
2. Navigate to `https://digital.fidelity.com/prgw/digital/signin/`.
3. Detect either signin form (US locale) or International Usage
   Agreement interstitial (non-US locale, when geoip=True trips
   it); click "I Accept" on the IUA if served.
4. Fill `#dom-pswd-input` with `FIDELITY_WEB_PASSWORD`. Username field
   varies by device-known state (text input vs `<select>`); the
   script tries both paths.
5. Click `#dom-login-button`.
6. Either:
   - Device-trust cookie suppresses MFA → straight to post-auth.
   - 2FA prompt (TOTP-style 6-digit code in
     `#dom-totp-security-code-input`) → prompt on stdin, fill,
     submit.
7. Wait for the post-auth URL prefix
   `https://digital.fidelity.com/ftgw/digital/portfolio/` to
   appear. `live_url()` reads `location.href`, because Playwright's
   cached `page.url` can miss a redirect under Camoufox.
8. Run `walk()` for the requested mode(s).
9. Best-effort `logout()` (click visible Log Out link).
10. Camoufox context teardown → process exit.

`--no-trust-this-browser` skips ticking the "Trust this browser"
checkbox at the 2FA page, so the next run meets the code prompt
again.

`--check` loads the profile dir and navigates to the post-auth
landing without re-logging — reports session ALIVE / DEAD,
skips walk + logout.

`--vnc` (via the `vnc-login` subcommand, or directly) pre-fills
the credentials but waits for Log In to be clicked by hand over
VNC. After the post-auth URL lands, the walk runs as normal (or
`--mode none` skips it for a profile-dir-seed-only flow).

## 8. UI surface map

The URLs and selectors below mirror the constants in `landmarks.py`.

### 8.1 URLs

| Page | URL |
| --- | --- |
| Signin SPA | `https://digital.fidelity.com/prgw/digital/signin/` |
| Post-auth landing | `https://digital.fidelity.com/ftgw/digital/portfolio/summary` |
| Positions SPA | `https://digital.fidelity.com/ctgw/digital/positions/poswebex/client/` (the collector loads the wrapper URL at `/ftgw/digital/portfolio/positions` which routes through) |
| Activity & Orders | `https://digital.fidelity.com/ftgw/digital/portfolio/activity` |
| Documents hub | `https://digital.fidelity.com/ftgw/digital/portfolio/documents` — 302s to the Enterprise Document Center at `https://digitalservices.fidelity.com/navigate/ent-documentcenter/statements` (a **different host**). The documents phase accepts that host as a valid landing (`DOCCENTER_PREFIX`); any landing outside this host and the portfolio pages is treated as a session timeout. |
| GraphQL endpoint | `https://digital.fidelity.com/ftgw/digital/portfolio/api/graphql` (not used; §11.2) |

### 8.2 Login

| Element | Selector |
| --- | --- |
| Username (returning-device dropdown) | `#dom-select-username` (native `<select>` with `value="default"` = "Enter different username") |
| Username (fresh-device text input) | `input#dom-username-input`, then `input[autocomplete~=username]`, then the older ids. **`~=`, not `=`** — the attribute is a space-separated token list (`autocomplete="username webauthn"`), so an exact match misses it the moment Fidelity adds a token |
| Password | `#dom-pswd-input` |
| Submit | `#dom-login-button` |
| 2FA code | `#dom-totp-security-code-input` |
| Trust-this-browser checkbox | `<input type=checkbox id="dom-trust-device-checkbox">` — must click the `<label for="dom-trust-device-checkbox">` (input is intercepted by the PVD label overlay) |
| IUA accept | `a.accept-link` (calls `javascript:acceptAgreement()`) |

**A credential that does not land is never submitted.** Both fields
are filled and then READ BACK, and re-filled if the value did not
stick: these are PVD web components, and the framework can overwrite a
value when it hydrates, leaving the field empty while `Locator.fill`
reports success. `click_login` checks both fields once more before
submitting, because the re-render that empties one can happen between
the two fills.

That guard is a safety rule, not tidiness. A blank submit is not a
no-op — Fidelity counts it as a failed sign-in attempt, so a run that
makes one nightly walks the account toward a lockout while reporting
only that no post-auth URL appeared within 15s. A drifted username
selector produces exactly that, and its symptoms read like anti-bot
blocking. A last-resort branch fills the first visible text input and
names itself in the log. A run that fills through it has a drifted
selector and is one render away from filling the wrong box.

### 8.3 Positions

| Element | Selector |
| --- | --- |
| Account selector container | `[data-testid="ap143528-accounts-selector-container"]` |
| Per-account link | `[data-testid="ap143528-accounts-selector-account-link-<ID>"]` |
| All-accounts toggle | `.acct-selector__all-accounts` |
| Preset-view dropdown (native `<select>`) | `[data-testid="preset-views-dropdown"] select` — values: `Overview`, `DividendView`, `FundPerfView`, `ClosedPositionsView`, `MyView`, `EditMyView` |
| Kebab menu (download trigger) | `[data-testid="kebab-menu"]` |
| Download menuitem | matched via `role=menuitem[name=/download/i]` after kebab open |

**Per-account navigation does NOT filter the positions CSV.**
The all-accounts view's Download exports a consolidated CSV with
rows for every visible account. Two CSVs per scrape (one per
preset view); account dimension lives in the `Account Number`
column.

**CSV header drift.** Fidelity has shipped the positions-CSV headers
in title case and in sentence case (`Account Number` /
`Account number`, `Last Price` / `Last price`, …), and the dividend
view's yield columns with `yield` or `rate` spellings. The download
side cannot see such a change: files keep landing and `run.json`
reports ok. An exact-name lookup would read the re-cased file as
empty. So the loader resolves every positions and activity column
case-insensitively (`_row_ci`) and accepts both spellings.
`validate()` warns when positions-covering dumps keep landing while
the retail positions table stops advancing (§2.1). A `load --force`
rebuild recovers such a gap from bronze.

#### 8.3.1 Open and closed lots

The positions page opens a position's lot table from a JSON API under
`/ftgw/digital/positions/poswebex/api/`. The lot step of the
positions phase (`scrape_lots`) calls that API the way the page does,
after the Positions CSVs. Each query runs as `fetch` inside the page,
so it leaves through the browser's own network stack, with its TLS
fingerprint and the bot manager's cookies. Playwright's request API
would send it from a different client, which Akamai can tell apart
and answers by blocking sign-in.

1. It loads the positions page and copies what the page's own
   `positions` query carries: the CSRF header and the body, whose
   `pico` field is the session's account context.
2. Per in-scope account, it sends that query scoped to the account.
   The answer lists every position, with the fields a lot request
   needs and an `isEligibleForLots` flag. 529 plans and non-brokerage
   accounts have no lots and are skipped.
3. Per eligible position, it fetches the `openlots` table: an HTML
   table, ten lots per page, with acquired date (`Mon-DD-YYYY`),
   term, gain, current value, quantity, average cost and cost basis
   total.
4. Per account, it sends the `closedpositions` query for the previous
   and the current tax year. The previous year catches a sale made
   after that year's last run and a basis corrected after year end;
   earlier years come from the Consolidated 1099s (§4.6). Per eligible
   closed position, it fetches `closedlots`: JSON, one object of
   printed strings per lot, with acquired and sold dates, quantity,
   proceeds, cost basis, and the gain under a short-term or a
   long-term column.

The responses go into one file per run, `lots/lots.jsonl.zst`, one
line each, with the body as received. Lines are written as responses
arrive and the file is compressed when the step ends, so a run that
dies keeps what it fetched. One file instead of one per response
saves a filesystem block per response, and the repeated table markup
compresses once. A run fetches only new and changed positions, so no
response repeats an earlier run's bytes for the dedup sweep to share.

Only new and changed positions are fetched. `lots/index.json.zst`
(compact JSON, compressed) lists every eligible position with its
signature, the dump its lots were fetched in, and their record ids in
that dump's bundle. An open position's signature is its quantity and
cost basis total; a closed position's is its proceeds, cost basis and
gain. A position whose signature matches the newest earlier index
keeps that fetch and costs no request. Only a complete dump's index
counts: `load` never reads a dump that did not complete, so a fetch it
holds would never reach silver.

Requests are paced like a person opening tables: two to five seconds
apart, with a longer pause about every twenty-five. A run fetches at
most 200 lot tables. The rest of the new and changed positions are
deferred to the next run, which picks them up from the index, so a
full fetch spreads over several nights. `--refresh-lots` ignores the
index; the runs after it complete the refresh.

A failed account or position is recorded in `lots_results` and in
the index without a fetch, so the next run fetches it. After five
failed requests in a row the step stops, since the session has most
likely ended. The phase is `lots` in `coverage`: a partial step makes
the run exit 4, and the dump stays loadable. The lot step never
affects the positions load.

The load reads the open-lot tables fetched in each dump into
`open_lots`, and the closed lots into `closed_lots` as
`closed_positions` (`lot_parsers.py`). A closed position's new fetch
replaces the rows of its earlier one. The load warns when a position's
lots do not sum to the figures the page stated for the position.

### 8.4 Activity & Orders

The page runs on the **`fds-*` design system** (Angular host, Lit
components, AG Grid table). Every selector below lists the current
generation first and older ones as fallbacks, because the page has
switched between generations before. Three properties of the page are
load-bearing and easy to miss:

- **ids are generated per render** (`segment-444046273391`,
  `button-968185178406`, `form-7107669447`), so nothing may key on
  one. The stable handles are `data-testid`, a custom element's own
  light-DOM id, and the value of a radio.
- **native controls live in shadow roots.** An `fds-button`'s real
  `<button>` is inside one, so a CSS match for the inner element can
  miss it and an actionability click can read it as hidden. Clicks go
  to the native button *through* the shadow root.
- **the label lies about the data.** The time filter's label updates
  the instant Apply is pressed; the rows behind it arrive later, and
  the CSV is generated from whatever the table holds. See §8.4.1.

| Element | Selector |
| --- | --- |
| Filter dialog trigger | `button:has-text('Filter')` (also `[aria-label='Filter']`) |
| Time-period filter pill | `[data-testid='filter-by-time-button']` (expands panel `[id^='time-filter-panel']`; legacy `[data-testid='ap143528-timeperiod-filter']`) |
| Picker open state | `aria-expanded='true'` on the pill (legacy: the Recent/Custom radios existing at all) |
| Custom tab | `input.fds-segment__radio[type='radio'][value='custom' i]` — matched case-INSENSITIVELY because the generation before spelled the same value `Custom`; then `input#Custom[type='radio']`, then legacy `apex-kit-segment[pvd-value='Custom']` |
| Custom-tab date inputs | `#input-from-date` / `#input-to-date` (legacy `#customized-timeperiod-from-date` / `-to-date`). HTML5 `<input type="date">`, ISO YYYY-MM-DD. The current generation sets **no `min`/`max`** — the retention floor is enforced by the panel's own validation instead, so the bounds probe finds nothing to clamp to |
| Apply (Custom tab) | `form:has(#input-from-date) button[type='submit']` — the button is unlabeled and its id is per-render, so it is addressed through the form the date inputs sit in (legacy `button[aria-label='Apply Customized Time Period']`) |
| Download dropdown trigger | `button[aria-label='Download']`. Disabled while the SPA re-fetches; the busy state is `fds-disabled` on the wrapping custom element, NOT the native `disabled` attribute — reading only the native one reports a busy button as ready |
| CSV item inside popover | `#download-csv-button` — the custom element's own light-DOM id, the one stable handle (legacy `#downloadContent button:has-text('CSV')`) |

#### 8.4.1 The table lags the filter by a whole apply

A freshly-applied Custom range hands back the **previous** range's
rows — exactly, repeatably, one apply behind: the next window exports
the one before it.

Nothing on the page reports this. The filter's label updates the
instant Apply is pressed, `networkidle` is satisfied while the old
rows are still loaded, and the XHR that Apply fires completes before
the grid re-renders. Each of these signals reads as settled while the
export is still stale.

So the export is judged on its CONTENT, which is the only thing here
that cannot lie about which filter produced it:
`activity_export_matches` requires an export's own rows to fall inside
the window it was asked for, and a window that fails is pulled again
after a short settle (`ACTIVITY_EXPORT_ATTEMPTS`). The
second pull lands. A window that never comes back with its own
rows is recorded `ok: false` with the span it actually held — the rows
themselves are real and would load, but the window is not covered, and
saying otherwise is how a hole hides.

A window with no rows is pulled a second time, because an empty table
can be the previous window's. A second empty export is accepted: a
quiet window is legitimate.

#### 8.4.2 Why windows are capped at 30 days, not 93

Fidelity caps a Custom range at 93 days per export, but
`MAX_ACTIVITY_WINDOW_DAYS` is **30**, and that is a correctness rule.

The export lags its filter by a whole apply (§8.4.1), and no signal on
the page reliably says when it has caught up.

Asking only for windows no wider than the page's own default filter
("Past 30 days") makes the stale answer harmless. A stale export is
then always a **superset** of what was asked for, never a truncation:
extra rows are a no-op because an activity row's id is derived from
its content and reloading it replaces itself, whereas missing rows are
a hole nothing reports. A 93-day window has the opposite property and
can come back silently holding 30 days.

Every window's result also records `rows` and the `covers` span the
CSV actually holds, so an export that came back short — or empty,
which a header-only CSV looks exactly like from the outside — is
visible in `run.json` rather than reading as a success with a file
beside it.

**Activity export is consolidated.** Clicking the account-selector
does NOT scope the resulting CSV — the same CSV comes down
regardless of selector state. One CSV per window, all accounts
inside (Account Number column as the per-row discriminator). The
silver loader fans out per-account from there.

#### 8.4.3 `--lookback all` and the missing bounds

`_probe_activity_date_bounds` clamps a backfill to the retention the
page publishes on its date inputs' `min`/`max`. The current
generation sets NEITHER, so the probe comes back empty as a matter of
course rather than as a fault, and `ACTIVITY_RETENTION_FLOOR_DAYS`
(five years) is the fallback floor. Without it `--lookback all` asks for thirty years
and chunks every one of them into 30-day windows, most of them past
anything Fidelity holds.

The floor is an assumption, and it can lie before what Fidelity
serves. The page then refuses the Custom range of the first windows.
A refused window is outside retention, not a gap, when both hold:

- it ends before the first window the page accepted in the same run;
- it ends more than `ACTIVITY_RETAINED_DAYS` (two years) before today.

`mark_outside_retention` records such a window in `activity_results`
with `"status": "outside-retention"` and no `ok` flag, so `coverage`
does not count it and a full backfill can exit 0. Every other refused
window stays a gap. A newer one is a page that did not take its range,
as in a 90-day run whose first window met a slow page. So is a window
refused after an accepted one, and every window of a run in which the
page accepted none.

The window ends on Fidelity's own date at the latest, the one in New
York (`fidelity_today`). A run early in the European morning would
otherwise ask for a day that has not begun there, and the export for
it holds other days' rows.

### 8.5 Documents

The document center is the **Enterprise Document Center**
(`digitalservices.fidelity.com/navigate/ent-documentcenter`), a
Stencil/PVD component SPA. Statements and Tax forms share one
shape; both are driven by `_doccenter_*` helpers in `download.py`.

| Element | Selector |
| --- | --- |
| Document-type rail link | `a[href='statements']` (= "Personal" statements), `a[href='tax-forms']`, `a[href='ip-statements']` (interested-party — often empty). The default landing is `ip-statements`, which is empty, so the type MUST be switched. |
| Document-type `<select>` | `select[aria-label='Document selector']` — present but **ignored**: the Stencil component does not react to programmatic value writes, which is why the rail link is used instead. |
| Date filter | `#options-select-TimeFilter` (native `<select>`; "Last 3/6 months" + concrete years). Driven via Playwright `select_option`, then Apply. |
| Apply | `button.pvd-button--primary:has-text('Apply')` |
| Document row | `ent-ds-link` whose text ends in `(pdf)` (e.g. `"Jan-March 2026 — Statement (pdf)"`, `"Consolidated Form 1099 (pdf)"`). No stable `data-testid`/href — the href is `javascript:void(0)`. |

**Download mechanism (API-driven).** The center is backed by a JSON
API. Clicking a row fires an authenticated **POST** to
`.../retail-am-financialdoc/.../financial-documents/download` whose
body identifies the document (`{id, formatType:"PDF", docType, …}`;
statements use the `digitalservices` host + `/v2`, tax forms use
`dpservice.fidelity.com` + `/v1` and add `acctNum`/`requestor`). The
response is JSON carrying the PDF as **base64 in
`document.docDetail.content`**; the SPA decodes it to an in-memory
`blob:` and opens that in a viewer tab. Chasing the rendered blob is
fragile (revoked URLs, viewer-context fetch errors), so
`_doccenter_download_row` instead waits for the JSON response via the
canonical `page.expect_response`, then base64-decodes the content
(`_pdf_from_docapi_body`). No popup/blob/`context.request` dance.

**Dedup.** Within a type, every visible `(pdf)` row is downloaded by
index and deduped on **PDF content hash**, not label: tax forms
repeat one label (`"Consolidated Form 1099 (pdf)"`) across accounts
(distinct documents, distinct bytes), while a statement reappearing
under several year filters is identical bytes. The walk selects
every year from the `--lookback` start year on (`min_year`).
Statement-row labels carry a year, and a row before `min_year` is
dropped; tax-form labels carry none and are always kept. A year the
filter did not take (the select or its Apply failed), or whose rows
could not be counted, is a failed entry named after the type and the
year (`statements 2025`), so `coverage` reports it as a gap.

**Scope filter.** Only the personal Statements + Tax-forms types are
walked; interested-party / prospectus / proxy categories are out of
scope (per AGENTS.md §1).

**Householded statements → 529 parsing.** The Statements type returns
**householded** combined Investment Reports (`isHouseholded:true`):
one PDF per period that can cover several accounts of one household,
each in its own section, including **EDUCATION (529)** sections.
`_doc_stem` therefore names statement downloads
`Statement_<period>.pdf` so the silver loader's 529 historical path
(`Statement*.pdf` glob → `pdf_parsers.parse`) parses the
529 holdings into `historical_position_snapshots` (§4.5). An account
outside the household surfaces as interested-party instead, which the
walk leaves alone; its history can come from
`<bronze-dir>/supplied-statements/`.

### 8.6 Balances + Performance

What the walk does with these pages is in §4.7.

| Page | URL | Selectors |
| --- | --- | --- |
| Balances | `/ftgw/digital/portfolio/balances` | per-account totals `[data-testid$='-totalaccountvalue-label']`; actions menu `balwebex-actions-menu` or `more-action-menu`, depending on the build |
| Performance | `/ftgw/digital/portfolio/performance` | none; no kebab or menu Download item |

### Discovery sessions

`wealthdb collect fidelity-web explore` opens the sign-in over VNC and records a
human-driven session under the debug dir: network log with response
bodies, click log, downloads and DOM snapshots. It maps surfaces the
walk does not cover; [DESIGN.md §12](DESIGN.md#12-donor-advised-fund-extension)
records the DAF map it produced. It reuses the download profile dir.
Recording stops when the browser window closes. `download --explore`
is different: it only adds DOM inventories along the scripted walk.

## 9. Out of scope

See the non-goals in §1.4.

## 10. Implementation status

Every surface above is built. §11 lists the known limits.

## 11. Known limits

### 11.1 PDF regeneration
The Consolidated 1099 is regenerated per request: each download
carries the same form with new bytes. `documents` keeps one row per
copy; `closed_lots` keys the form on its account and tax year instead
(§4.6). Whether statement PDFs are regenerated the same way is
unverified. The silver loader dedups statements on `content_sha256`,
which assumes stable hashes.

### 11.2 GraphQL endpoint
`https://digital.fidelity.com/ftgw/digital/portfolio/api/graphql`
is reachable from the post-auth session. Its schema is unknown. The
walk does not use it.

### 11.3 Balance Letter wizard
Skipped (§4.7). The per-account totals come from the saved
`balances.html`. No formal as-of PDF is fetched.

### 11.4 Third-party-manager institutional feed
This collector reads no such feed. A feed of that kind belongs in
its own collector (§1.3).

### 11.5 Per-account registration label (`account_registration`)
Silver has no `account_registration` column for the wrapper label,
such as `Roth IRA` or `Coverdell ESA`.

Fidelity emits no per-account registration label on any surface the
walk scrapes. Keyword shapes (`Roth IRA`, `Coverdell`, `HSA`, `TOD`,
`WROS`, `Joint`, `Individual`, `Trust`, …) match no structured
registration tag on:

* account-selector sidebar (`balances.html`, `performance.html`,
  every `screenshots/*-positions-*.html`)
* per-account balances cards (`<acct>-totalaccountvalue-label`,
  `<acct>-currentvalue-label`, … no `-registration-label` or
  similar)
* positions / activity / documents page bodies
* the consolidated positions CSV (`Account Name` carries only
  the account nickname)

Product names in the page-wide disclosure and footer text are no
per-account tags.

For the account categories silver models, the registration is
implied by `portfolios.kind`:

| `portfolios.kind` | Implied registration                         |
| --- | --- |
| `529`            | 529 College Savings Plan participant account |
| `trust_managed`  | Trust account, managed                        |

`download.py` does not visit the `/portfolio/accounts/<account-id>`
detail page. Gold treats `portfolios.kind` as the registration
proxy.

### 11.6 Advisory vs discretionary within `trust_managed`
Migration 0003 promotes `accounts.management_style`, derived
from `portfolios.kind` (see §4.4):
- `529` → `automated`
- `trust_managed` → `discretionary`
- other / unknown kind → NULL

What is NOT derivable: the advisory-vs-discretionary distinction
inside `trust_managed`. Fidelity's relevant product taxonomy
(`Fidelity® Wealth Services`, `Fidelity® Strategic Disciplines`,
`Portfolio Advisory Services`, `Fidelity Personal and Workplace
Advisors`, the generic `Managed Accounts` umbrella) appears
ONLY in page-wide disclosure, footer and marketing-sidebar text,
never as a per-account tag. Silver stamps every `trust_managed`
account `discretionary`. A config `account_overrides` entry sets
another `management_style` for one account.

## 12. Donor-Advised Fund extension

A Fidelity Charitable Donor-Advised Fund appears in the account
selector under `Fidelity Charitable® Giving`. It sits behind a
distinct web UI. A human-driven `explore` session maps it (§12.1),
and the DAF walk phase reads it (§12.2). The retail phases
auto-exclude the DAF by account-id length (§1.2/§3.1; it has no
brokerage-side surfaces); the DAF phase enters it via the charitable
API.

`explore.py` is the discovery harness — the site half of it, over the
shared recorder in collectorkit.explore. It opens the standard signin
on the shared `/secrets/fidelity-web-profile` (so Akamai + device
trust carry over and the session costs at most a 2FA code), pre-fills
the known login form (§8.2; fill gated to fidelity.com hosts), and
records the VNC-driven session: crash-safe `network.jsonl` with text
response bodies, `clicks.jsonl`, browser downloads, and
structure-deduped DOM snapshots for every fidelity.com /
fidelitycharitable.org|com frame. Distinct from `download --explore`,
which only adds DOM inventories along the scripted walk. Allow/forbid
surface: AGENTS.md §1a — Grant / Contribute / Exchange are the DAF's
money-movement controls and are never clicked, in discovery or ever.

### 12.1 Surface map

**Entry / SSO.** The portfolio's account-selector DAF link lands on
`https://charitablegift.fidelity.com/cgfweb/CGFLogon.cgfdo?Ref_at=ng`,
which consumes the existing `.fidelity.com` session cookie — no
second credential, no extra challenge — and redirects into the donor
SPA at `/cgfweb/fc-donor/?Ref_at=ng`. The SPA routes by URL hash
(`#/Dashboard/summary`, `#/History/grant-history`,
`#/History/statements-confirmations`, `#/Invest/view-investment-
selections`, …).

**Technology + bot defense.** An Angular SPA over a clean JSON REST
API rooted at `/fc-services/api/v1/`. Akamai sensor beacons are
present on the host (the random-path `POST`s of Bot Manager), so the
browser-everywhere runtime stays. The data calls are plain
cookie-authenticated GETs, and no DOM scraping is needed. They have to
come from the page itself: Akamai answers the same call from
Playwright's own client (`page.request`) with an HTML page that says
the site is unavailable, and status 200. No challenge fires
mid-session.

**Identity bootstrap.** `POST /fc-services/api/v1/identity/self`
returns `{loginKeyId, partyId}`; `GET /user/<partyId>/accounts` is
the giving-account roster (per-account `accountNbr`, `gaName`,
`gaBalance`, `role`, `privileges`, `asOfDate`). The giving-account
number is 7 digits, confirming §3.1's exclusion criterion.

**Data endpoints** (all GET, query-param-driven):

| Surface | Endpoint | Notes |
| --- | --- | --- |
| Account master | `givingAccounts/<acctNbr>` | balance + `balanceDate`, pending buckets (grant / contribution / adjustment / …), YTD + two prior-year contribution and YTD grant totals, program-membership flags, registration code |
| Pool positions | `poolBalances?accountNumber&endDate&numberOfDays=1` | per pool: `poolId`, `poolName`, `poolCategory`, `unitQuantity`, `poolUnitPrice`, `marketValue`, `percentage`; plus `poolPriceDate` + `totalMarketValue`. `numberOfDays` suggests a history series — unverified (§12.4) |
| Grant history | `transactionHistory/grants?accountId&page&size` (+`fromDate`/`endDate` or `viewingFilter=SINCE_INCEPTION`) | paginated envelope (`totalItems`, `items[]`); each item carries `grantId`, `charityId`, `charityName`, `taxId`, `amount`, submit/approval/settlement/check dates, check status, EFT flag, `designation`, `acknowledgment` |
| Grant detail | `transactionHistory/grants/<grantId>` | |
| Contribution history | `transactionHistory/contributions?accountId&…` | same envelope; detail at `/contributions/<id>-1` |
| Pool exchanges | `poolExchange?accountNumber&year` | year-scoped |
| Gift4Giving | `gift?donorAccountNumber&page&size&year` | paginated envelope |
| Adjustments | `transactionHistory/adjustment?accountNumber&year&page&size` | year-scoped ("all other transactions") |
| Document listing | `document?accountNumber&documentType&fromDate&endDate` | types: `STATEMENT` (quarterly + year-end), `GRANT` (donor grant confirmations), `CONTRIBUTION`, `FORM_8283` (IRS form). Rows carry `id`, `documentName`, `correspondenceDate`, `generatedDate`, and the composite `legacyDocumentKey` the download needs |
| Document fetch | `document/download?accountNumber&legacyDocumentKey&documentType` | returns `application/pdf` directly — no base64-in-JSON dance (unlike the retail document center, §8.5) |

**Server-side CSV exports.** Every history surface also has a
`…/download?format=csv` twin: `transactionHistory/grants/download`
and `…/contributions/download` (both accept
`viewingFilter=SINCE_INCEPTION` — full history in one GET),
`poolExchange/download?year`, `gift/download?asOfDate`,
`transactionHistory/adjustment/download?year`, and
`poolBalances/download`. The UI serves them as `blob:` downloads;
the underlying response is the CSV. Shape: a title line, preamble
rows (account name, established date, view, as-of), then the header
row. The JSON is richer than the CSVs (ids, charity ids, status
detail), so per fleet lessons JSON is the primary silver source and
the CSVs are corroborating bronze.

**Session model.** The hop rides the one Camoufox process; nothing
suggests a DAF-side session independent of the retail one
(browser-lifetime binding, §5, presumed to apply across the hop).

### 12.2 Walk phase

`scrape_daf` in `download.py` — runs whenever the account enumeration
carries a Fidelity Charitable relationship (a retail-only login skips
the SSO hop and writes nothing): the full phase in `--mode all`, and
a master + pool-balances slice (`positions_only`) in
`--mode positions`. There is deliberately **no DAF-only mode** — the
completeness invariant (§12.3) requires every positions-bearing dump
to cover both channels. The full phase:

1. Takes the SSO hop (`_daf_navigate_sso`): navigates
   `CGFLogon.cgfdo`, waits for a `charitablegift.fidelity.com`
   landing, and returns `no-daf` if it bounces to signin instead
   (session timeout, or a login with no charitable relationship).
2. Bootstraps auth (`_daf_bootstrap`): `POST identity/self` mints the
   `fid-cgf-auth-jwt` session token (read from the response header)
   and returns the donor `partyId`. Every subsequent call is a
   cookie-authenticated GET carrying that header. All of them run as
   `fetch` inside the donor page (`_daf_call`), as the lot queries do.
   An HTML answer counts as a failed call, whatever its status.
3. Reads the roster (`GET user/<partyId>/accounts`) and **iterates
   every giving account** it returns. Per account (`_daf_scrape_account`):
   the JSON surfaces (account master, pool balances, grants,
   contributions, gifts — paged to `totalItems`; pool exchanges +
   adjustments unioned across the account's active years), the
   server-side CSV exports (zstd-compressed), and the PDF document
   set. The window honors `--lookback` exactly like the retail
   phases (default 90 days; `--lookback all` or an ISO date backfills
   full history); silver is cumulative, so nightly windows keep
   recent events fresh while the initial backfill captures history.

An account whose master or pool balances did not come back is
recorded with `status: error`, and so is a roster entry without an
account number. The phase's own status is `error` when any giving
account failed, because that account's holdings were not observed
(§12.3).

A part that did not come back while the holdings did is named in the
account's `missing` list instead: a history surface whose page
failed, a year of pool exchanges or adjustments, a document listing,
or a PDF. `coverage` reports each name as a gap, so the run exits 4.
The account keeps `status: complete`, so the loader keeps the dump's
positions.

Bronze layout (see §2): `daf/accounts.json` (roster) + one
`daf/<account_key>/` per giving account, holding `account.json`,
`pool_balances.json`, `grants.json`, `contributions.json`,
`gifts.json`, `pool_exchanges.json`, `adjustments.json`,
`documents_index.json`, `exports/*.csv.zst`, and `documents/*.pdf`.
JSON is the primary silver source (richer than the CSVs — stable
ids, charity ids, status detail); CSVs are corroborating; PDFs are a
document archive. Documents download as raw `application/pdf` (no
base64-in-JSON dance) and dedup on content hash, with a `%PDF`
magic-byte guard rejecting a non-PDF body.

**Dry-run.** `--dry-run` still exercises the DAF surface (unlike the
retail phases, whose export surfaces the account enumeration already
reaches, the DAF sits behind its own SSO hop + API): the dry-run hops,
bootstraps, reads the roster, and reads the per-account JSON counts +
document listing — but fetches no CSV export or PDF and writes no
bronze (root AGENTS.md §2 "export nothing"). So a
`download --dry-run` validates reachability + auth before a full run,
and its plan log carries the real per-account counts. It still signs
in ([AGENTS.md](AGENTS.md) §0).

**Validation.** A full `--lookback all` DAF walk exercises the SSO
hop, the JWT bootstrap, the roster read, pagination, and the
per-account JSON, CSV and PDF paths. Two checks confirm its bronze:
every PDF is a valid `%PDF`, and the JSON grant count matches the CSV
export. The `--dry-run` path hops, bootstraps and counts while writing
nothing.

**Several giving accounts.** The roster loop iterates every giving
account the roster returns. The year-union and pagination logic is
uniform per account. The `partyId` and the JWT are read once per login
and shared across the accounts.

### 12.3 Silver + gold model

**Silver** (migration 0007 + `load._load_daf`): the DAF bronze under
`<dump>/daf/` lands in the shared silver tables so the adapter
composes uniformly — a `portfolios` row (`kind='daf'`, external id =
the `Fidelity Charitable® Giving` label), one `accounts` row per
giving account (`management_style='automated'`), pool positions
(`instrument_key` = poolId, `asset_class='daf_pool'`), transactions
from grants / contributions / gifts / pool exchanges / adjustments
(PK `daf-<sha>` over the source's own stable id — grantId,
contributionId, … — so re-downloads collapse; grants and gifts signed
negative, contributions positive), and the PDF archive in `documents`
under namespaced kinds (`daf_statement`, `daf_tax_form`,
`daf_grant_confirmation`, `daf_contribution_confirmation`).

**Historical reconstruction.** Giving Account statements come
quarterly and at year-end, and page 1 of each carries a per-pool
holdings table (units, unit price, period-begin/-end market value)
plus a beginning →
ending value reconciliation. `pdf_parsers_daf` parses them (pure
text-level parsers, pdfplumber extraction — the §4.5 architecture) and
`load._load_daf_historical` back-fills `historical_position_snapshots`
with the period-END pool rows, gated on the fleet reconciliation rule:
the pool values must sum to the statement's own stated total and
ending value, or the statement is skipped and logged. Pool names
cross-walk to the live poolId via `positions.description`; a retired
pool's rows keep the description with a NULL key, and gold
synthesizes their identity. The gold adapter classifies
DAF-account historical rows as (multi_asset, fund) — pool names carry
none of the shape signals the 529 heuristics key on — and the
back-projected account master carries the §12.3 taxonomy, so the
DAF's value spine (and its returns inception) starts at its first
statement quarter-end rather than the toolkit's first live run.

**Gold.** The DAF flows through the single `fidelity` source (the
1:1 silver:source relationship is preserved). A DAF maps to

- `account_kind` = `donor_advised_fund` (canonical enum + gold
  migration 0036)
- `tax_wrapper` = `charitable` (gold migration 0036; the wrapper
  names the tax treatment, the kind carries the DAF-ness)
- `management_style` = `automated`, from the silver column (Fidelity
  DAF pools are model portfolios — allocation across a fixed pool
  menu, not free selection)

The `daf_pool` asset class projects as (multi_asset, fund), like the
529 plan funds; grants/gifts map to `withdrawal` and contributions to
`deposit`, so the standard bank returns policy counts them as
external flows. A DAF balance is irrevocably donated, so gold
surfaces it under its own kind + wrapper (and its own portfolio row)
and leaves the include/exclude-from-net-worth choice to the
deployment's queries and config rather than dropping or
force-including it.

**The completeness invariant (fleet lesson).** Gold's report macros
anchor holdings on the latest positions-bearing snapshot **per
source**, treating every such snapshot as a complete observation of
that source. A partial dump therefore corrupts: a mode that
downloads only some of a source's accounts produces a positions
snapshot that becomes the source's anchor and zeroes every holding
it omits. The invariant is enforced at both ends:

- **Download**: every positions-bearing mode covers both channels —
  `all` runs the full DAF phase, `positions` runs the master + pool
  slice, and a DAF-only mode does not exist. When the account
  selector enumerated a DAF but the charitable walk comes back
  empty, the walk records `daf_results.status='error'` rather than
  `no-daf`, so the failure is legible downstream. A giving account
  whose master or pools were not fetched is an error too (§12.2).
- **Load** (`_positions_completeness_gate`): positions are
  all-or-nothing per dump. A dump whose observation is partial
  contributes NO positions at all, with a loud warning. Partial means
  one of:
  - a legacy `mode='daf'` dump;
  - a run that enumerated no account (`accounts_enumerated` present
    and empty): its walk did not attempt the DAF phase. A manifest
    without the key stays loadable;
  - a DAF phase, or one giving account in its `per_account` map,
    with `status='error'` while other positions landed;
  - retail rows parsing to zero while the pool landed.

  Stale beats partial: the anchor stays on the last complete dump.
  The gate runs before the `dump_runs` row is written, so a held-back
  dump records `positions_present = 0`. Events, documents, and master
  data still load (keyed rows, not snapshots), and the loader skips
  the retail master rows of a legacy `mode='daf'` dump (its
  `account_dimensions` is an enumeration-only capture).

  A dump with `positions_present = 1` covers each account its master
  rows name: the gold adapter states that the dump reports those
  accounts whole. Gold ends a holding or a balance of such an account
  no later than the first covering dump that leaves it out
  ([wealthdb/docs/DESIGN.md](../../wealthdb/docs/DESIGN.md) §10.7). An
  account outside the dump's scope has no master row there, so the
  dump says nothing about it.

### 12.4 Known limits

1. Whether `poolBalances?numberOfDays=N` (N > 1) returns a NAV/value
   time series is unverified. The quarterly statement reconstruction
   (§12.3) covers history.
2. PDF byte stability across repeated downloads is unverified, as in
   §11.1. The walk dedups within a run by content hash. Cross-run
   dedup is the silver loader's concern.
3. The retail idle timeout across the hop (about 15 min, §5.1) is
   unmeasured for long walks. It matters only when the DAF phase
   runs late in a long dump.
