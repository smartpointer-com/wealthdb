# schwab-web ↔ schwab-api interop notes

A focused cross-repo memo for the `schwab-api` maintainer
and the `wealthdb` gold-layer maintainer. It condenses
[DESIGN.md](DESIGN.md) §§4–5. Two silvers, one gold layer
that needs to converge them.

## TL;DR

- The two silvers' schemas are **aligned by column name** (`snapshot_at`,
  `account_external_id`, `payload` JSON, content dedup against the
  most-recent matching payload, synthetic-or-real `activity_id` as
  PK on transactions).
- But the **values** in `account_external_id` and `activity_id`
  inhabit **disjoint identifier spaces**. The two silvers cannot
  be natively joined.
- The gold layer needs an **explicit bridge per identifier**
  (full-account-number join for accounts; date-splice for
  transactions) and a **logical-document dedup** on the web side
  because Schwab regenerates PDFs per download.
- The schwab-api collector itself does **not** need to change (§6);
  everything else is gold-layer work.

---

## 1. Account identifier mismatch

| | `schwab-web` | `schwab-api` |
| --- | --- | --- |
| Column | `accounts.account_external_id` | `accounts.account_external_id` |
| Value | 3-to-5-digit account suffix (e.g. `"NNN"`) | Schwab opaque `hashValue` |
| Source | `…NNN` text in the account-selector dropdown | `/accounts/accountNumbers` response |
| Joinable? | **No** — there is no public Schwab mapping |

### Gold-layer bridge

Every Schwab statement PDF has the full account number printed
in its first-page header (typically `Account Number:
NNNN-NNNN`). The web loader parses that header
(`stmt_header.parse_account_number` — both the 2017-2019 inline
form and the 2020+ label-and-value-on-consecutive-lines form)
and writes the value into `accounts.payload` under
**`account_number_full`**, on every snapshot row of the account.
The value is stored **exactly as printed — dash kept**; the key
is set only when all of an account's statements agree on the
number (a disagreement logs a warning and leaves the key
absent). An account still lacking the key is filled from the
bronze statement PDFs on the next `load` run (a header-only
re-read; no `--reparse` needed). A key first set by an
incremental load is re-verified the same way against every
statement in bronze. So the key depends only on the statements in
the bronze tree, never on the order they were loaded in. Then:

```sql
-- Bridge. Normalize to digits-only on both sides: the api's
-- accountNumber is undashed, the web value keeps the printed
-- dash.
SELECT api_acct.account_external_id  AS api_hash,
       web_acct.account_external_id  AS web_suffix
FROM api.accounts api_acct
JOIN web.accounts web_acct
  ON replace(json_extract(api_acct.payload, '$.accountNumber'),
             '-', '') =
     replace(json_extract(web_acct.payload, '$.account_number_full'),
             '-', '');
```

For accounts without the key (no parseable statement header, or
conflicting headers), gold falls back to matching the web
suffix against the trailing digits of the api account number.
The pivot key is the web suffix (the customer recognizes it;
the api hashValue is opaque).

## 2. Transaction identifier mismatch

| | `schwab-web` | `schwab-api` |
| --- | --- | --- |
| Column | `transactions.activity_id` | `transactions.activity_id` |
| Value | Synthetic SHA-256 prefix of `<acct\|date\|amount\|description\|symbol\|ordinal>` (sha256-independent) | Schwab-supplied `activityId` |
| Stable across re-loads? | Yes (deterministic; sha256-churn-safe) | Yes |
| Joinable? | **No** — different value spaces |

All four web feeds — `statement_pdf`, `tx_history_json`, `form_1099b`,
`third_party_distribution` — share the **same** synthetic-id scheme
(content + an ordinal, sha256-independent). For a document the
ordinal is the row's position in its parsed rows. For a tx-history
export it counts the earlier rows of the export with the same date,
amount, description and symbol, so exports of overlapping windows
give a row one id. Ids collide across feeds only when the content
genuinely matches; in general the same economic event carries a
*different* id per feed, and gold reconciles by content, not by id
(see §4 + §8).

### Gold-layer bridge

**Date-splice, do not per-row-match across the boundary.**

```python
api_coverage_start = MIN(api.transactions.timestamp PER ACCOUNT)
api_coverage_day   = api_coverage_start - api_coverage_start % 86400

gold.transactions ⊇
    web.transactions  WHERE timestamp <  api_coverage_day
  ∪ api.transactions  WHERE timestamp >= api_coverage_start
```

The Trader API wins for any date it covers (real `activity_id`,
structured fields, no parser approximation). The web feed is the
backfill for pre-api dates. The split is by UTC day. A web row is
stamped at midnight, and the api download holds whole days, so the
api's first day comes from the api alone. A web row dated by
settlement, or an api row whose UTC day is not the day the web
prints, can still fall on the other side of the cut. Per-row matching
across the boundary is not reliable: the web parser leaves out a row
whose amount does not read, and substitutes synthetic descriptions.

