# schwab-web — design notes for the gold-layer merge

Part of the **wealthdb** suite — see [the architecture overview](../../DESIGN.md) for the bronze → silver → gold model and [collectors/README.md](../README.md) for shared collector conventions.

This document is the contract between `schwab-web` and the
`wealthdb` gold layer that converges the web-scraped silver with
`schwab-api`'s Trader-API silver. It supplements the
column-level commentary in
[migrations/0001_initial.sql](migrations/0001_initial.sql); read
that file for the schema, this file for the inter-feed merge
logic and for the issues gold has to bridge that are not fixable
in either silver alone.

The companion silvers:

| Silver | Source | Coverage | Default path |
| --- | --- | --- | --- |
| `schwab-web` | Web scrape via Playwright + camoufox, PDF parsing | Deep historical: statement PDFs back to the UI's ~10-year cap, tax forms slightly deeper, transaction-history CSV/JSON/XML exports (~4-year "All" range) | `$XDG_DATA_HOME/wealthdb/schwab-web/schwab-web.db` |
| `schwab-api` | Trader API via OAuth refresh-token | Forward-only daily snapshots + transactions, from the date the deployment's Trader-API access was activated | `$XDG_DATA_HOME/wealthdb/schwab-api/schwab-api.db` |

This split mirrors the `ubs-web` ↔ `ubs-psn` pattern: a
slow, lossy, multi-year web archive plus a fast, lossless, recent
machine feed.

## Why a web scraper

[`schwab-api`](../schwab-api/) reads the Trader API. It returns current
positions and balances, and up to a year of transactions per request.
It has no history of past snapshots: no as-of date, no statements.

The client site holds that history:

- statement PDFs for about ten years, with positions, market values
  and cash activity at each period end;
- annual tax forms, including the 1099 Composite and year-end
  realized gain and loss reports;
- Transaction History exports that reach further back than the Trader
  API.

No retail read API serves that history. The
[plaid](../plaid/README.md) collector reads balances, holdings and
transactions where Plaid covers Schwab. It reads no statements or tax
forms. Gold cannot tell two copies of one account apart, so a Schwab
login read here stays unlinked in Plaid
([adapters/plaid.md](../../wealthdb/docs/adapters/plaid.md)).
Schwab's "new document" emails carry no payload.

Gold reads this silver beside the `schwab-api` one, or on its own. On
its own, gold keys each account by its full account number. It holds
the statement-date positions and every statement and history
transaction, but no daily snapshots between statements
([adapters/schwab.md](../../wealthdb/docs/adapters/schwab.md) §7.4).

