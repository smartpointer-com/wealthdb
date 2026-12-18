# swissquote — design notes

How the swissquote collector reads Swissquote's e-banking, and what
its database holds. The [README](README.md) says how to set it up and
run it.

## Why the web UI

Swissquote offers no API through which a retail client can read its own
portfolio:

- **PSD2 / Open Banking** — TPP-only (eIDAS cert required).
- **OpenWealth / `bankingapi.swissquote.ch`** — B2B-only (External
  Asset Managers, family offices). Retail requests are typically
  declined.
- **FIX API** — covers only the Forex/CFD margin sub-account, not the
  bank-account portfolio (equities, ETFs, bonds, funds).
- **PSD2 aggregators (Plaid, TrueLayer, Tink, etc.)** — no Swissquote
  coverage. Powens has it but is B2B.
- **Email feeds** — "document available" notifications carry no
  payload. The detail is only in the PDF behind the e-banking login.

That leaves the e-banking UI. It offers CSV and XLS exports for
transactions and positions, and PDF downloads for eDocuments (trade
confirmations, statements, fee notes).

## What `download` fetches

Each run walks a fixed sequence of pages with the stored session:

1. **Session check and account list.** Opens the eBanking root and stops
   if F5 bounces to `/my.policy`. Scrapes `#accountOverview/main`, where
   each account reads `<PRODUCT> <ID>` (for example `Trading 1234567`),
   into `accounts.json`.
2. **Portfolio overview.** On the Trading Platform `#portfoliooverview`
   route it triggers three exports: Positions (`positions.xls`), List of
   Assets (`list_of_assets.xls`, cash per currency and FX rates against
   CHF), and Export account overview (`account_overview.pdf`). It then
   scrapes each position's long name (a hover tooltip) and ISIN (the
   FullQuote link) into `position_details.json`. The Positions export
   carries only the ticker.
3. **Transactions.** On `#transactions` it sets the Period filter to the
   `--lookback` window and saves one CSV. Swissquote enforces no window
   cap, so there is no chunking. The date inputs ignore a plain
   `.fill()`, so the walk sets them through React's native value setter.
4. **Documents.** On the eBanking `#documents` route it sets the Period
   filter to the same window. It reads every `getPdfDocument` link and
   fetches each new PDF through Playwright's request API with the session
   cookie. A document whose id already sits in a complete earlier dump is
   skipped.
5. **Manifest.** Writes `run.json` with the customer number, the account
   entries, the window, and per-document metadata.

Both XLS files use the legacy binary `.xls` format. `load` reads them
with `xlrd`, since openpyxl does not read `.xls`.
`account_overview.pdf` stays in bronze; nothing parses it.

## Silver

The schema is `migrations/0001` to `0009`. Each dump loads in one
transaction, and already-loaded dumps are skipped.

- **Snapshots** (`accounts`, `positions`, `currency_balances`) are
  append-only, one row per snapshot and entity.
  - `accounts` inserts a row only when an account's payload changes.
    `account_product` comes from `accounts.json`. A dump without that
    file loads as one account keyed by the customer number, with an
    empty product.
  - `positions.name` and `positions.isin` come from
    `position_details.json`, joined on `(symbol, currency)`. They are
    NULL for a dump without that file.
  - `positions.source` is `live` for rows from the Positions export, and
    `pp:<doc_id>` for rows parsed from a **Portfolio Performance** PDF.
    Those PDFs are the year-end statements, and they give silver its
    historical snapshots. Re-parsing one replaces its rows. Cash lines in
    them are skipped; cash belongs in `currency_balances`.
    pypdf extracts their text (`collectorkit.extract`), and
    `pp_parser.py` reads it. `document_derivations` records each PDF
    parsed and the parser generation that parsed it. The generation is
    the fingerprint of `pp_parser.py` and the extraction keys. The keys
    name the versions of pypdf, fontTools and Python, and the
    extractor's code. A load parses only new PDFs. A change to any of
    these parses them all again. The extracted text is cached, so a
    change to the parser alone extracts nothing again.
  - A PDF the parser refuses is recorded with no rows, so only a new
    generation reads it again. A PDF that pypdf cannot read is not
    recorded, so the next load tries it again. Neither stops the load.
- **Transactions** load per account and CSV as a span replace. The span
  runs from the CSV's first row to its last, not over the requested
  window, because an export can hold fewer days than requested. A reload
  converges on Swissquote's current data.
  `run_snapshot_at` names the dump that wrote each row, so gold's change
  window reaches a restated row whatever its date. It is NULL on a row
  written before migration 0009.
- **Documents** are indexed in `documents` by content sha256 and
  Swissquote's document id. A later copy of an indexed id with other
  bytes is skipped with a warning; the first copy stays. The PDF stays
  on disk. The `payload` keeps
  the file name, document type, contract number, date and target user
  from the download URL. Only Portfolio Performance PDFs are parsed;
  Account Statement PDFs are cash ledgers and are indexed only.
  `account_overview.pdf` changes every run and is not indexed.
- **`manual/` files** are indexed with `source = 'manual'` when their
  sha256 is new, first seen at the file's modification time. A dump PDF
  with the same bytes takes over the row as an `auto` document.

Every position and transaction carries its own `currency`. Transaction
times are Europe/Zurich wall-clock in the CSV and stored as UTC epoch;
the original string stays in `payload`.

### `accounts.account_product`

The product label from `#accountOverview/main`. The scraper reads a
label that starts with a capital letter, including German diacritics,
followed by a 6- to 8-digit number. A label it cannot parse, such as one
that starts with a lowercase letter, is logged as a warning and left out
of `accounts`.

### Cost-basis columns

`positions` and `transactions` carry the figures a cost-basis reader
needs as columns (migrations 0006 and 0007). Each column holds the
source's figure as printed. Nothing is converted or rescaled. NULL means
the source states no figure. The `payload` keeps the full row.

`positions`:

- `average_cost` is the cost per unit, in the row's currency. A live
  row takes the export's "Unit cost". A statement row takes the
  Portfolio Performance "Average price".
- `price_quote` says how the row's prices are quoted: `unit`, or
  `percent` of nominal. The statement prints bond prices in percent.
  The live export prints every price per unit; a bond's unit is one
  unit of nominal.
- `market_value_chf` and `unrealized_gain_loss_chf` are the export's
  "Total value CHF" and "P&L Nominal CHF". Their difference is the
  position's CHF cost at the FX rates of its purchases.
- Statement rows leave the two CHF columns NULL. The statement states
  no P&L. Its CHF valuation stays in `payload`.
- `accrued_interest_chf` is a statement bond's accrued interest, the
  CHF amount printed on its own line under the bond's row, on top of
  the row's valuation. NULL on every other row.

`transactions` takes these from the CSV export, on every row type:

- `quantity`, `unit_price` and `accrued_interest`, as printed.
- `price_quote`: `percent` when the export marks the unit price with
  "%" (a bond trade), `unit` otherwise, NULL with no unit price.
- `fees`: the export's "Costs" cell.

A blank cell, or a placeholder with no digit, is NULL. A printed zero
stays 0.

## Gold

The wealthdb Swissquote adapter reads this silver. It derives, for
example, `tax_wrapper` from `accounts.account_product` and joins
instruments on `positions.isin`. See
[the adapter doc](../../wealthdb/docs/adapters/swissquote.md).