## 3. Schwab regenerates PDFs per download (sha256 churn)

Schwab re-renders a statement on each download: the
**same logical statement** (same account, same period,
same Schwab-supplied filename) downloaded in two different
sessions yields **different sha256s** — multiple distinct
sha256s for one statement. Schwab almost certainly
stamps a generation timestamp or download-token into the PDF
on each request.

Effects on the web silver:

- `documents` is keyed on `sha256`, so it preserves every
  physical fetch (no data loss). But the **logical** document
  count is lower than the row count.
- `transactions` are unaffected: the synthetic `activity_id` is
  sha256-independent and the load gates on `logical_doc_key`, so a
  re-download does not duplicate rows (see below).

### Gold-layer mitigation

Dedupe `documents` on `(account_external_id, doc_date,
doc_kind, filename)` and keep one copy of each. Which one does not
matter: the copies hold the same statement.

```sql
WITH logical_docs AS (
    SELECT account_external_id, doc_date, doc_kind, filename,
           MIN(sha256) AS canonical_sha256  -- any one copy
    FROM web.documents
    GROUP BY account_external_id, doc_date, doc_kind, filename
)
SELECT d.*
FROM web.documents d
JOIN logical_docs ld
  ON d.sha256 = ld.canonical_sha256;
```

Within one feed, transactions are **deduped at the silver level**:

- a statement re-downloaded with a new sha256 keeps its ids, since
  `activity_id` is sha256-independent and `INSERT OR IGNORE`
  skips a row already held;
- a tx-history row keeps one id across exports of overlapping
  windows (§2). Migration 0009 collapses duplicate rows held under
  ids keyed on a row's position in the export file.

Gold does **not** need a second dedup pass for these duplicates. The
overlap gold still handles is across feeds (§7: `statement_pdf` and
`tx_history_json` covering the same logical event).

## 4. Tax-form structure has no api equivalent

The web feed downloads 1099 Composite as PDF + XML + CSV.
The XML carries structured tax-lot data (cost basis, term,
wash-sale flag, schedule breakdown) that the Trader API does
not surface — the api only emits `TRADE` activity rows without
IRS-level categorization.

### Gold-layer mitigation

**The 1099-B parser lives in silver** (`source='form_1099b'`,
DESIGN.md §6a): per-lot proceeds, cost basis, acquisition date,
term, and wash-sale flag land in the row `payload`. Silver also keeps
the 1099-B lots, and the realized lots of the Year-End Summary and the
Gain/Loss Report, in `closed_lots` (DESIGN.md §9.2). Gold reads
`closed_lots` into its realized lots, every tax year, and marks one
document per account and tax year as primary (see §8.1). The
`form_1099b` rows of `transactions` do not reach gold's transactions;
the statement and history feeds carry the sales. Remaining 1099
sections (DIV / INT / OID) are unparsed. **Do not** modify the api
silver — the data simply is not in the api.

## 5. No live position snapshots in web silver

The api silver emits positions per dump run; the web silver has
no live per-dump positions. Web position history is
statement-cadence instead: `historical_position_snapshots` holds
the per-statement holdings parsed from the statement PDFs
(DESIGN.md §4.5). One account and period end holds the rows of one
statement; a second statement for the same account and period end
does not overwrite them. The 2020-2024 statements also print each holding's
tax lots, which silver keeps in `open_lots` (DESIGN.md §9.1); gold
reads them as the holding's open lots, beside its position row. The
1099-B parser (§4) yields sale lots, not positions.

### Gold-layer mitigation

For pre-api dates, mark position gaps explicitly. Do **not**
interpolate. Mid-year positions for a historical date can be
recomputed from the statement-transaction feed
(silver carries the activity; gold can replay it).

---

## 6. Asks for `schwab-api` (none)

The api silver already carries what the merge needs:

- **`account_number` is promoted as a column on `accounts`**
  (api migration 0004). The api gets `accountNumber` back from
  `/accounts/accountNumbers`; the promoted column spares the
  gold bridge above a `json_extract` step.

Everything else is web-side work or gold-side work. The api
silver is correct as-is.

---

## 7. What the web feed does not carry

These gaps are listed in [DESIGN.md §7](DESIGN.md). The gold adapter
handles each as the table says:

| Gap | Impact on gold |
| --- | --- |
| The statement parser leaves out a row whose amount does not read | The row is absent; gold can detect the gap with a row-count sanity check |
| Overlapping transaction sources (`statement_pdf` + `tx_history_json` + `form_1099b`) | Same logical event can land more than once with different synthetic `activity_id`s. Gold dedupes statement↔tx-history by (account, timestamp, amount, ±description) preferring `tx_history_json`, and leaves `form_1099b` out of its transactions (§8.1) |
| Per-row "More"-modal data may be absent | Captured by default (~1 click/transaction); `--no-more-detail` opts out. When the sidecar is present, silver parses each dialog into `payload._more` (`settle_date`, `cusip`, `principal`, `commission`, `industry_fee` and more; values as printed, see DESIGN.md §6.0) |
| `form_1099b` lots have no ticker/CUSIP — `security_name` only | Gold reads the name as a ticker or an option contract and bridges it like any web key (§8.1) |
| `third_party_distribution` cash transfers may overlap a statement cash debit | Gold dedupes cash distributions against external flows; securities distributions are new data (§8) |
| `account_number_full` is absent for accounts with no parseable (or conflicting) statement headers | Gold falls back to suffix matching for those accounts (see §1) |

---

## 8. Gold-layer hand-off: the 1099-B and distribution sources

The gold adapter (`wealthdb/internal/silver/schwab/`) reads the
1099-B lots from `closed_lots` as realized lots and leaves the
`form_1099b` transaction rows out (§8.1).
`supersedeStatementCashWithDistributions` makes a cash
distribution authoritative over a matching statement / tx-history
cash debit. Securities transfers route through
`externalFlowKinds`, drawing their net-flow magnitude from
`market_value` / `cash_amount`.

### 8.1 `form_1099b` — realized lots, not transactions

A 1099-B lot is a tax record, not a cash movement. A closed short
prints the premium of its opening sale as proceeds on the closing
date, and an order filled in several lots prints as several sales.
The `statement_pdf` and `tx_history_json` feeds book each sale as
cash, once.

- **Transactions.** Gold's transactions take sales from the statement
  and history feeds only. The `form_1099b` rows of `transactions` do
  not enter.
- **Realized lots.** Gold reads every row of `closed_lots`: the
  1099-B, the Year-End Summary and the Gain/Loss Report, every tax
  year. Per account and tax year, the best document kind present is
  primary (1099-B, then Year-End Summary, then Gain/Loss Report), and
  within it the latest document. Figures map as printed; a `null`
  cost basis stays NULL.
- **Instrument resolution.** `form_1099b` rows have **no ticker or
  CUSIP** — `instrument_key` is `NULL`, the only identifier is
  `security_name`. Gold reads a plain ticker or an option contract as
  that key and bridges it like any web key. A name of neither shape
  becomes the lot's instrument hint rather than being dropped.
- **Tax year** is the form's `tax_year` (form content, not filename).

### 8.2 `third_party_distribution` — transfer flows out

- **Securities transfers** (`payload.transfer_kind == "securities"`)
  are **new** data — no other feed records them; the statements show
  them only as an unexplained position drop. Map `kind='Transfer Out'`
  → `TxKindTransferOut`; the row carries `symbol`/`instrument_key`,
  `quantity`, and `market_value` (the external-flow magnitude). The
  holding drops by the transferred quantity across the letter date.
- **Cash transfers** (`payload.transfer_kind == "cash"`, `method` ∈
  {`wire`, `schwab_third_party`}) are money leaving the household, so
  a cash `kind='Transfer Out'` maps to `TxKindWithdrawal`, not
  `TxKindTransferOut`. A cash transfer **may overlap** a
  `statement_pdf` / `tx_history_json` cash debit for the same
  movement. Run them through
  the cross-feed external-flow dedup (3-day / 0.5%-amount
  tolerance); when matched, treat `third_party_distribution` as
  authoritative (it names the counterparty). Do **not** sum a cash
  distribution and a matching statement debit.
- `payload` also carries `counterparty`, `counterparty_bank`,
  `counterparty_account_suffix`, and `direction` for the transfer-flow
  surface.

### 8.3 Gold-side implementation

- `sourceFORM1099B = "form_1099b"` and
  `sourceThirdPartyDistribution = "third_party_distribution"`
  constants sit alongside `sourceStatementPDF` / `sourceTxHistoryJSON`.
- `webKind` maps `"Transfer Out"` to `TxKindTransferOut` for a
  securities transfer and to `TxKindWithdrawal` for a cash one
  (`distributionIsCash`), and `"Transfer In"` to `TxKindTransferIn`.
- `transactionsBeforeAPIStart` skips the `form_1099b` rows;
  `RealizedLots` (`realized.go`) reads `closed_lots`.
- `third_party_distribution` rows route through `externalFlowKinds`
  so they affect `net_flow`; securities transfers carry a position
  effect and cash transfers get the dedup-against-statement
  treatment.