Each statement's cash interest rate lands beside its closing cash
balance. Gold reads it as `interest_rate`
([DESIGN.md §3.1](DESIGN.md#31-the-cashs-interest-rate)).

Trade confirmations are skipped on purpose: low signal, high volume.

## Sign-in and the session

Schwab runs Akamai Bot Manager and its own anti-bot rules. Stock
Playwright browsers are rejected at credential submit with "Invalid
login ID or password", even with valid credentials. That holds for
Chromium (headless or headed), patchright, upstream Playwright Firefox,
and cookies imported from a real Firefox. Camoufox in macOS mode
presents one consistent fingerprint at every layer and gets through.

Schwab kills the session as soon as the Firefox process that minted it
exits. Re-opening the same profile dir gets `SessionTimeOut=y`, however
fresh the cookies and `_abck` on disk are.

## 1. Architecture overview

```
                        ┌────────────────────────┐
   client web   ─────►  │   schwab-web silver    │ ──┐
   (Playwright +        │   (this repo)          │   │
    camoufox)           └────────────────────────┘   ▼
                                                   ┌─────────────────────┐
                                                   │   wealthdb gold     │
                                                   │  (sibling: wealthdb)│
                                                   └─────────────────────┘
                                                     ▲
                        ┌────────────────────────┐   │
   Trader API   ─────►  │   schwab-api silver    │ ──┘
   (OAuth)              │   (sibling: schwab-api)│
                        └────────────────────────┘
```

Both silvers expose the same logical entities (accounts,
documents-or-positions, transactions) but on **different
identifier spaces** and with **different field fidelity**. The
gold layer is responsible for the alignment.

The web silver is the **historical source of truth** for any
date the API does not cover. From the API activation date forward,
the API silver wins (it has stable `activity_id`, structured
positions, and dollar-accurate balances; the web silver has none
of those without screen-scraping work that is lossy by nature).

## 2. Identifier conventions

This section is the source of the irreconcilable differences in
§4. The two silvers share NO joinable native keys; gold has to
bridge them manually.

### 2.1 `account_external_id`

| | web silver | api silver |
| --- | --- | --- |
| Value | Last-3-to-5-digit account suffix (e.g. `"NNN"`) | Schwab opaque `hashValue` (a long hex string) |
| Source | `…NNN` text rendered next to the account name in the dropdown | `/accounts/accountNumbers` response |
| Stable? | Yes (Schwab does not recycle suffixes within a profile) | Yes |
| Joinable across silvers? | **No** — see §4.1 |

### 2.2 `activity_id` (transactions table)

| | web silver | api silver |
| --- | --- | --- |
| Value | Synthetic hex SHA-256 prefix of `<acct\|date\|amount\|description\|symbol\|ordinal>` (sha256-independent) | Schwab-supplied `activityId` from `/accounts/{hash}/transactions` |
| Stable across re-loads? | Yes (deterministic; sha256-churn-safe) | Yes |
| Joinable across silvers? | **No** — see §4.2 |

The ordinal keeps two genuine same-day twins apart. Its meaning
depends on the feed:

- a statement, 1099 or distribution letter: the row's position in the
  document's parsed rows;
- a tx-history export: the number of earlier rows in the same export
  with the same date, amount, description and symbol. Exports of
  overlapping windows place a row at different positions but list one
  day's rows the same way, so the row keeps one id across them.
  Migration 0009 collapses duplicate rows held under ids keyed on a
  row's position in the export file, and clears the parser generation
  so the next load re-walks the archive (§4.4).

A tx-history row booked against an earlier day carries a date of the
form `MM/DD/YYYY as of MM/DD/YYYY`. Its timestamp is the first date,
the day it posted; the whole string stays in the payload. Migration
0010 clears the parser generation so the next load reads such rows from
every export already held.

### 2.3 `instrument_key`

Both silvers use the convention `CUSIP > ticker symbol`:

- **api silver** takes `cusip` from the `instrument` sub-object,
  which Schwab populates for fixed income, options and most
  equities. It falls back to `symbol` for an instrument Schwab
  leaves without a CUSIP, such as a money-market fund proxy.
- **web silver** takes the symbol a statement row leads with:
  the ticker, or a CUSIP where the row leads with one. The
  activity rows and the holdings block (`parse_positions` →
  `historical_position_snapshots`) are keyed the same way.

Gold can resolve `web.instrument_key` → CUSIP via api's
`instruments` table by symbol match. Pre-API-coverage dates have
no such bridge; the gold layer should retain the ticker form for
those rows.

## 3. Per-table mapping

| api silver table | web silver counterpart | Notes |
| --- | --- | --- |
| `schema_meta` | `schema_meta` | Identical convention |
| `dump_runs` | `dump_runs` | Identical convention; `snapshot_at` is the bronze dir's UTC timestamp on both |
| `accounts` | `accounts` | Both promote `nickname`. api also has `account_type` / `preference_type`; web does not expose either. Different `account_external_id` value space — see §2.1 |
| `user_preference` | — | api-only |
| `account_balances` | `historical_cash_balances` | api has live per-dump balances; web parses the monthly statement cash-flow summary (opening/closing) and the rate the cash earns (migration 0011; see §3.1) into `historical_cash_balances` |
| `positions` | `historical_position_snapshots` | api has live per-dump positions; web parses the monthly/quarterly statement holdings block into `historical_position_snapshots` |
| `open_orders` | — | api-only |
| `transactions` | `transactions` | Same column shape. Different `activity_id` value space — see §2.2. web also states each row's amount, quantity and price as decimal text, and its description and action as printed, in columns of their own (migration 0014), whatever the payload's dialect |
| `instruments` | — | api-only (present unless `--no-instruments`) |
| — | `documents` | web-only. One row per downloaded PDF/XML/CSV, sha256-deduped |
| — | `open_lots` | web-only. One row per tax lot a statement prints under a holding; see §9.1 |
| — | `closed_lots` | web-only. One row per realized lot a year-end tax document prints; see §9.2 |
| — | `cost_basis_methods` | web-only. The cost-basis methods a Gain/Loss Report prints; see §9.3 |
| — | `parsed_documents` | web-only. The logical documents parsed under the current parser generation; see §4.4 |
| — | `document_derivations` | web-only. The parser generation that read each document copy; see §4.4 |
| — | `rebuild_level` | web-only. The rebuild advice level the silver was built at; see §6.0 |

### 3.1 The cash's interest rate

Each statement states the rate of the account's cash at the period's
end. `historical_cash_balances.interest_rate` holds it, beside the
closing cash balance. Two shapes print it:

- from 2025, the "Interest/Yield Rate" column of the "Cash and Cash
  Investments" table. Several cash lines can print a rate. The line
  with the largest ending balance stands;
- before 2025, the note "Bank Sweep: Interest Rate as of ... was
  ...%". The first such note stands.

A statement that prints no rate gives none. `stmt_parse.py`
(`parse_cash_interest_rate`) has the line shapes.

## 4. Irreconcilable differences (and gold-layer mitigations)

### 4.1 Account identity is different in the two feeds

`web.accounts.account_external_id` is the 3-5-digit account
suffix; `api.accounts.account_external_id` is Schwab's opaque
`hashValue`. There is no Schwab-side public mapping.

**Bridge**: every statement PDF the web scrape downloads has the
FULL account number embedded in two places:

1. The Schwab-supplied download filename's middle field —
   `Brokerage-Statement_<YYYY-MM-DD>_<suffix>.PDF`. This carries
   only the suffix; not useful.
2. The first page of the PDF text, in a header line like
   `Account Number: NNNN-NNNN` (8-digit format). The loader writes
   it verbatim into `accounts.payload.account_number_full` when every
   statement for the account agrees on it. Gold joins api↔web through
   that key, normalizing both sides to digits-only.
   [INTEROP.md §1](INTEROP.md#1-account-identifier-mismatch) has the
   parsing, the consistency rule and the join.

Accounts whose statements never yield a parseable (or consistent)
header carry no key; gold falls back to matching the web suffix
against the trailing digits of the api account number.

### 4.2 Transaction identity is different in the two feeds

`web.transactions.activity_id` is a deterministic SHA-256 of the
row's promoted columns; `api.transactions.activity_id` is
Schwab's internal activity id. Same logical transaction, two
different ids.

**Bridge**: at the splice boundary (api activation date), gold
should:

1. Compute `api_coverage_start = MIN(api.transactions.timestamp)`
   per account, and `api_coverage_day`, the start of its UTC day.
2. Apply:
   ```
   gold.transactions ⊇
       web.transactions  WHERE timestamp <  api_coverage_day
     ∪ api.transactions  WHERE timestamp >= api_coverage_start
   ```
3. Do NOT attempt per-row matching across the boundary — the web
   parser cannot reliably extract every field the api carries, and
   per-row joins on (account, timestamp, amount, description)
   would have spurious matches and misses.

The split is by UTC day: the api's first day comes from the api
alone ([INTEROP.md](INTEROP.md) §2). A row dated by settlement on
one side and by trade on the other can still fall on both sides
of the cut.

### 4.3 Tax-form data has no api equivalent

The 1099 Composite XML (downloaded by the web scrape) carries
structured tax-lot detail: cost basis, term, wash-sale flag,
schedule breakdown. The api emits only TRADE transactions; it
does NOT expose the IRS-level tax categorization.

**As built**: the 1099-aware parser lives in silver
(`form_1099b.py`, §6a); sale lots land in `transactions`
with `source='form_1099b'` and in `closed_lots`. Gold reads them
from `closed_lots` as realized lots; the statement and history
feeds book the sales themselves ([INTEROP.md](INTEROP.md) §8). The
api silver is NOT modified — the data simply is not in the api.

### 4.4 Schwab regenerates PDFs per download — sha256 dedup is byte-level only

The same *logical* statement (same account, same
period, same filename) downloaded from Schwab in two different
sessions yields **different sha256s**. An archive can hold
the same (account, doc_date, filename) tuple under
multiple distinct sha256s. Schwab almost
certainly stamps a generation timestamp or download-token into
the PDF on each request, making each physical fetch unique at
the byte level.

The silver `documents` table is keyed on `sha256` — so it
preserves every physical fetch (no data loss), but the
LOGICAL document count is lower than the row count.

**Silver mitigation (migration 0004)**: the `transactions` table is
sha256-churn-safe. `activity_id` does not include `source_sha256`;
every load gate keys on `logical_doc_key` (`account|doc_date|filename`),
never on `source_sha256`; and `INSERT OR IGNORE` on the
`activity_id` PK prevents row-level duplicates. Re-downloading the
same logical PDF with a new sha256 is a clean no-op for
transactions. A tx-history row keeps one id across exports of
overlapping windows too (§2.2). **Gold needs no transaction dedup
pass for this case.**

**Parse markers (migration 0008)**: the statement, 1099-B and
realized-lot passes record the logical documents they parse in
`parsed_documents`, keyed by `logical_doc_key` and the document kind.
A later load skips a marked document, so a re-download is not parsed
again. This holds also when the parse yields no rows: a statement
without transactions, a 1099 without 1099-B lots, a report without
realized lots. The distribution letters carry markers too. A moved
parser generation clears the markers, and `--reparse` ignores them.
The tx-history exports carry no marker; they are skipped once they
have transaction rows. Within one load, each logical document is
parsed once, also under `--reparse`.

**Parser generations (migrations 0005, 0012, 0015)**: each document
kind has a parser generation. It is a hash of the kind's parser code
and of the extraction keys of what it reads, so a PDFium upgrade moves
it too.

- A pass records each document it parses in `document_derivations`
  (`collectorkit.derivations`). A record names the copy read, the kind
  and the generation, and counts the rows the parse wrote. It is
  written with the document's parse marker.
- A parse that fails is recorded with no rows and gets no marker. The
  kind's next generation reads the document again.
- A kind holding a record under another generation has moved. The load
  clears that kind's parse markers (the statements' also purge the
  statement snapshot tables) and re-derives that kind's documents from
  every run. The rest of each run is not read again.
- A load that fails nowhere then drops the kind's records under
  another generation. They are the copies a moved kind did not read
  again. The kind then reads as current.
- The walk is how a run's manifest and its exports become rows. It is
  not a set of documents, so it keeps a stamp of its own: the
  `documents` scope of `parser_generations`. No parser moves it. A
  migration that changes the walk clears it, and an empty silver has
  none. The load then purges every marker and the snapshot tables and
  re-walks every run as under `--reparse`.

A load stamps the walk and drops the records only when every run and
the account-number reconcile pass committed. After a failure the older
records stay and the walk stays unstamped, so the next load re-derives
again. A failed run is rolled back, the other runs still load, and the
load exits 1.

A tx-history JSON export that is missing or does not parse is logged
as an error that names it. Its run still commits, without the rows of
that export, and the load exits 1. The run then counts as loaded, so
`load --reparse` is what reads the export again.

**Parse and extraction caches**: a load keeps each document's parse
under the collector's cache root, keyed on the document's content and
file name and on its kind's generation. A `load --force` or a
re-derive of another kind reads it back instead of parsing again. The
PDFium text and words of each PDF are cached the same way, keyed on
the extraction. A cache only saves time: an empty one costs a parse.

**Gold-layer mitigation for `documents`**: when consuming web silver
`documents`, deduplicate on `(account_external_id, doc_date,
doc_kind, filename)` rather than `sha256`. Pick any one
representative row per logical doc (e.g. `MIN(snapshot_at)` —
the first time the logical doc was seen). The `transactions` table
needs no such pass (above).

**Bronze-disk mitigation (`collapse-statements` verb)**: the per-download
re-render also means the `statements/` tree grows one full PDF copy per
run, and the byte-identical `wealthdb collect dedup` sweep can never
collapse them (the bytes differ). The `collapse-statements` verb
hardlinks the copies of one logical statement that parse identically
onto the oldest copy. It is silver-safe because `load` keys
`documents` off the manifest sha256 and re-parses whatever bytes the
filename holds. The README section
[Reclaiming disk (`collapse-statements`)](README.md#reclaiming-disk-collapse-statements)
and [dedup.py](dedup.py) describe the verb.

### 4.5 Web position snapshots are statement-cadence, not live

api silver has live position snapshots per dump run. Web silver
captures positions at statement cadence — `parse_positions` reads
each monthly/quarterly statement's holdings block into
`historical_position_snapshots` (and the cash-flow summary into
`historical_cash_balances`). So pre-api position history is one
snapshot per statement period, not the per-dump granularity the
api gives.

Both tables key a statement's rows by account and the period end the
statement prints. The manifest's date for a statement can differ from
that period end. Both tables carry `logical_doc_key`, the statement
that wrote the rows. The first statement to write an account and
period end owns them. A later statement with the same account and
period end writes nothing:

- when its rows would be the same, it is a copy, and the load counts
  it;
- when they would differ, the load logs a warning that names both
  statements.

A re-parse of the owning statement replaces its rows.

A statement can list one instrument on more than one row. The loader
sums those rows into one, because silver keys a position by
instrument. The 2020-2024 layout also prints each holding's tax
lots; they land in `open_lots` (§9.1). Each statement is checked at
load: its positions plus its closing cash must equal the account value
it prints. A statement that does not add up logs a warning, so a
parser gap shows at load rather than in the returns built on the data.

**Gold-layer recommendation**: do not try to interpolate
mid-year positions for pre-api dates. Mark gaps explicitly. The
statement transactions feed gives ENOUGH activity context to
recompute positions retroactively when needed,
but that is a gold-layer derivation, not a silver one.

## 5. What the merge needs from schwab-api

Nothing beyond what the api silver carries. Its `accounts.payload`
keeps `{accountNumber, hashValue}` from `/accounts/accountNumbers`, and
its migration 0004 promotes the full account number to the
`accounts.account_number` column. That column is the api side of the
§4.1 bridge.

## 6. Bronze artifact layout (for reference)

```
<bronze-root>/
└── <UTC-timestamp>/                e.g. 20260520T120000Z/
    ├── run.json                    manifest written by download.walk();
    │                               carries a `status` field
    │                               (in-progress → complete)
    ├── statements/
    │   └── <suffix>/
    │       ├── Brokerage-Statement_2026-04-30_<suffix>.PDF
    │       ├── 1099-Composite-and-Year-End-Summary---2025_2026-02-21_<suffix>.PDF
    │       ├── XXXX-X<suffix>.XML      the same 1099's machine-readable
    │       └── XXXX-X<suffix>.CSV      twins, named apart from the PDF
    ├── transactions/
    │   └── <suffix>/
    │       ├── <Nick>_XXX<suffix>_Transactions_<ts>.csv
    │       ├── <Nick>_XXX<suffix>_Transactions_<ts>.json   ← row source
    │       ├── <Nick>_XXX<suffix>_Transactions_<ts>.xml
    │       └── more-details.json   per-row "More"-modal contents,
    │                               written by default; absent when
    │                               download ran --no-more-detail
    └── screenshots/                debug-only (download --debug):
        └── tx-<suffix>-landing.html   landing-view HTML baseline. Never
                                    read by load; `prune` reclaims the
                                    whole screenshots/ dir from a
                                    complete dump. Absent without --debug.
```

The `status` field is the completeness signal `prune` and `load`
key on: `download.walk()` writes `"in-progress"` at run-dir
creation, rewrites the manifest as it goes, and atomically
overwrites it with `"complete"` at the end. A complete run can still
be short. An account entry with an `error`, or with a statements
`missing` count above 0, makes `download` exit 4. `missing` counts
the formats that failed, the rows that raised, and the rows of
Schwab's stated count that the walk never saw. A `--dry-run` writes its
manifest and its tx-history exports into a temporary directory, so
it leaves nothing under the bronze root. `load` skips a dump whose
`status` is anything but `"complete"`; a statusless legacy manifest
stays loadable. What `prune` reclaims is in the README's
[`prune` section](README.md#reclaiming-disk-prune).

The silver loader reads `run.json` for the document inventory and,
per document kind, parses these into `transactions`:

- **Statement PDFs** → `source='statement_pdf'` (also positions +
  cash, see §4.5).
- **Tx-history JSON** → `source='tx_history_json'`. The tx-history
  CSV / XML twins are sha256-keyed into `documents` for traceability
  but not re-parsed — the JSON carries the same set plus Schwab's
  `AcctgRuleCd`. A row's id is stable across exports of overlapping
  windows (§2.2). If `more-details.json` is present, the loader parses
  each record's dialog text (`more_detail.py`) into the matching
  transaction's `payload` under `_more` (keyed by
  `_tx_history_row_key`). See §6.0.
- **1099-Composite XML / CSV** → `source='form_1099b'` (the 1099-B
  sale lots; see §6a). XML preferred over the CSV twin. The lots also
  land in `closed_lots` (§9.2).
- **3rd-Party-Distribution letters** (the `Letters` doc kind) →
  `source='third_party_distribution'` (securities + cash transfers
  out; see §6b).

Two more passes fill the lot tables rather than `transactions`: the
statement pass writes `open_lots` (§9.1), and the realized-lot reports
(the Year-End Summary, inside the 1099 Composite PDF or on its own,
and the Gain/Loss Report) fill `closed_lots` and `cost_basis_methods`
(§9.2, §9.3).

Each kind has a parser module of its own:

- [`stmt_parse.py`](stmt_parse.py): the statements;
- [`letters.py`](letters.py): the distribution letters;
- [`form_1099b.py`](form_1099b.py): the 1099-B;
- [`realized_reports.py`](realized_reports.py): the realized-lot reports.

[`pdf_parsers.py`](pdf_parsers.py) and
[`tax_form_parsers.py`](tax_form_parsers.py) read a file and call them.

### 6.0 The More detail in silver

Each `more-details.json` record holds the dialog's whole text as
`raw_text`. The loader parses that text. It ignores the record's
`fields`, which the download leaves empty.

- The dialog prints each label on its own line and the value on the
  next line. Labels match without regard to case, so the older
  "Trade Transaction Details" dialog and the newer "More Details"
  dialog give the same keys.
- The keys: `trade_date`, `settle_date`, `action`, `quantity`,
  `price`, `principal`, `commission`, `industry_fee`,
  `accrued_interest`, `total`, `order_id`, `description`.
- `security_lines` holds the unlabeled security block (the name
  first) verbatim. `cusip` holds its last line when that is a CUSIP
  with a valid check digit.
- Values are stored as printed. The loader converts nothing.
- A label the newer dialog prints twice is stored once when both
  values agree, and as a list of both, in order, when they differ.
- The newer dialog's line after `Print` is stored as `action` when no
  `Action` label is printed.
- A line that is not one of the labels is never read as one. A wire
  or deposit dialog holds none, so its row gets no `_more`.

A row keeps the first detail it gets. A later export of the same row
fills `_more` only when the row holds none, or an empty one. A
`load --force` rebuild gives every row the detail its sidecars hold.
A silver built before the dialog was parsed holds rows without it; each
load of such a silver says so in one line, naming `load --force`, and
goes on (`REBUILD_ADVICE` in `load.py`, the `rebuild_level` table of
migration 0013).

### 6a. 1099-B sale lots (`source='form_1099b'`)

The 1099 Composite is the **authoritative annual record of sales**,
carrying cost basis and acquisition date per lot — data the
statement parser cannot see when a sale prints only as a bare
position delta rather than as an activity row. Parsed by
[`form_1099b.py`](form_1099b.py).

- **Format precedence.** Schwab ships the form as a PDF and, where it
  offers them, as XML + CSV twins. The twins share one base filename;
  the PDF is named apart (§6). All three share the manifest row (date
  and document name). The loader prefers the **XML** (OFX-2.x, cleaner
  per-field structure, an explicit `DTVAR` "Various" flag, a
  `TAXYEAR` element) and falls back to the **CSV**. The CSV is read
  when the XML is not on disk or does not parse. The PDF's 1099-B
  pages are not read; its Year-End Summary half is (§9.2). The
  `logical_doc_key` keys on the **base filename without extension**,
  so the XML and CSV twins dedup to one set of rows (whichever is
  parsed first wins; `--reparse` clears all formats at once).
- **Tax year** is taken from the content (`TAXYEAR`, cross-checked
  against the sold-date year), never the unreliable `.N` filename
  suffix.
- **One row per lot**, `kind='Sale'`. The payload carries
  `proceeds`, `cost_basis`, `acquired_date` (ISO / `'Various'` /
  null), `term`, `wash_sale_disallowed`, `quantity`, `security_name`,
  and the `noncovered` / `basis_not_shown` flags.
- **Cost-basis honesty.** A noncovered lot whose basis Schwab does
  not know renders `COSTBASIS=0`; silver nulls the promoted `cost_basis`
  for those (keeping the raw `0` + flags in payload) so a placeholder
  is never mistaken for a real zero. A genuine `$0` basis on a
  *covered* lot is preserved.
- **No ticker / CUSIP.** Neither the XML nor the CSV carries a
  security identifier — only `security_name`. `instrument_key` is
  therefore `NULL`; resolving the name to an instrument is gold's job
  (see INTEROP.md).

### 6b. 3rd-Party-Distribution transfers (`source='third_party_distribution'`)

These `Letters`-kind PDFs are the **only record of securities (and
cash) moved out of an account to a third party** — gifts to people /
DAFs, transfers to other custodians or accounts. The statements show
such a move only as an unexplained position drop. Parsed by
[`letters.py`](letters.py), with text from the same
pypdfium2 extractor the statement parser uses.

- Three known layout families, all outbound: a **wire** ("To the
  account of NAME at BANK"), a **cash transfer to a Schwab third
  party** ("Account name: NAME"), and a **securities transfer** (a
  `Symbol / Quantity / Market Value` table).
- **One row per security line** for a securities transfer (one for a
  cash transfer), `kind='Transfer Out'`. A letter worded as money
  coming in gets `kind='Transfer In'`. The payload carries
  `direction`, `transfer_kind` (`securities` / `cash`), `method`
  (`wire` / `schwab_third_party` / `unknown`), `counterparty`,
  `counterparty_bank`, `counterparty_account_suffix`, and `symbol` /
  `quantity` / `market_value` (securities) or `cash_amount` (cash).
  Securities transfers set `instrument_key` to the ticker.
- An unrecognized layout emits **no rows** and logs a warning, rather
  than corrupting the load.
- Each letter is parsed once per parser generation: its parse marker
  (§4.4) skips it on later loads, also when it yielded no rows.

## 7. Known gaps

- **Statement-PDF parser handles three layout eras** (2017-2019
  bare "Investment Detail" / "Transaction Detail"; 2020-2024
  "Investment Detail - X" / "Transaction Detail - X"; 2025+
  "Positions - X" / "Transaction Details"). Each tier is tried
  in turn. A transaction row prints its date as MM/DD; the
  2020-2024 layout prints the year too. The year comes from the
  printed period end. A date more than half a year before it takes
  the next year: a December statement lists its last trades by
  their January settlement dates. The manifest can date a statement
  before its printed period end, even in the year before; the
  printed one dates the rows and the snapshots alike. The manifest
  date's year stands in only where no period header reads. A line
  that opens with a full MM/DD/YY date is an option's expiry
  wrapped from the row above, not a row of its own.
- **A row whose amount does not read is left out.** The statement
  parser drops it without a message. The account-value check does
  not cover transactions.
- **Multiple overlapping transaction sources**. The same logical
  event can land in silver from more than one feed:
  `statement_pdf` (parser-derived, multi-year via quarterly
  statements), `tx_history_json` (Schwab-rendered, ~4-year "All"
  range), and `form_1099b` (a tax year's sale lots). They get
  different synthetic `activity_id`s (their content fields differ;
  the id does not depend on `source_sha256`), so all rows insert
  without UNIQUE conflict. Gold reconciles them: it dedupes
  `statement_pdf` ↔ `tx_history_json` by `(account, timestamp,
  amount, ±description)` preferring tx_history_json, and reads the
  1099-B lots as realized lots rather than as transactions (see
  INTEROP.md §4 + §8).
- **The 1099 Composite yields its sales only** (`form_1099b`,
  §6a). The other 1099 sections (DIV / INT / OID / MISC) are not
  parsed. A tax year available only as a PDF (no XML/CSV twin on its
  manifest row) is skipped and counted as `form_1099b_pdf_only`.
- **3rd-Party-Distribution transfers** (`third_party_distribution`,
  §6b) are mostly data the other feeds lack. A cash transfer may
  overlap a statement cash debit; gold dedupes it (INTEROP.md §8).
- **The per-row "More" detail pass runs by default; `--no-more-detail`
  opts out** — it adds one modal click per transaction, so an account
  with many transactions takes long, and `--no-more-detail` skips it
  when that cost is not warranted.

## 8. `account_registration` column (migration 0003)

Schwab's Trader API does not surface the per-account tax
wrapper (see `schwab-api/DESIGN.md` §4.10). The web feed
does — every statement PDF prints the registration label at
the top of page 1, adjacent to the account number. Migration
0003 promotes that label to a top-level column on `accounts`.

The column carries the **raw** Schwab label, verbatim.
`stmt_header.parse_account_registration` handles all three
layout eras (see §7). Each load sets the column on every row of an
account, from the first label among the statements that load
parsed. A later load that parses newer statements overwrites it. A
new `accounts` row, written when an account's manifest payload
changes (a new label or nickname, say), carries the registration forward from the account's latest
row. How gold maps this label to its canonical
`tax_wrapper` enum is owned by the wealthdb Schwab adapter — see
[the adapter doc](../../wealthdb/docs/adapters/schwab.md).

### 8.1 Registration labels

These are registration labels Schwab is known to print — i.e.
the values the `account_registration` silver column can carry.
Schwab's typography drifts a little across layout revisions: the
registered-mark glyph migrates between "Schwab One® International
Account" and "Schwab One International® Account", so the column
can hold both forms across snapshots. (How gold collapses such
variants and maps them to canonical wrappers is the adapter's
job — see [the adapter doc](../../wealthdb/docs/adapters/schwab.md).)

  Schwab One® Account
  Schwab One® International Account
  Schwab One International® Account
  Brokerage Account
  Schwab One® Custodial Account (UTMA)
  Schwab One® Custodial Account (UGMA)
  Schwab One® Custodial Account        (bare — silver could not
                                        disambiguate UTMA vs UGMA;
                                        see §8.2)
  Contributory IRA
  Roth IRA
  Rollover IRA
  Inherited IRA
  SEP-IRA
  SIMPLE IRA
  Education Savings
  Coverdell Education Savings Acct
  529 College Savings Plan
  Solo 401(k) / Individual 401(k)
  Trust Account

### 8.2 UTMA vs UGMA — resolved via holder-block markers

Schwab prints "Schwab One® Custodial Account of" as the
header line regardless of the underlying UTMA / UGMA
structure, so the header alone is not enough. Silver bridges
the gap by scanning the holder block immediately below the
header (still on page 1) for a "<state>UTMA" /
"<state>UGMA" marker (e.g. `TXUTMA` for a Texas UTMA) and
promotes the label to
`Schwab One® Custodial Account (UTMA)` or
`Schwab One® Custodial Account (UGMA)`. Silver does the
refinement because it understands the Schwab statement
format intimately; the wealthdb gold adapter then keys off a
single column without having to re-read bronze.

If neither marker is present (defensive — custodial
statements carry one), the bare
`Schwab One® Custodial Account` is preserved in the column; how
gold resolves the undisambiguated case is the adapter's call —
see [the adapter doc](../../wealthdb/docs/adapters/schwab.md).

This is the only place silver consults content below the
registration header. Every other wrapper distinction Schwab
makes IS in the header line ("Contributory IRA of", "Roth
IRA of", "Education Savings of", etc.), so the header alone
is sufficient for every wrapper except the UTMA / UGMA
split.

### 8.3 Tax-form filename fallback

For accounts whose statements do not yield a parseable
registration (e.g. a brand-new account that has not received
its first monthly statement, or one in an unparseable layout
era), the loader falls back to the documents table:

  `5498-ESA*.PDF`  →  "Education Savings"
  `5498*.PDF`      →  "Contributory IRA"  (generic-IRA default;
                                           Roth / Inherited /
                                           SEP / SIMPLE require
                                           5498-body parsing
                                           which silver does not do —
                                           gold can refine via
                                           documents.sha256)

5498 forms are uniquely issued for IRA / ESA accounts, so
their existence is itself a definitive signal. The fallback
fills only an account with no registration on any of its rows,
so it never overwrites a statement label.

### 8.4 Sanity histogram

At the end of every load, the loader logs the per-account
registration as a fixture-free smoke test:

  account_registration after load:
    …NNN  Schwab One® Account
    …NNN  Brokerage Account
    ...
    (W: K account(s) have NULL account_registration ...)

The WARNING line is suppressed when every account got a
label.

## 9. Cost basis and tax lots

### 9.1 Open lots (migration 0006)

The 2020-2024 statement layout prints one line per tax lot under each
holding. A lot line shows:

- units purchased, cost per share and cost basis;
- the acquired date;
- the unrealized gain or loss;
- on most statements, the holding days and the holding period.

`open_lots` holds one row per printed lot. A row carries the key of
its holding in `historical_position_snapshots` (`as_of_date`,
`account_external_id`, `instrument_key`) and `lot_index`, its place in
print order. Statements of the 2017-2019 and 2025+ layouts print no
lots.

Every figure is as printed:

- `term` is `SHORT` or `LONG`, from the holding-period column. It is
  NULL on statements without that column.
- `acquired_date` is ISO. It is NULL on the reinvested-dividend summary
  lot, which prints no date (endnote `r`).
- `unit_cost` and `cost_basis` are NULL when Schwab does not know the
  basis ("N/A please provide").
- A short lot has a negative quantity and cost basis, like its holding.
- An option lot's unit cost is per share of the underlying, not per
  contract.
- `footnotes` keeps the endnote markers: `t` (basis from a third
  party), `e` (edited by the holder), `r`, and `S` (short).
- `covered` is always NULL. Statements do not say whether a lot is
  covered.

A holding with several lots prints their total on a "Cost Basis" line.
A holding with one lot prints no total, so its `cost_basis` in
`historical_position_snapshots` is the lot's. A holding can continue
on the next page; its later lots and its total still belong to it.

The statement passes write `open_lots` together with the holdings. A
re-parse of a statement replaces its lots. A moved statement generation
(§4.4) purges the table with the other statement tables, and the
re-derive refills it.

### 9.2 Closed lots (migration 0007)

`closed_lots` holds one row per realized lot that a year-end tax
document prints. `document_kind` names the document:

- `form_1099b`: the 1099-B lots of the 1099 Composite XML or CSV
  (§6a). The same parse writes the `form_1099b` rows of
  `transactions`, which stay as they are.
- `year_end_summary`: the "Realized Gain or (Loss)" sections of the
  Year-End Summary. It is a PDF of its own, or the second half of the
  1099 Composite PDF. Its sections "not reported on Form 1099-B" carry
  the basis the 1099-B leaves out.
- `gain_loss_report`: the Year-End Gain/Loss Report. It also lists the
  realized lots of accounts that get no 1099-B.

A row carries the security as printed (`security_name`, and `cusip`
where the document prints one). `instrument_key` is the CUSIP, the
ticker, or an option's contract in the form the statements use
(`XMPL 01/16/2026 50.00 C`). The lot's figures are as printed:
quantity, acquired and disposed dates, proceeds, cost basis, wash sale
disallowed, market discount and realized gain. `term` is `SHORT` or
`LONG`. NULL means the document does not print the figure:

- a 1099-B row prints no realized gain;
- a Gain/Loss Report prints no wash sale, market discount, covered
  flag or Form 8949 box;
- the Year-End Summary prints "Missing" for an unknown basis, and the
  1099-B prints a placeholder 0.00 that silver nulls (§6a).

`covered` comes from the 1099-B's noncovered flag, or from the
subtitle of a Year-End Summary section. A section "not reported on
Form 1099-B" does not say, so its lots carry NULL. `form_8949_box` is
the box as printed; a section that names two boxes gives `C,F`.
`acquired_date` is ISO, or `Various` as printed. A short sale keeps
its printed, unsigned quantity and carries the endnote `S`.

The same lot can appear in several documents: a 1099-B lot is also in
that year's Year-End Summary, and a corrected 1099 repeats the
original. Silver keeps every copy, keyed by the document's
`logical_doc_key`. Gold reconciles them.

Every parse of a document replaces its rows. A Year-End Summary or
Gain/Loss Report is parsed once per parser generation, also when it
holds no lots: its parse marker (§4.4) skips it on later loads.
`--reparse` parses it again.

A Year-End Summary bond lot that prints an adjusted basis has a second
row of amounts under the first:

- the first row holds the proceeds, the cost basis, the wash sale and
  the gain;
- the second row holds the adjusted basis, the market discount and
  the adjusted gain.

The text extractor mixes the two rows, so the lot line does not read.
The parser then reads the lot from the words of the PDF page. An
amount belongs to the column whose heading it sits under, and to the
row it sits on. `cost_basis` and `realized_gain_loss` take the first
row. The adjusted basis and the adjusted gain go into the payload as
`adjusted_cost_basis` and `adjusted_gain_loss`. A lot that reads
neither way is left out, with a warning and a count in the load log.

### 9.3 Cost-basis methods (migration 0007)

A Gain/Loss Report prints the account's cost-basis methods above its
lots, one line per asset class, such as "Mutual Funds: First In First
Out". `cost_basis_methods` keeps them as printed, with the report's
document date as `as_of_date` and its tax year.

## Build

```sh
make build-schwab-web    # the base images, then the image
make test-schwab-web
```

The image builds on the shared `wealthdb/base-camoufox`
([`shared/images/base-camoufox.Dockerfile`](../../shared/images/base-camoufox.Dockerfile)),
which pins Camoufox and the Playwright release that matches it.
`requirements.txt` adds `pypdfium2` for statement text extraction.
