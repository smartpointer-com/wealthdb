# ubs-web — design notes

This document describes what the `ubs-web` silver carries and how it
lines up with the PSN-fed silver from the sibling
[ubs-psn](../ubs-psn/) collector — the source-specific facts a
reader needs to understand the two UBS feeds. It supplements the
schema comments in
[migrations/0001_initial.sql](migrations/0001_initial.sql); read
that file for column-level definitions, this file for the
feed-shape detail.

How gold actually merges the two UBS silvers (join keys, splice
rules, sign conventions, which feed wins) is owned by the wealthdb
UBS adapter — see [the adapter doc](../../wealthdb/docs/adapters/ubs.md).
The notes below describe the silver shapes that make those merge
decisions possible, not the merge policy itself.

The companion silvers, by path:

| Silver | Source | Coverage | Default path |
| --- | --- | --- | --- |
| `ubs-web` | Web scrape via Playwright + PDF reconstruction | Live-fetch tables: recent transactions window + on-demand positions + a PDF document index. Historical tables: quarterly position snapshots and monthly cash balances reconstructed from the bronze PDF archive, back to the earliest statement available | `$XDG_DATA_HOME/wealthdb/ubs-web/ubs-web.db` |
| `ubs-psn` | UBS PSN nightly SFTP feed | Forward-only daily snapshots + events, from agreement go-live date | `$XDG_DATA_HOME/wealthdb/ubs-psn/ubs-psn.db` |

The two sections before §1 say why ubs-web reads the website and how it
relates to ubs-psn. The sections after §6 describe its scripts, its
raw files, its database and its session.

## Why this design

[`ubs-psn`](../ubs-psn/) already
ingests UBS Private Standard Network (PSN) SFTP feeds, which carry
the canonical trade confirmations, MT940 cash statements, MT535
holdings, FX rates, and master data. PSN is the right channel for
going-forward data. It has one inflexible limitation: **UBS only
publishes to PSN going forward from the day the agreement is
activated.** Historic data — months or years of statements,
transactions, and tax PDFs already accumulated in the customer's
netbanking archive — is not available over PSN and never will be.

The remaining channel for that historic backfill is the UBS
Switzerland retail netbanking web UI, which exposes:

- **eDocuments archive** — multi-year PDF history of account
  statements, custody/portfolio statements, tax statements,
  trade confirmations, fee notes, corporate-action notices.
- **Transaction history exports** — CSV/PDF exports of cash-account
  transactions for arbitrary date ranges.
- **Position / portfolio statements** — periodic custody-account
  PDFs.

UBS does not expose any retail-accessible read API for any of this:

- **PSD2 / Open Banking** — Switzerland is outside the EU PSD2
  regime; UBS's published APIs target External Asset Managers and
  corporate treasury (OpenWealth, OpenBanking.swiss), not retail
  customers reading their own data.
- **PSN SFTP Pull** — see above; covers going-forward only.
- **PSD2 aggregators (Plaid, TrueLayer, Tink, Powens, etc.)** — no
  meaningful UBS Switzerland retail coverage.
- **Email feeds** — UBS sends "new document available" notifications
  with no payload; the parseable detail is only inside the PDF
  behind the netbanking login.

This toolkit automates the netbanking-web channel under Playwright
so a one-off historic backfill is feasible without manually
clicking through years of archive listings.

Every fresh login needs a UBS Access App scan of a QR challenge.
Unattended cron is therefore impossible. The toolkit is
human-triggered: one scan per fresh session. Later runs reuse the
persisted session cookie until UBS invalidates it.

## Relationship to ubs-psn

UBS has two collectors in this repo: this one and the sibling
[ubs-psn](../ubs-psn/). They are separate collectors with separate
silver DBs — `ubs-psn` lands in `ubs-psn.db` (canonical PSN MT/XML),
`ubs-web` lands in `ubs-web.db` (web-scraped statements +
PDF-derived rows) — that the wealthdb UBS adapter consumes side by
side.

The two silver shapes overlap (both produce transactions, holdings,
account-level snapshots) but differ in fidelity: PSN is the
authoritative source for any date where both feeds carry the same
event; `ubs-web` is the only source for historic dates before the
PSN agreement was activated. The two feeds therefore splice on a
per-relationship cutover date — see [DESIGN.md](DESIGN.md) and
[the adapter doc](../../wealthdb/docs/adapters/ubs.md) for how gold
reconciles them.

## 1. The two UBS feeds

Both silvers expose the same logical entities (accounts, portfolios,
positions, transactions) plus a few feed-specific extras. The web
silver is the **historical source of truth** (it carries multi-year
data PSN cannot); PSN takes over from its activation date forward.
The two feeds splice on a per-relationship cutover date: web before
it, PSN after it. Documents (PDFs) are web-only — PSN has no
equivalent.

How gold reconciles the overlap (which feed wins per entity, the
exact join keys and splice boundary) is owned by the wealthdb UBS
adapter — see [the adapter doc](../../wealthdb/docs/adapters/ubs.md).
The sections below document the silver-side facts that make the
splice possible.

## 2. Identifier conventions

The schema header in [migrations/0001_initial.sql](migrations/0001_initial.sql)
defines every identifier. Recap of the cross-silver join keys:

| Entity | Web silver | PSN silver | Join condition |
| --- | --- | --- | --- |
| Banking relationship | `banking_relationship_id` (UBS opaque token), plus `account_number_prefix` (e.g. `BBBB AAAAAAAA`) and `description` | `relationship_id` (the SFTP server name, e.g. `SFTPCH01`) | **Manual config required** — there is no shared key. See §3.1. |
| Portfolio | `portfolio_external_id` (e.g. `RNNN`) + `base_currency` (e.g. `CHF`, from positions.csv "Valued in:" footer) | `portfolio_external_id` (= UBS `PrtflId`) + `PrtflKey.PrtflCcyIsoCd` in payload | Equality on `portfolio_external_id` |
| Cash account | `account_external_id` = IBAN no-spaces uppercase (e.g. `CHKKBBBBRRRRAAAAAAAAC`); plus parallel `account_acct_id_psn_form` (e.g. `RRRR000000AAAAAAAA0000C`) computed by the web loader | `account_external_id` = IBAN per `psn/migrations/0001` comment; the PSN payload also has UBS `AcctId` in the 21-char form | Equality on `account_external_id` (IBAN) OR equality on `account_acct_id_psn_form` ↔ PSN payload `AcctId`. Either works. |
| Safekeeping account | Not surfaced by the web feed (§3.4) | `account_external_id` = UBS safekeeping code (e.g. `BBBB-AAAAAAAA.S1`) | PSN only. |
| Instrument | `instrument_isin` (ISO 6166 ISIN-12) on `positions` | `isin` on `instruments` / `holdings` | Equality on ISIN |
| Transaction | `(transaction_external_id, account_external_id)` compound PK — UBS reuses the Transaction no. for both debit + credit sides of an inter-account transfer | `event_external_id` (derived from the SWIFT message reference), unique per event | **DO NOT JOIN** — the two ID schemes do not overlap. See §3.6 for the date-splice-only merge strategy. |

## 3. Per-entity silver shapes

This section documents the identifiers and entity shapes each feed
carries. How gold pairs them across the two silvers (config schema,
join keys, which feed wins) is owned by the wealthdb UBS adapter —
see [the adapter doc](../../wealthdb/docs/adapters/ubs.md).

### 3.1 Banking relationships

An e-banking login can hold 1+ banking relationships.
PSN sees each as a separate SFTP endpoint, named like `SFTPCH01`.
Web sees each as an opaque `bankingRelationId` URL token.

**There is no shared key**, only proxies the silver surfaces:

- `account_number_prefix` — the 12-char shared prefix of all
  account numbers under the relationship (`BBBB AAAAAAAA`).
  PSN's `AcctId` values can be sliced to derive the same prefix
  (positions 1–4 + reformat the middle).
- `description` — the web silver leaves
  `banking_relationships.description` empty by default, a slot for
  a human label pairing each web relationship with its PSN
  counterpart.

When `download.py` runs against a different relationship
(after it is switched in the UBS UI), a new
`banking_relationships` row appears with its own opaque token.

### 3.2 Portfolios

PSN's `portfolio_external_id` is UBS's `PrtflId` (4-char code
like `RNNN`). The web `positions.csv` "Portfolio" column carries
`<account_number_prefix> <PrtflId>` — e.g. `BBBB AAAAAAAA RNNN`.

Portfolios and accounts are **separate entities** in silver:
`portfolios` is keyed by `(snapshot_at, portfolio_external_id)`,
`accounts` carries a nullable `portfolio_external_id` foreign
key. A portfolio never owns positions / balances directly — they
hang off cash and safekeeping accounts.

**Two kinds of portfolio rows can appear in web silver:**

1. **Real customer-facing portfolios** that appear on the
   UBS homepage as separate tiles. The web loader pulls one
   `positions_<sha>.csv` per portfolio via the `portfolioUid`
   anchors enumerated from the homepage.
2. **A synthetic catch-all portfolio** that the consolidated
   default view (`positions.csv`, the `preselectFirstPortfolio
   =true` route) uses to file accounts that are not attached to
   any real portfolio. The web loader processes per-portfolio
   CSVs first, then the consolidated CSV, and only inserts
   accounts + positions for `(account, isin)` pairs not yet seen.
   Net effect: real portfolio assignments win; the catch-all only
   ever owns the genuinely-unattached accounts.

**Web loader contract:** when parsing each positions.csv,
extract the trailing token of the "Portfolio" column (split on
whitespace, take the last word) as `portfolio_external_id`.
Store the full original string in `portfolio_full_id` for
traceability. Read the "Valued in: <CCY>" footer line and write
it as `portfolios.base_currency`. The catch-all is a real row in
silver, distinct from the customer-facing portfolios.

### 3.3 Cash accounts

Web shows the IBAN with spaces (`CHKK BBBB RRRR AAAA AAAA C`,
e.g. UBS Switzerland uses `BBBB = 0023`).
The web loader normalizes it to `account_external_id`
(`iban_canonical` in [landmarks.py](landmarks.py)):

- It strips the whitespace and upper-cases the letters.
- It refuses anything that is not a CH IBAN shape. UBS reuses the
  column for a maturity date or a loan term.

PSN's loader stores the IBAN in `cash_accounts.account_external_id`
per the schema comment. The same canonical form on both sides
means equality joins.

#### IBAN ↔ PSN AcctId conversion

The PSN payload also carries `AcctId` in a 21-char UBS-internal
form (`RRRR000000AAAAAAAA0000C`). The relation between an IBAN and
the AcctId, for UBS Switzerland personal accounts:

```
IBAN structure (with spaces):
  CH<chk:2>  <bank:4>  <branch:4>  <base:8>   <chk:1>
  CHKK       BBBB      RRRR        AAAAAAAA   C

AcctId structure (21 chars, no spaces):
  <branch:4> <0000>    <00><base:8>  <0000>   <chk:1>
  RRRR       0000      00 AAAAAAAA   0000     C
```

So given a canonical IBAN `CH<chk:2><bank:4><branch:4><base:8><chk:1>`
of length 21, the AcctId is:

```
acct_id_psn_form = branch + "0000" + "00" + base + "0000" + chk
                 = iban[8:12] + "000000" + iban[12:20] + "0000" + iban[20]
```

The web loader computes `account_acct_id_psn_form` from the IBAN
and stores it as a parallel column, so both the IBAN and the
21-char AcctId form are present in both silvers.

#### Accounts PSN sees but web does not

PSN can report internal UBS booking accounts that the customer UI
does not expose. The web feed has no rows for them at all —
they exist only on the PSN side.

### 3.4 Safekeeping accounts (securities depots)

PSN exposes them directly (`safekeeping_accounts` table); web
does not surface them as first-class rows. The web `positions.csv`
flattens everything to portfolio + product, hiding the depot
layer. The web `positions.portfolio_external_id` does link to
`psn.holdings` (which carries both `safekeeping_external_id` and
`isin`), though not strictly 1-to-1 — multiple safekeepings can
exist under one portfolio.

Per-safekeeping attribution from web data would need the
"Investment positions (custody account)" navigation tree, which
exposes the depot hierarchy. The collector does not scrape it.

### 3.5 Positions (snapshots)

Both silvers emit complete snapshots. Web is on-demand (one per
`download.py` run); PSN is daily.

The two `positions` shapes differ in fidelity. PSN's `holdings`
carry the full safekeeping / portfolio hierarchy and the
authoritative pricing snapshot per (safekeeping, instrument). The
web silver's `positions` table flattens that hierarchy: one
portfolio code per row, no safekeeping link, market value in
portfolio base currency only. What the web rows add on top is
`cost_price`, `lending_value`, `lending_value_ratio`,
`description`, etc. — fields PSN does not carry. The web
`positions` rows key on `portfolio_external_id` + `instrument_isin`.

**Cash positions** (the "Liquidity - Accounts" rows in
positions.csv) carry `account_external_id` as the canonical IBAN
per §2, the same form PSN's `cash_balances` use.

### 3.6 Transactions (the splice)

This is where the two UBS feeds meet. Rather than matching
individual transactions, the histories splice on a date boundary:
web before PSN's go-live, PSN after it. The wealthdb UBS adapter
owns the actual cut — see
[the adapter doc](../../wealthdb/docs/adapters/ubs.md). The
silver-side facts that make a clean date-splice possible:

- **Both silvers promote `value_date`.** PSN's `events.timestamp`
  is the MT940 booking/value date; web's `transactions.value_date`
  is the CSV "Value date" column. Identical by construction for
  cash movements in the overlap window, so the splice needs no
  per-row matching.
- **The cutover date is derivable from PSN silver:** PSN's feed
  go-live for a relationship is `MIN(snapshot_at)` in
  `psn.dump_runs`.
- **Inter-account transfers carry both sides.** UBS reuses the
  same `Transaction no.` for the debit row in the source account
  and the credit row in the destination account; the web silver
  uses a compound PK on `(transaction_external_id,
  account_external_id)` so both rows survive a per-account splice.
  The shared number is not only a key hazard: it is an identity
  the gold adapter re-exports as `payload.bank_ref`, and gold's
  internal-transfer matcher pairs the two rows on it without
  looking at their amounts.
- **One number, several movements — WITHIN one account.** The
  compound PK above answers the case UBS reuses a number ACROSS two
  accounts. It does not answer the case the bank reuses one within a
  single account, and the bank does, in two shapes. A deposit product
  (a call deposit, a fixed-term deposit) stamps the number derived from
  its own serial on every increase, decrease, repayment and monthly
  interest payment, so the product's whole life shares one number; and
  a cross-border payment carries the correspondent bank's third-party
  charge under the number of the payment it belongs to. Keyed on the
  bare number those rows overwrite each other, and because the write is
  an `ON CONFLICT` upsert it is indistinguishable from a re-load of the
  same row: nothing fails, nothing is logged, and the survivor looks
  like a complete account. `_assign_export_txn_ids` therefore leaves the
  bare number on exactly one member of the group and gives every other a
  suffix derived from its own content, the way the statement era
  suffixes the legs of a split movement. Which member that is is
  not re-decided per dump: UBS clamps its transactions UI and
  `--lookback` is a window, so a run routinely sees only PART of a
  group, and re-auctioning the number there would overwrite the row that
  held it and store the newcomer a second time — the silent loss this
  scheme exists to prevent, by the back door. So the row silver already
  holds the number under keeps it; a window that does not cover that row
  leaves the number untouched and suffixes every member it does carry;
  and only a group no row holds yet picks, where the largest movement
  takes it — the advice pass is keyed by the bare number, and an advice
  names the payment rather than the fee beside it. The holder is
  recognized by its movement even when the bank has since restated the
  security's name on it: the one member matching the holder's dates,
  amounts and kind in everything but Description1 keeps the number and
  takes the new name, rather than landing again beside itself. The suffix is
  content-derived rather than positional — bar the ordinal separating
  two rows identical in every movement field — so a dump covering a
  different slice of the same group converges on the same rows.
- **The two transaction-ID schemes do not overlap.** Web uses
  UBS's "Transaction no."; PSN derives event IDs from SWIFT
  message references (`mt515:…`). There is zero overlap between
  the two ID spaces, so per-row identity matching is not
  possible — the date-splice is the only safe merge.

**Note on Trade date vs Value date.** Web's CSV has four dates per
row: Trade date, Trade time, Booking date, Value date. PSN MT940
exposes booking + value date. Both silvers promote **Value date**
as the splice key for consistency.

**Three eras, not two.** The web silver's `transactions` table holds
two of them. Rows from the live CSV export carry UBS's "Transaction
no." as their `transaction_external_id`; rows reconstructed from the
Account-Statement PDF archive (migration 0002, §3.8) carry a
collector-minted content hash prefixed `stmt:`. The MT940 feed is the
third, in the PSN silver, with ids prefixed `mt940:`. The three id
spaces are disjoint by construction, so the prefix — or its absence —
is the era a row belongs to, readable without decoding a payload.

**The advice era: the leg the export never saw.** UBS does not issue
the CSV export for every account kind — a managed mandate's cash
sub-account has none — and the MT940 feed reaches back only as far as
its own go-live. For a transfer into such an account in the years
between, silver holds the debit leg and nothing receiving it: capital
leaving a payment account and arriving nowhere, so a consumer that
pairs legs to recognize an internal move sees money leave the
household that never left.

UBS does record that leg, in a document. It issues a Credit Advice to
the account a payment lands on and a Debit Advice to the account it
leaves — one PDF per side, each addressed to its own account, and
**both printing the same TRX-No.**, which is the "Transaction no." the
export puts in its id column. The loader parses those advices and
stores the movement under that bare number with the advice's OWN
account, which is not a new id scheme but exactly the shape the
compound primary key was built for (§3.6 above, migration 0001): the
missing leg lands beside the leg the export already holds, and a
consumer that pairs legs on a shared transaction number finds both.

Two consequences follow from the advice's id:

- **An advice never overwrites.** It states four facts — direction,
  amount, currency, and the booking and value dates — where the export
  and the feed state all of those plus the booking type, the
  counterparty and the trade date. Because the two feeds meet on the
  same key here, the insert is `ON CONFLICT DO NOTHING`: the advice
  fills a hole, it does not restate a row that already has an owner.
- **An advice is written beside the statement ledger.** A statement row
  is keyed by a minted `stmt:` hash, so the very booking an advice names
  can sit on the same account under an id the primary key never collides
  with: an advice is often issued for a payment the account's own
  statement goes on to print. Both rows are written. The UBS adapter
  keeps the ledger's row where it holds the advice's movement (same
  account, currency, column and magnitude, on either date), one advice
  per ledger row. The ledger row carries a booking type and reconciled
  against the statement's printed running balance.

The price is that the prefix rule above does not identify the rail
on its own: an advice row has no prefix and is not an export row. What
distinguishes it is its payload, which carries `document` =
`payment_advice_pdf`; that marker is also what the loader's
document-generation purge deletes on, so advice rows re-derive when the
parser moves without the delete reaching an export row.

Not every document UBS labels an advice is a payment. Other bank
notices, such as an interest settlement or a fee bill, wear the same
label, and none prints a TRX-No. The absence of one is what rejects
them: a document that does not state the id its row would be keyed by
is not a movement the parser can place, and stays in the `documents`
catalog alone.

The two web eras also write the amount columns to different conventions,
because each records what its own source states. `amount_debit` /
`amount_credit` on an export row are the CSV's "Debit" / "Credit" cells
verbatim, already signed by the sheet; on a statement row they are the
figures the statement *prints*, and a statement prints a debit as a
positive figure in its debit column (a printed trailing minus is the only
thing that makes a stored figure negative). An advice row follows the
printed convention too: the advice states one unsigned total and says
which way it moved in its headline, so the figure goes in the column the
headline names. What the eras do state identically is *which* column
carries the figure. A consumer that needs a signed amount must therefore
take the direction from the column, not from the stored sign — which is
what the adapter's projection does.

The PDF archive reaches further back than the export window and the
feed, and its coverage runs forward into both. Silver keeps each era's
rows as it finds them: the statement loader dedups only *within* the
archive (the same booking printed on a monthly and an annual statement
hashes identically, so the upsert collapses it), but nothing in silver
reconciles a statement row against the export's or the feed's record of
the same booking — the ids do not meet, and silver does not decide merge
policy. The wealthdb UBS adapter owns that reconciliation: see the
reconcile table in [the adapter doc](../../wealthdb/docs/adapters/ubs.md).

**A batch order becomes its payments.** The statement books a batch of
e-banking payments as ONE movement carrying the batch total, listing the
beneficiaries under it and closing the list with a `<N> times <rail>`
trailer. Left whole, that row is several unrelated payments added
together, and nothing downstream can take it apart: the narrative is
every beneficiary concatenated and the amount is a sum nobody was paid.
The loader stores one row per payment instead, so every consumer sees
plain single transactions.

The trailer is what makes the batch legible, and it is printed by
booking type rather than belonging to one — `MULTI E-BANKING ORDER` and
`MULTI PAYNET ORDER` both bundle, and the same trailer closes an
ordinary single order with `1 times`. The parser therefore matches the
shape, not the booking type: every bundle the statement can print is
split, including types not yet seen, and every single order is left
alone by construction.

A split is only taken when it can be proved, because a wrong one moves
money between beneficiaries: as many payments must be found as the
trailer counts, AND they must add up to the movement's printed total.
A movement that fails either check is stored whole.
Each payment keeps only its own narrative lines, and its own
counter-account and mandate markers are read from those lines rather
than inherited from whatever else the batch contained; the printed
running balance belongs to the last payment, since the balances between
them were never printed. The row ids are the movement's content hash
suffixed with the payment's position, so a batch re-read from the annual
statement still dedups against the monthly one, and identical amounts
inside one batch stay apart. `payload.multi_leg` records the position,
the count and the rail. A statement that prints the batch whole beside
one that lists its payments leaves both in silver, under the movement's
id and its payments' ids. The UBS adapter keeps the payments, so the
total is never counted both whole and in parts.

### 3.7 Documents (PDFs)

Web-only — PSN has no document concept. The silver `documents`
table is one row per PDF, indexed by date and type. The scraped rows
carry no account or portfolio. A supplied Statement of assets carries
the portfolio its body prints (§3.7a).

The PDF binaries live on disk under
`<bronze-root>/<dump-ts>/documents/`, named by their content hash
(`<sha256>.pdf`) — the silver `documents` table only indexes them.
Content-addressed naming means an unchanged document keeps the same
filename across runs (UBS otherwise serves it under a fresh per-session
token each time), so the tree does not accrete a new name per
re-download and each document gains a stable cross-run identity
(`content_sha256`, recorded in `run.json`) for later dedup tooling. The
loader is filename-agnostic — it catalogs every `*.pdf` in `documents/`,
taking token and label from the manifest where it lists the file — so
dumps with token-named PDFs load the same way.

A document the archive never listed has no manifest entry and so no
label; §3.7a covers how one is taken in.

### 3.7a Documents the bank delivers by hand

Not every document UBS produces reaches the e-banking archive. A
statement the bank runs on request — a Statement of assets for a
month-end it never published one for, say — is delivered directly and
appears in no listing, so `download` cannot reach it and no listing row
describes it.

Those PDFs are placed in `<bronze-dir>/supplied-documents/` and indexed
by the same `documents` table as the scraped archive, which is what
carries them into the historical walk (§3.8) with no second pipeline.
Four properties make that safe:

- **The directory is not a run dir.** Its name is not a UTC-timestamp
  slug, so `scan_bronze` never walks it as a dump and `prune` cannot
  delete it — the one deletion path that takes a whole directory accepts
  only `<bronze>/<run-slug>`. It sits INSIDE the bronze tree all the
  same, which is what keeps silver reproducible from bronze alone: a
  directory reachable only through a CLI flag would be dropped by every
  `--force` rebuild and every flag-less nightly load.
- **The document identifies itself.** Its type, its as-of date and its
  portfolio are read from the text it prints on its own first page
  (`Statement of assets` / `As of <D Month YYYY>` /
  `Portfolio BBB-AAAAAAAA-NN, valued in …`), never from a filename, which
  a hand-placed file makes no promises about. Those anchors give the same
  answer as the listing label on every document that has both; the
  header's `As of` line is what the label states, not the `valued as of`
  note some year-end statements print a day or two earlier. A PDF whose
  body does not carry all three
  anchors is named in a warning and left out of `documents` entirely,
  rather than cataloged under no type where it would look ingested and
  never be parsed.
- **Its identity is its content.** `doc_token` is `supplied:<sha256>`,
  so re-running collides on the primary key and changes nothing.
- **It cannot double a document the archive already served.** The same
  bytes collide on `documents.content_sha256`, which is UNIQUE; the same
  statement re-rendered to different bytes still collapses on the
  historical tables' own key, which carries `(as_of_date, portfolio,
  account, ISIN)`.

The pass runs before the dump loop, so a `--force` rebuild picks the
supplied documents up with no special handling. The archive walk itself
runs inside the load of each new dump that has a `documents/`
directory. When no dump loaded in a run walked the archive, the loader
derives it once more against the newest dump that has one. It does so
for either of two reasons:

- the document parsers have changed since the rows were written;
- the run indexed a new supplied document.

Without that pass, a newly placed document would wait for the next dump
that carries an archive.

### 3.7b Portfolio securities transactions

Web-only, and a different surface from §3.6's splice. The cash
transaction list reaches the accounts the homepage files as cash
tiles; a managed portfolio's own movements — its securities trades,
and the corporate actions against its holdings — are published on a
separate list under the legacy `/assetview/` path the SPA hosts in
child frames.

**It is driven, not requested.** The surface answers an export from
the list the page is showing, so a request that reconstructs that
state — however faithfully, and the parameter blob its own frame is
addressed by was reconstructed exactly — is answered with the rendered
page instead of a file. Three things follow, and between them they are
the whole shape of the pass:

- **The window is set through the filter panel**, by filling its date
  fields and submitting. The fields carrying it
  (`dateFromIndex[0]` / `dateToIndex[0]`) exist only in the panel,
  which the SPA builds into a frame of its own and which is absent
  from the document the endpoint answers with; there is no request
  that carries them. The surface then keeps that period **per scope,
  server-side, across sessions**, which is why an export never has to
  restate it — and why a walk leaves the period it asked for behind
  for the next person to open that page.
- **The file is taken by clicking** the list's own CSV control.
- **The answer states its period** in a footer line, which the walk
  checks against what it asked for: a window that was not applied
  comes back as the list's default and would otherwise be stored as
  though it were the answer. A start date *later* than asked for is
  accepted — that is the archive's floor, and what it returns is
  real.

**Every portfolio is reached through the switcher in the SPA's
header**, which both lists them and moves between them
(`landmarks.PORTFOLIO_SWITCHER_BUTTON`). It has to be: the route
carries one `portfolioUid`. The homepage does not link every
portfolio, so the pass reaches them all through the switcher. Two
traps sit here.

The first is that the switcher is not the chooser the list renders
into its own HTML — that one is the custody-account filter *within* a
portfolio, and selecting a scope on it does not move the page. The
second is that re-navigating to the route after switching silently
undoes the switch, because the route still carries the one
`portfolioUid`; so the window is set on whatever list the page is
already showing rather than on a freshly-navigated one.

The switcher also lists the consolidated views beside the real
portfolios, and those answer for bookings a real portfolio already
gave. A portfolio already harvested is therefore not fetched twice,
keyed on what the export itself says it is for.

Silver keeps it in `portfolio_transactions` (migration 0012),
deliberately apart from `transactions`, because two things have to be
settled before one of these rows can be a ledger row and neither is
answerable from this feed:

- **Which account settled it.** The export names the custody account
  the securities moved in and the currency the cash moved in, but not
  the cash account that paid. A portfolio holds one cash account per
  currency, so portfolio + settlement currency determines it — via a
  roster this collector does not carry.
- **Whether another rail already has it.** From the day the sibling
  PSN feed's MT515 confirmations begin, the same trade arrives there
  too under an id this one cannot match.

Both are cross-source questions, so both belong to the adapter (§6),
and both are answered there — see the gold adapter's own
[§11](../../wealthdb/docs/adapters/ubs.md).

**Keying a row.** Every actual trade carries UBS's own `External
reference`; corporate actions and FX legs are published without one
and are keyed by a content hash instead. Only columns that state the
BOOKING may enter that hash. The valuation is not one of them: each
scope values the same booking in its own reporting currency, so the
value and the currency beside it differ between a portfolio's own
export and a consolidated view's. Hashing them would give one booking
two ids, which would defeat the dedupe below and let a trade reach
the ledger twice.

**The consolidated scopes.** UBS offers them in the same chooser as
the real portfolios, reporting their rows under a lettered id of their
own, so the same booking arrives twice. The loader keeps the copy that
names a numbered portfolio (`load.names_a_portfolio`), falling back to
the consolidated copy only when nothing else reported the booking.

**Two identifier spaces that look alike.** The export writes an
account as `<rel> <body>.<code>` and a portfolio as `<rel> <body>
<code>`, and the sibling feed keys them differently: an account's
middle group is zero-padded to ten digits, a portfolio's is not.
Padding the portfolio would give an id that joins to nothing
(`load.portfolio_id_canonical`).

**Units travel with the figures.** A quantity is counted in pieces
(`4'000 p`), a price is quoted per unit (`250.75 a`) or in percent
(`100%`), and the annotation is read and dropped. Without this a
trade would have no quantity. An FX leg states a PAIR in one
cell (`50'000 / -45'000.5`: bought the one, sold the other), and that
is not a figure: taking the first half would book one leg's amount
under the other leg's currency, so the pair reads as no value and both
numbers stay in the payload (`load.parse_grouped_decimal`).

### 3.8 Historical snapshots reconstructed from PDFs

The web silver also reconstructs **historical** position + cash
snapshots from the PDF document archive. Four dedicated tables (the
two document types that write `transactions` instead — the
Account-Statement movement ledger and the Credit/Debit Advices — are
in §3.6):

| Table | Source PDF type | Granularity |
| --- | --- | --- |
| `historical_position_snapshots` | "Statement of assets" PDFs (semi-annual, sometimes quarterly) | One row per `(as_of_date, portfolio, account, ISIN)`. Cash positions have `instrument_isin = NULL` and a populated `account_external_id` (IBAN); securities have `instrument_isin` set and `account_external_id = ''` (UBS does not surface the safekeeping account in the printed text in a form the parser can read). |
| `historical_cash_balances` | "Account Statement" PDFs (monthly) | One row per `(period_end, account_external_id)` with opening / closing balance + turnover totals. UBS only issues an Account Statement for a given month when the account had activity in that month, so coverage is uneven; year-end months tend to cover the full account inventory. |
| `historical_mortgages` | "Maturity notice" PDFs (one per fixed-rate / SARON interest-roll period, typically quarterly) | One row per `(as_of_date, account_external_id)` with the outstanding principal as printed (a positive amount; the gold adapter gives the liability its sign), the product line and the rate type the loader reads off it, and the collateral description (migrations 0005, 0018). |
| `statement_overview_totals` | "Statement of assets" PDFs: the relationship overview | One row per `(document, portfolio, asset class)`: a "Precious metals & commodities" total as printed, in the currency the copy is valued in (migration 0018). |

(The live-fetch side of mortgages is the `mortgages` table —
migration 0004 — fed by positions.csv's "Pro memoria - Mortgages"
rows, which reuse the IBAN column for the fixed-rate term and carry
the UBS-internal mortgage number as `account_external_id`. Gold
projects both tables through the same mortgage account/instrument
path: one `AccountChange{Kind: mortgage}` + a negative-value
position.)

**Position-row shapes the Statement-of-assets walker handles.**
The securities walker anchors on each `Valor … - ISIN …` line and
reads the headline row just above it. It looks no further back than
the previous holding's own `Valor` line, so a holding whose headline
does not match is left out rather than given its neighbor's. The
headline comes in three flavors:

1. **Listed securities** — the `cost-price / market-price /
   market-gain%` triple. A one-letter price qualifier UBS sometimes
   prints after the market price (e.g. a structured product's
   `120.00 B 20.00%`) is tolerated.
2. **Private-markets / SPV holdings** (UBS-sponsored Private Markets
   funds and SPV interests) — these print a single price, or the
   literal `n.a.`, where listed rows print the triple. The price is
   the NAV per unit (units × price = market value), stored as
   `market_price`. The funded "Outstanding Shares" row carries the
   NAV; the `n.a.` Net/Unfunded Commitment rows are 0-valued and
   skipped (the same fund's commitment ISINs would otherwise add
   value-less rows).
3. **Overview-only asset classes** — UBS issues no Detailed-positions
   page for some portfolio types (e.g. precious-metals custody), so
   such a holding has no per-instrument row anywhere in the PDF. Its
   asset-class total is read from the relationship overview into
   `statement_overview_totals`, one row per statement copy. The
   overview prints the figure once per portfolio-currency PDF, and
   every copy is kept. The gold adapter turns one copy into the
   portfolio's position
   ([ubs.md §9](../../wealthdb/docs/adapters/ubs.md#9-historical-pdf-reconstructed-data)).

**Headlines whose figures run together.** The listed and
private-markets patterns find where one figure ends by the decimal
point a price prints. Some headlines print none, or leave a column
blank, and their figures run together:

- an integer cost price, such as `1 200 1 150 -4.17%`;
- a blank market gain, printed when the price has not moved, as in
  `43.50 43.50 4 350`;
- an integer private-markets price, such as `1 1 000`.

A block neither pattern reads is read from its figures alone. They are
split every way the digit grouping allows, and a reading must agree
with itself:

- a printed market gain equals the market price over the cost price,
  less one;
- a blank market gain means the two prices are the same figure;
- a private-markets row prints one price and no gain.

The headline is read only when exactly one reading agrees. Otherwise
the holding is left out.

**The cost side of a holding.** A holding prints up to four lines,
and the column header names what each carries on its right-hand
side:

| Line | Right-hand columns | Silver column |
| --- | --- | --- |
| 1 | cost price, market price, market gain, market value, % NA | `cost_price`, `market_price`, `market_value` |
| 2 | average buy exchange rate, current exchange rate, exchange gain, accrued interest | `acquisition_fx_rate`, `current_fx_rate`, `accrued_interest` |
| 3 | cost value, market-price date, unrealized P/L (a percentage) | `cost_basis`; a private-markets holding's `nav_date` |
| 4 | last purchase date | `last_purchase_date` |

- Line 2 prints the two rates only when the holding's currency
  (`currency_iso`) differs from the portfolio's
  (`market_value_currency`). Both rates convert the first into the
  second. A cash line prints one rate, its current one, in the same
  `current_fx_rate` column.
- The accrued interest follows the exchange gain on line 2, where the
  holding accrues any. It is printed in the market-value column, so it
  is in `market_value_currency`. It is read only behind the two rates:
  on a holding in the portfolio's currency, nothing on line 2 tells a
  figure in that column from one that ends the wrapped description.
- `cost_basis` is the statement's "cost value": the units at their
  average cost, at the average buy rate, in `market_value_currency`.
  The cost price, by contrast, is in `currency_iso`.
- The left-hand side of lines 2 to 4 holds the wrapped description, the
  sector and the distribution notes, so each figure is read from the
  line's right end. A distribution amount can sit one space before
  the cost value and read as part of it. The printed unrealized P/L
  (market value over cost value, less one) decides which reading is
  the cost value; when none agrees, `cost_basis` stays NULL.
- A holding whose market gain is blank leaves the P/L blank too, and
  its line 3 ends in the cost value alone. With the price unchanged,
  that figure equals the market value, and a line is taken as line 3
  only when it does.
- A distribution's ex-date (`Distribution: <date>`) is never read as
  the last purchase date.
- A private-markets holding prints no cost value. Its line 3 carries
  the NAV date (`nav_date`, ISO `YYYY-MM-DD`), and its line 4 the last
  purchase date.

**Why separate from the live-fetch `positions` / `accounts`
tables.** Two reasons:

1. **Identity model differs.** The PDFs use UBS's `NN` portfolio
   numbering (`01`, `02`, …), which the loader expands to the
   16-char PSN-aligned form: the 4-digit branch, the 8-digit base and
   the 4-digit portfolio number, all zero-padded. It joins directly
   against PSN's `PrtflId`. The live-fetch `portfolios` table uses
   4-char UBS-internal codes (e.g. `RNNN`, `NNNN`) which are a different
   surface. Putting them in one table would require either a
   mapping that does not exist in either source, or a `source`
   column that gold would still have to filter on every query.
2. **Cadence + authority differ.** PDFs are bank-of-record end-
   of-period snapshots, semi-annual at best for positions. Live
   fetches are intra-day customer-side snapshots. Keeping them in
   separate tables lets a consumer pick per use case (PDF snapshots
   for historical attribution; live fetch for "what does the
   customer see right now").

**Cross-feed join keys.** `historical_position_snapshots` carries
the portfolio identifier in PSN's `PrtflId`-aligned form (the
expansion above), so it joins PSN's `portfolios` directly, and PSN's
`holdings` through `safekeeping_accounts`. `historical_cash_balances`
carries `account_external_id` as the IBAN — the same canonical form PSN
uses. How gold splices the historical and PSN snapshots (which feed
wins per date) is owned by the wealthdb UBS adapter — see
[the adapter doc](../../wealthdb/docs/adapters/ubs.md).

**A cash row collapses on re-derivation.** The table's key ends in
the ISIN, and a cash line has none. SQLite treats NULLs in a key as
distinct, so the upsert never fires on a cash row. The historical pass
re-lists the whole archive on every dump, so the loader deletes the row
a cash line is about to replace, as the key would if NULLs compared
equal. Migration 0011 collapses byte-identical copies already stored.
The cash rows stay even though the gold adapter reads cash from
`historical_cash_balances`: a statement of assets can carry a
quarter-end date that series has no row for, and such an observation
exists nowhere else.

**Known parser limitations.** The document readers
([pdf_parsers.py](pdf_parsers.py) names them) are best-effort:

- The "sector" field on securities sometimes captures the
  preceding `Distribution:` line instead of the actual sector
  label. Treat `sector` as informational, not authoritative.
- The cash-position "description" sometimes pulls in adjacent
  numeric noise (e.g. a balance-date that flowed into the
  description column on the printed page). The IBAN, currency,
  and market value are reliable.
- UBS only issues Account Statements for months with activity,
  so missing months do not imply missing balances — the closing
  balance from the most recent prior month is still valid until
  the next statement.
- Within a row, individual numeric columns may be NULL even when
  the row is present. The four columns come from two different
  PDF sections: opening / closing balance live on the in-table
  header / footer rows (present in essentially every statement),
  while `total_credits` / `total_debits` come from the "Your
  account at a glance" summary block (only emitted for statements
  with non-trivial activity, so it is present on only a subset of
  statements).
  Treat NULL as "the source PDF did not print that line" rather
  than as 0.0.

### 3.9 Securities advices: capital calls and contract notes

Two document kinds state what a holding was bought for where neither
the statement of assets nor the PSN MT535 feed does. The `advices`
table (migration 0013) holds one row per document, every figure as
printed.

| `kind` | Archive `doc_type` | What it states |
| --- | --- | --- |
| `capital_call` | `Private Market Letter` whose cover page is titled "Capital Call" | the called amount, the cash the call takes, the value date, the fund's ISIN |
| `contract_note` | `Contract note` | a purchase outside the exchange: units, price, market value, placement fee, stamp duty, the debit, any prepayment it settles against, the conversion rate |

- **A capital call states no units and no price.** The fund issues
  the units later, at a NAV the statement of assets reports. MT535
  carries no book cost for such units, so the calls are the record of
  what was paid in. `amount` is the called amount. `settlement_amount`
  is the breakdown's investor total: the called amount plus anything
  charged on top of it, such as equalization interest on a late
  closing.
- **The notice is the fund administrator's prose.** It has no fixed
  layout, so each figure is read from the sentence that states it
  rather than from a fixed position.
- **Other Private Market Letters are not calls.** Quarterly reports and
  other letters share the label. The cover title selects the calls,
  and it is read from the first page alone, so a long report is not
  read in full. A quarterly report is read apart (§3.12).
- **A prepayment is a contract note of its own.** It states the
  amount and the conversion rate but no units. The subscription that
  settles against it prints "Minus your prepayment" (`prepayment`)
  and debits only the difference.
- **Charges are separate from the amount.** `placement_fee` and
  `stamp_duty` are as printed, beside the market value, never folded
  into it.

### 3.10 The transaction list a Statement of assets prints

A Statement of assets may close with a "Transaction list": every
securities booking in the statement's period. The `statement_trades`
table (migration 0014) holds one row per booking per statement, as
printed. For each booking the list states:

- the trade date and time, the value date and the booking text
  ('Purchase Spot', 'Sale Spot', 'Incoming from spin-off');
- the quantity, the security (name, valor, ISIN) and its currency;
- a purchase's price and purchase rate, or a sale's average cost, its
  average buy rate, its price and its transaction rate;
- the cost value, the transaction value and, for a sale, the realized
  P/L as a percentage of the cost value;
- the charges, one column per label: tax (`taxes`), "Various" (`fees`),
  brokerage (`commission`), stock exchange, third-party executions,
  and a foreign financial transaction tax;
- the settlement amount, the place of execution, the settlement and
  order numbers, the custody account and the cash account.

How it is read:

- **By word position.** The header stacks up to seven labels per
  column, one per printed row of a booking. A figure means what the
  label in its column and its row says, and the plain text cannot tell
  an empty cell from a missing one. So the parser places each word by
  its x-position against the header's column edges, and each row by its
  distance from the booking's first row in units of the header's row
  pitch.
- **A long booking text moves the rows below it.** When the booking
  text wraps past two rows, every cell below the first row prints that
  many rows lower. The trade time is the exception: it stays under the
  trade date. The parser reads each cell at its header row plus that
  shift. `payload` keeps every cell at the row it prints on.
- **A booking starts at a row with a date in the first column and a
  booking text.** The list's closing totals and the page footer end it.
  The rows of the description column vary with the description's length,
  so the settlement number, the Valor/ISIN line and the two accounts are
  told apart by their shape.
- **Currencies, as printed.** Prices and charges are in the trade's
  currency (`currency_iso`, `charges_currency_iso`). The cost value and
  the transaction value are in the statement's reporting currency. The
  settlement amount carries its own.
- **Signs, as printed.** A sale's quantity and transaction value are
  negative; so are a purchase's settlement amount and every charge.

**What it is for.** The list is the record of a portfolio's trades that
states quantities and costs for the years before the portfolio export
(§3.7b) reaches back. It is a reading of trades, not a rail of its own.
The same trade is also on the Account Statement's movement ledger, on
the export where that reaches, and on the PSN feed's MT515
confirmations. A booking also recurs in every statement whose period
covers it, so a month-end statement and the quarter-end one around it
both list it. `settlement_no` names it across statements.

### 3.11 Interest conditions

Two surfaces state a cash account's credit and debit interest. The
`rates` pass ([rates.py](rates.py)) reads both, and the statements and
advices print neither. It reads them from what the browser renders and
requests nothing itself. A request of its own fails on both: the
account API answers only the SPA's own calls, and the legacy app binds
its list tokens to the render the browser holds.

**The account API.**
`GET /api/v3/cash-accounts/<accountId>?include=INTEREST_RATES` returns
one account as JSON. `<accountId>` is the opaque token the homepage
anchors carry, the one `enumerate_accounts` extracts. The SPA makes the
call on the account's "Account information" route, which the homepage's
account menu links as
`#/accounts?target=cash-account-information&navitemid=AccountsAndCardsAccountInformation&accountId=<accountId>`.
The `include` query opts the conditions in. Beside the balance, currency, product
and IBAN, the response holds the conditions:

```
interestItems: [
  { "conditionType": "CREDIT" | "DEBIT",
    "interestRate": "<percent as text>",
    "upperLimit":   "<amount as text, or empty>",
    "validFrom":    "YYYY-MM-DD" }, ...
]
```

A tiered rate is several items of one type, each with an
`upperLimit`; the last has none. An account with no conditions returns
an empty list. A response without `interestItems` states nothing about
the account's conditions. The list endpoint `/api/v3/cash-accounts`
lists only the retail accounts, so it is not requested.

**The legacy asset view.** The SPA reaches it from the portfolio
overview (`#/assets/asset-view?goto=portfolio-overview&...`). Its
"Structure" menu opens "Account balances", which frames the entry
`ebidispatcher.do?navitemid=AssetsPg&goToScreen=AO_Objects&tabControl=account_balance&assetId=<token>`.
The SPA builds that `src` from the portfolio it resolved. Each hop
after it is a link a page or a redirect gives, never a built one:

1. The entry is a dispatcher page. Its `gj9MainFrame` frames the
   contract list, `getvaluatedcontractlist.do?parameters=<token>`.
2. The contract list has one row per cash account, mandate accounts
   included. Each row prints the IBAN, and its action button sets the
   row's menu ids: `setLinkId({KONTODETAILS:'AV<n>', ...})`. The
   page's one menu script opens the "Account details" item as
   `"/assetview/link.do?link=" + getLinkId().KONTODETAILS + "&"`. The
   ids hold for the render that printed them. The same map names the
   row's payment and transfer items, which are never read.
3. `link.do` answers with a redirect to
   `ebidispatcher.do?uri=getpositiondetail.do&parameters=<token>`. The
   list holds no account page's token: only this redirect names it.
4. That dispatcher page frames the "Account information" page,
   `getpositiondetail.do?parameters=<token>`. The token names the
   position and the client.

The account page holds two tables, "Credit interest" and "Debit
interest". Each puts its caption in a table of its own in its first
row, then a header row `Valid from | Interest rate | Limit`. The rows
read `dd.mm.yyyy`, a percent and an amount; a single tier may print
a limit of `0.00`. Of repeated tables, the first per side is read. The
"Account selection" chooser lists every account the client holds and
marks the page's own row as `bzeSelectDialogRow selected`. The page
prints no other IBAN line, so the account is read off that row.

**The capture.** It runs under a route guard on the page, removed
when the pass ends. The guard aborts every request under `/assetview/`
or `/api/v3/cash-accounts` that is not a GET. It also aborts every GET
to a legacy `.do` page or an account that is not one of the routes
above with its query. The SPA's own searches, telemetry and assets
elsewhere pass, as on every other pass. Each abort is an error entry.
A route handler sees only a redirect's first URL, so the page a
redirect lands on is checked against the same allow-list once it has
loaded.

1. The API pass runs first. For every homepage account it opens the
   "Account information" route and keeps the SPA's response to exactly
   that account's call. An answer covers its account only when it
   holds `interestItems`.
2. The legacy pass opens "Account balances" as the menu does and reads
   the contract list from the frame the entry renders. A row whose
   IBAN the API covered is skipped. A row that prints no IBAN is an
   error entry, since it cannot be found again.
3. For each other account, the entry's frame is navigated to the row's
   "Account details" link, with the list as its referer, as the menu
   item opens it in the list's parent frame. The browser follows the
   redirect. The account page is read from the frame the dispatcher
   renders.
4. Each account is read from a fresh render: before every account after
   the first, "Account balances" is opened again as the menu opens it,
   and the row is found again by its IBAN. A page is kept only when its
   own IBAN is its row's. A fresh render that fails is an error entry,
   and the pass ends there.

Files land under `rates/`: `<accountId>.json` and
`legacy-<sha256 of the IBAN>.html`. `run.json` records, per surface,
the accounts attempted and answered, whether each API answer stated
conditions, and the legacy rows skipped as covered. A missed entry, a
failed account, a failed list and a guard abort are error entries, and
the files already written stay. An error names an account or a link
by its short token only. A failed page or call adds its HTTP status
and the start of its body with every token-shaped string left out.
With `--screenshot-dir`, a failure also takes a screenshot of the page.

**What silver keeps.** `account_rates`
([migrations/0016_account_rates.sql](migrations/0016_account_rates.sql)):
one row per snapshot, account, side and tier, with the rate in percent,
the tier's upper limit (NULL for none), the day it holds from and the
surface it was read from. Tiers count from 1 per side, in source order.
The account is the IBAN the response or the page states. An account the
API stated conditions for keeps the API's. An account that states no
condition has no row, which reads as no rate, not as 0%. A limit is
kept as printed: a single tier that prints `0.00` keeps 0, and gold
reads a one-row schedule as a flat rate.

**What gold reads.** The adapter puts the credit side on the account's
cash balances; [the adapter doc](../../wealthdb/docs/adapters/ubs.md)
has the keys.

### 3.12 Private-markets quarterly reports

A `Private Market Letter` whose cover page is titled "Quarterly Report"
is the fund administrator's report on a feeder fund. Migration 0017
holds two tables:

- `private_market_reports`: one row per report. It names the feeder
  fund by the ISIN and the name its capital account prints. It holds
  the capital account's date (`as_of`) and the investor's column of the
  account: the commitment, the capital called, the cumulative expenses,
  the valuation, the shares in issue and the NAV per share.
- `private_market_report_lines`: one row per line of the report's
  per-investment table. Each line holds its name, its region, its
  sector or its strategy, as printed, and its cost and its residual
  value.

How it is read:

- **The cover title decides.** A letter titled "Capital Call" goes to
  `advices` (§3.9). One titled "Quarterly Report" goes here. Any other
  letter is declined.
- **Three table layouts.** The table's header says which one a report
  prints. One has a sector column and a residual value column. One has
  a strategy column and a current NAV, which is the residual value. One
  has a stage column, and its residual value is the total value less
  the realized value.
- **A line is a name, labels and figures.** The figures stand at the
  line's end. The last geography on the line is its region, since a
  fund's own name may hold a region word too. A name that wraps onto
  the lines around it is joined.
- **Only whole tables count.** The lines' residual values must sum to
  the table's closing total, within its rounding. `lines_reconciled`
  says whether they do. A report with no table, or one whose layout the
  reader does not know, has a row and no lines.
- **The pie charts are never read.** One family prints them as a share
  of NAV, another as a share of invested capital, and their labels
  scramble in the text layer. Every split gold computes comes from the
  lines at residual value.
- **The table's date.** The table may state an older date than the
  capital account ("last reported"). `lines_as_of` keeps it.

**What it is for.** The adapter turns each reconciled report into an
exposure record and a composition for the fund
([§13](../../wealthdb/docs/adapters/ubs.md) of the adapter doc).

## 4. Web loader implementation notes

- **Migration runner.** `collectorkit.silver.apply_migrations`
  applies pending migrations in numeric order and records each
  version in `schema_meta`. A silver at a version above the last
  migration stops the load before anything is written
  (`rebuild.migration_path_stop`).
- **Bronze scan.** Walk `<bronze-root>` for subdirectories
  matching `YYYYMMDDTHHMMSSZ` and skip those already in
  `dump_runs`. A name that is no real instant is skipped with a
  warning.
- **Per dump** (the module that runs each step is named in
  brackets; the row rules the steps share are in `load_rows.py`):
  1. [`load.py`] Parse `run.json` to get the window bounds. The
     `dump_runs` row is written after the last step, and only when
     every export file was read.
  2. [`export_load.py`] Parse `positions/*.csv` (per-portfolio CSVs first, then the
     consolidated default-view CSV) → upsert
     `banking_relationships`, `portfolios`, `accounts`,
     `positions`. Per-portfolio first means real portfolio
     assignments win and only truly-unassigned accounts land
     under the synthetic catch-all portfolio.
  3. [`export_load.py`, the ids in `txn_ids.py`] Parse
     `transactions/cash_*.csv` (per-account, per-window) → upsert
     `transactions` keyed by `(transaction_external_id,
     account_external_id)`. The `.mt940` files stay in bronze; no
     loader reads them.
  4. [`export_load.py`] Parse `portfolio_transactions/*.csv` → `portfolio_transactions`
     (§3.7b).
  5. [`documents_load.py`] Catalog `documents/*.pdf` files referenced in `run.json` →
     upsert `documents`, computing `content_sha256` per file.
  6. [`documents_load.py`, the statement and advice movements in
     `statement_ledger.py`] Walk the `documents` table, route every PDF whose label or
     `doc_type` names a type the parsers read to that type's reader
     (`pdf_parsers.py`), and upsert the parsed positions / cash
     balances into the `historical_*` tables and the overview totals
     into `statement_overview_totals`. The Account-Statement movement walker
     and the Credit/Debit Advice parser write `transactions` from
     the same walk (§3.6), and the capital-call and contract-note
     parsers write `advices` (§3.9). A Statement of assets also
     writes its transaction list to `statement_trades` (§3.10), and a
     quarterly report writes `private_market_reports` (§3.12).
  7. [`cards_load.py`] Parse `cards/` → the `card_*` tables (§5.9).
  8. [`rates_load.py`] Parse `rates/` → `account_rates` (§3.11).

- **PDF parsing isolation.** `pdfplumber` is bundled in the
  Docker image (`requirements.txt`). Each document kind has a
  reader module of its own, which reads the extracted document
  (`collectorkit.words`) and has no DB-side or extraction
  dependencies, so it can be unit-tested against synthetic pages
  without spinning up silver. `pdf_parsers.py` holds the one
  extraction they read, cached by content under the collector's
  cache root.
- **Idempotency.** Re-running the loader on the same bronze dir
  is a no-op (PK collisions caught + content-dedup).
- **Atomicity.** One transaction per dump. A dump that fails is
  rolled back and logged. The later dumps still load, and the load
  exits non-zero. The next load runs the failed dump again: it adds
  the rows silver lacks and leaves every row a newer dump wrote as it
  is. An export whose head is not the one its reader knows is left
  unread and named at error level (`export_load.LayoutChanged`): read
  by position, a new column would shift every value. The rest of the
  dump loads, the load exits non-zero, and the dump gets no
  `dump_runs` row, so the next load reads it again. A known head with
  no rows is an empty export, not a changed one. A document that fails to parse is logged and left out of that
  walk. It is not cached, so the next walk parses it again.
- **Run status + pruning.** The `run.json` status lifecycle and the
  `prune` safety envelope are fleet-wide
  ([collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze)).
  What is specific to ubs-web:
  - `--dry-run` writes nothing to bronze, not even a `run.json`.
  - `--only PASS` finalizes its dump as `"status": "partial"` with a
    `partial_pass` key. A `partial` dump is a load input, so `load`
    reads it and `prune` keeps it.
  - `load` reads `complete`, `partial` and statusless (legacy) dumps.
    It skips a dir with no `run.json`, an `in-progress` or `dry-run`
    status, and any status it does not know (`skip_reason`). `prune`
    keeps exactly the dumps `load` reads.
  - `debug_subdirs` names `screenshots/`, the landmark captures
    `download --debug` writes. The other diagnostics go to the
    `/debug` mount, outside bronze.
  - A statusless (legacy) manifest is complete only when it is
    present **and** does not carry `dry_run: true`. A legacy
    `--dry-run` shell carries a full-looking manifest, so the bare
    manifest-presence test fidelity-web uses would keep it forever.

## 5. Cards

The card surface is a **REST API the SPA reads**, not a page to scrape:
every figure below comes from JSON the netbanking front end fetches for
itself, and the toolbar's CSV/PDF exports are a lossy rendering of it.

### 5.1 The endpoints

| Endpoint | Returns |
| --- | --- |
| `GET /api/v2/credit-card-accounts?valuationCurrency=<CCY>[&limitedData=true]` | the roster: every card account, the cards under each, balances, limits, and the link relations below |
| `GET /api/v1/credit-card-transactions?creditCardAccountIds=<id>[&creditCardIds=<id>][&timePeriodFrom=<date>&timePeriodTo=<date>]&transactionDateType=BOOKING\|PURCHASE[&transactionStatus=BOOKED]` | the ledger |
| `GET /api/v1/credit-card-transactions/extract?<same params>` | the toolbar's CSV / PDF export of that ledger |
| `GET /api/v1/credit-card-invoices?creditCardAccountIds=<id>[&latestInvoice=true]` | the billing periods |
| `GET /api/v1/credit-card-invoices/<id>` | one period's totals |
| `GET /api/v1/credit-card-invoices/<id>/extract` | that period's statement PDF / CSV |

The roster advertises the rest as HATEOAS links (`transactions`,
`invoices`, `invoiceConfiguration`, `interestStatements`,
`paymentToCard`, `self`), so a walk starts at the roster and follows
links rather than composing URLs.

**`transactionDateType` is a required choice, not a default.** The
window filters on either the purchase date or the booking date. The two
disagree for any row transacted near a period boundary, so the value a
fetch uses is part of what its window means.

### 5.2 The roster is the only authoritative enumeration

The homepage tiles an anchor per card account under
`#/cards?target=card-account-transactions&accountId=<token>`, the same
shape the cash anchors use. **It is not a complete enumeration** — the
tiled set need not match what the roster returns, and a collector keyed
on those anchors can under-collect with no error to show for it. Enumerate
from `/api/v2/credit-card-accounts`.

A card *account* (`accountType=CREDIT_CARD_ACCOUNT`) holds one or more
*cards* (`cardNumber`, `productName`, `cardType`, `cardStatus`), and the
accounts nest (`structureType=COMPLEX_TLA`, with `topLevelAccount` /
`relatedCardAccounts` links). The ledger is addressed per account, and
optionally narrowed to one card with `creditCardIds`.

### 5.3 The ledger row

| Field | What it is |
| --- | --- |
| `_id` | **a per-session handle, not a key.** An opaque ~65-char token, re-minted at every login, so two dumps share no id. Within a single session it is stable and distinguishes rows, which is all the paging needs; the silver row key is minted from row content instead (`card_parsers.py`) |
| `transactionNr` | **not an id** — a one- to three-digit sequence number that repeats heavily across rows. It reads as a position within a statement, not a key. Keying on it would collapse many rows onto each number |
| `transactionDate` / `valueDate` | purchase timestamp / booking date |
| `postingAmount` / `originalAmount` | `{amount, currency}` each — equal on a domestic row, different on a foreign-currency one |
| `details` | **the merchant descriptor** — the terminal string, the input a merchant signature is built from |
| `merchantName` | **the merchant CATEGORY in words**, an MCC description (`Grocery stores`, `Parking & Garages`) — *not* a merchant name |
| `merchantGroupCode` | a coarser UBS grouping, many MCC descriptions to one code, with a catch-all bucket |
| `cardNr` | which card under the account booked the row |
| `bookedAccountId` | **the CARD, not the account**, on any account holding more than one. See below |
| `transactionStatus` | `BOOKED` or `RESERVED` |
| `settledInInvoice` | whether the row has been billed |
| `exchangeRate`, `effectiveExchangeRate`, `exchangeRateDate`, `markup` | present only on a row converted from another currency |
| `parentTransactionNr` / `parentTransactionDate` / `parentTransactionDescription` | present on a reversal, naming the row it reverses |

**`bookedAccountId` names a card, not an account.** Every other card
table is keyed by the account id the roster enumerates, so a row stored
under this field verbatim joins to nothing — no account, no invoice, and
outside gold's spending scope, which selects from the accounts table. The
roster states the relation itself: each card node carries
`liableAccountId`, and the loader resolves through that map before
storing. On a single-card account the two ids coincide, which is why the
defect is invisible until an account holds a second card.

**`invoiceStatus` is an envelope**, `{"statusCode": …}`, not a string —
one of several single-valued fields UBS wraps. Bound straight into a TEXT
column it raises and takes the whole dump's load down with it.

**A `RESERVED` row is not yet a transaction.** The ledger returns
pending authorizations beside booked ones, and they carry none of
`_id`, `transactionNr`, `valueDate`, `postingAmount` or
`settledInInvoice` — nothing that could key them, and nothing that
would let a re-fetch recognize the same authorization twice. They are
unposted activity that changes shape when it posts, so they belong in a
balance rather than in a ledger, which is the same place the chase
adapter puts a card's pending charges.

**The naming is a trap worth restating:** `merchantName` is the
category and `details` is the merchant. Reading them the other way round
would key every signature on a category and hand gold an MCC where it
expects a payee. The CSV export spells the same two columns `Sector`
and `Booking text`.

The CSV export is CP1252, not UTF-8, and carries no row id.

### 5.4 Invoices are the statement channel, and they reconcile in JSON

`credit-card-invoices` returns one row per billing period with
`periodFrom` / `periodTo`, `invoicingDate`, **`debitingDate`** (when the
cash account is debited for the bill), `dueOn`, `dueAmount`,
`minimalDueAmount`, `paymentMethod` (`LSV` — Swiss direct debit — or
`SWI`), `statementType` (`INVOICE` for a closed period, `STATEMENT` for
the open one, which has no `debitingDate` yet), and `_links` to the
period's `pdf`, `csv` and `transactions`.

The per-invoice detail adds the reconciliation identity: **`balanceForward`**
(the period's opening balance), `totalDebit`, `totalCredit`,
`transactionSubtotal`, `transactionCount`, and a
`transactionsPerCardSummary` breaking the period down per card.

This is the chase `statement_balances` shape delivered as structured
data. Chase needed a statement-PDF parser gated on a
`beginning + Σ == ending` reconciliation; here the same figures are
fields, so the gate can be arithmetic on JSON rather than a parse.

### 5.5 There is no deeper channel — no statement backfill

Both the ledger and the invoice archive reach back **about 24 months**,
matching the transactions UI's own "current month and last 24 months"
cap. They are the same window, not two eras.

The eDocuments archive is **not** a third channel: its categories are
account reporting, letters, mortgages, payment services, securities,
statements of assets and stock-exchange documents — **no card
category**, and no card statement type.

So the chase precedent does not transfer. There is no export seam and
no era below it, and **no statement-backfill phase** for cards: what the
API serves is the whole of what the source offers. Invoices still earn
their place in silver — as balance anchors and for `debitingDate` — but
never as a way to reach further back.

### 5.6 What the bill has to pair with

The settlement appears on the card's own ledger under the booking texts
`DIRECT DEBIT` (the `LSV` rail) and `TRANSFER FROM ACCOUNT`, and
`debitingDate` on the invoice is the day the cash account is debited.
Those two are what gold's internal-transfer matcher has to pair.

**A card's native currency need not be that of the account that settles
it.** The matcher's amount pass partitions candidates by native currency
and cannot pair across two, which is a property of that pass rather than
a setting. Its reference pass does cross the partition, but only on a
number one source stamped on both legs — and the card ledger mints its
own ids, so the invoice and the cash account's debit share none. Where a
card is billed in one currency and settled from an account in another,
both legs therefore stay unpaired however well the projection works, and
the built-in card-payment rule keeps placing `card_spend` over a card
that *is* collected. The matcher alone cannot pair that case. How gold
books cards is in the adapter doc's
[§10](../../wealthdb/docs/adapters/ubs.md).

### 5.7 The per-transaction detail view

A ledger row's title is an accordion
(`span[role="button"][aria-expanded]` inside
`div[data-name="transaction-title"]`), so the detail expands in place
rather than opening a page. The card surface carries no
"order origination" field.

That field belongs to the **cash** ledger, where a debit-card
point-of-sale payment is what has an origination to state. The cash
API (`/api/v1/cash-transactions`) carries
`bankTransactionCode.proprietary.dealType` plus per-row links
`description` and `pdfExportTrxDetail`, and a running balance the CSV
and MT940 exports do not expose. Enriching the cash ledger from it is
adjacent to the card work rather than part of it, and is not in scope
here.

### 5.8 What the card UI looks like

**Nothing in the collector reads any of this** — the card surface is
fetched from the API (§5.1), and no card selector is pinned in
[landmarks.py](landmarks.py) because no code has needed one. It is
recorded so that a later diagnosis of drift, or a need the API cannot
serve, starts from a written record rather than from another live
session.

- transactions toolbar: `button[data-testid="download-csv-button"]`,
  `button[data-testid="download-pdf-button"]` (cards render **both**;
  the `data-name` the cash surface is keyed on is not the one to use
  here), and comboboxes labeled `Filter by period`, `Filter by
  amount`, `Filter by category`, `Filter by transaction status`.
- ledger rows: `article[data-name="panel-reserved"]` and the sibling
  `div[data-name="splitter-reserved"]` / `splitter-booked` /
  `splitter-settled` section markers; within a row,
  `[data-name="transaction-title"]`, `transaction-subtitle` (the MCC
  description), `transaction-badge`, `transaction-balance`.
- the card page renders **no** `[data-name="number-of-trx"]` counter —
  the cash surface's readiness signal does not exist here.
- the invoice archive: nav item `data-name="AccountsAndCardsCreditCardInvoices"`.

### 5.9 What silver keeps

Three tables plus a document index, added by
[migrations/0007_cards.sql](migrations/0007_cards.sql), kept apart from
the cash tables for the reason §3.8 gives for the historical ones — the
identity model differs. A cash account is keyed by IBAN and carries the
columns that join it to PSN; a card account is keyed by its account
number and has no PSN twin at all.

| Table | Grain | Carries |
| --- | --- | --- |
| `card_accounts` | (snapshot, account) | balance, available, limit, and the magnitude of unposted activity |
| `card_transactions` | one booked row | both dates, both amounts, the merchant and the MCC description |
| `card_invoices` | (account, period end) | opening balance, turnover, the settlement date, and whether the figures reconcile |
| `card_statements` | one PDF | the statement, indexed against its period |

The decisions of record:

- **The key is a content id, like chase's.** Not `transactionNr` (§5.3),
  and not the API's `_id` either: that is re-minted at every login, so
  as a key it would add a second copy of the ledger at each download
  rather than UPSERT it (migration 0008). The key is `card:` plus a hash
  of the row's own facts — card, transaction and value dates, both
  amounts and currencies — with an occurrence index, so two identical
  purchases on one day stay two spends.
- **`RESERVED` rows are counted, not stored and not summed.** They carry
  nothing that could key them, so the ledger keeps only what has posted.
  Their magnitude comes from the roster — each card's
  `balanceIncludingReserved` less its `balance`, in the card's own
  currency — because a reserved row's only figure is the *merchant's*
  currency, and summing those mixes units. The count is currency-free
  and does come from the ledger.
- **An account's roster balance already includes its reserved spend.**
  It equals the sum of its cards' `balanceIncludingReserved`, not of
  their `balance`, so `reserved_amount` records a part of the balance
  and must never be added to it.
- **The reconciliation gate is arithmetic, not a parse.** Each period's
  `balance_forward + total_debit + total_credit` is checked against
  `due_amount` and the outcome stored per period. A period that fails is
  kept and marked rather than dropped: it is still the only evidence
  that period exists, and a consumer needing an anchor can ask for the
  ones that add up.
- **A partial run never zeroes what it did not cover.** Every write is
  an UPSERT keyed on an id the source owns; nothing is deleted and no
  window is cleared. `transactions_covered` is the one derived column,
  and it is recomputed across the whole table on every load rather than
  accumulated — coverage grows as more ledger lands, so a kept answer
  goes stale in the direction of claiming more than is there. A period
  counts as covered only when the account's loaded ledger reaches past
  *both* of its edges.
- **No free text is inside a card row's identity.** The id hashes the
  card, the transaction and value dates, and the amounts and currencies
  — never the merchant, which UBS re-labels between fetches. Combined
  with the upsert-only rule above, text in the key would mint a second
  id at a re-label, and nothing would remove the first, so one purchase
  would stand in the ledger twice (migration 0010). The key
  therefore collides where two same-day, same-amount purchases differ
  only by merchant, and the occurrence index separates them — sorted on
  the facts outside the key so the assignment does not follow the order
  the API happened to page them in. Do not resolve that collision by
  putting text back.

## 6. Feed-coverage gaps the adapter must reckon with

These are source-specific limits of what the silvers carry. How the
wealthdb UBS adapter resolves them is owned by
[the adapter doc](../../wealthdb/docs/adapters/ubs.md); they are
listed here because they are properties of the feeds, not of gold.

- **Multi-relationship sweep.** The web SPA only exposes the
  currently-selected relationship, so a session captures exactly
  one: covering a second one takes a relationship switch and
  another run.
- **Cost basis comes in two shapes.** The web statement of assets
  carries a per-unit `cost_price` in the instrument currency, the
  holding's cost value in the portfolio currency (`cost_basis`) and,
  for a foreign-currency holding, the average buy FX rate (§3.8).
  PSN's MT535 carries the holding's total book cost (`:19A::BOOK//`).
  Its `:70C::SUBB//` narrative adds the average unit cost (`AVER`), the
  holding cost (`AHOD`) and, for a foreign-currency holding, the
  average acquisition FX rate (`AEXR`). A holding can come without a
  book cost; its narrative then has no `AVER` either. For a
  private-markets holding the paid-in amounts are in `advices` (§3.9).
- **FX coverage differs sharply.** PSN carries a broad FX rate
  table; web carries only the CHF/* pairs in the `positions.csv`
  footer.
- **Documents are not indexed by instrument.** `documents` is indexed
  by type + date only. Capital calls and contract notes are
  parsed into `advices` (§3.9), which carry the ISIN. Trade
  confirmations and corporate-action notices also name ISINs in the
  PDF body, but no parser reads them.
- **A managed portfolio's trades arrive on three rails, none of
  which covers the whole timeline.** The Account Statement PDF
  reprints a year's movements, but is published annually — so it
  says nothing about the current year until the following January.
  The PSN MT515 confirmations start wherever that feed was first
  ingested and cover nothing before it. Between the two sits the
  `portfolio_transactions` export (§3.7b), the only rail that can be
  asked for a past window at all — though not an unbounded one: its
  archive begins at the surface's own floor, so the deep history
  stays the statements'. Below that
  floor the Statement of assets' transaction list (§3.10) states each
  trade's quantity and cost; it restates trades the other rails carry,
  so it is a source to match against, never one to add. Both
  consequences for the adapter are settled there rather than here: a
  row from the export is matched against what the other rails already
  settled on that cash account and day before it enters the ledger, or
  the trade is counted twice; and its account is resolved from
  (portfolio, settlement currency) to the cash account that paid,
  which is a pairing only gold holds.

## Tools

| Script | Purpose |
| --- | --- |
| [`login.py`](login.py) | Drive headless Chromium through the UBS Nevis login dialog and the Access App QR challenge. It fills the contract number and renders the QR to the terminal (Unicode half-blocks the Access App scans directly). `--qr-png` also writes an upscaled PNG for a host with no usable terminal. It follows QR rotations, waits for the post-auth SPA URL, then saves the Playwright storage state at `--state-path` (default `/secrets/ubs-web-state.json`, chmod 0600). `--check` probes the stored session without a new QR challenge. |
| [`download.py`](download.py) | Reuse the persisted session and run six passes. **positions**: one `positions.csv` for the consolidated default view, plus one per `portfolioUid` found on the homepage. **transactions**: for each **cash** account on the homepage, the transaction list as CSV and as enriched SWIFT MT940, both bisected on the 1000-transaction export cap. **rates**: each cash account's interest conditions via [`rates.py`](rates.py) (see [Interest rates](#interest-rates)). **portfolio-transactions**: each managed portfolio's securities-transaction CSV, reached through the portfolio switcher ([DESIGN.md](DESIGN.md) §3.7b). **documents**: the eDocuments archive in adaptive windows (bisected on the 999-row display cap), each PDF fetched from `/api/v1/digital-banking/files/`. **cards**: the card surface via [`cards.py`](cards.py). `--only PASS` runs one pass and marks the dump `partial`. Writes a `run.json` manifest. Read-only — see [AGENTS.md](AGENTS.md) §1. |
| [`explore.py`](explore.py) | Discovery harness. Launches headed Chromium on the container's Xvfb display and serves it over VNC, so a session can be driven by hand while everything it produces is recorded: the network (requests, responses and bodies, line-flushed so a crash keeps the log), the clicks, one DOM snapshot plus screenshot per structurally distinct screen, and every file downloaded. Artifacts land under `--debug-dir`, never bronze. The harness itself never navigates and never clicks — it opens the login page and records from there, so the read-only surface in [AGENTS.md](AGENTS.md) §1 binds whoever drives. An existing session is reused and saved back on exit, so a sign-in here is not paid for twice. |
| [`cards.py`](cards.py) | The credit-card surface, read from the SPA's own REST API rather than scraped (see [DESIGN.md §5](DESIGN.md)): the roster, each card account's paged ledger, its billing periods with their reconciling totals, and each period's statement PDF. Read-only and enforced — an allow-list of read endpoints gates every request, including the paging cursor the ledger hands back, so a link the API advertises is never followed for being advertised. Driven by `download.py`; not a verb of its own. |
| [`rates.py`](rates.py) | The cash accounts' interest conditions, read from what the browser renders: the SPA's own account API response for each homepage account, and the legacy account page for each other account the legacy contract list links. Read-only and enforced — while it runs, a route guard aborts any write to the legacy app or the account API, and any read of them outside an allow-list of routes. Driven by `download.py`; not a verb of its own. |
| [`rate_parsers.py`](rate_parsers.py) | Bronze → silver for the interest conditions: the API's `interestItems` and the legacy page's "Credit interest" and "Debit interest" tables, read into rows. Pure functions, shared by the capture and the load. |
| [`card_parsers.py`](card_parsers.py) | Bronze → silver for the card surface: pure functions from the captured JSON to the rows [`cards_load.py`](cards_load.py) writes, with no database handle, so each is testable against a synthetic payload. Holds the three readings that are easy to get wrong — the row key is minted from row content, because the API's `_id` is re-minted at every login and `transactionNr` is not a key, a `RESERVED` row is unposted activity rather than a transaction, and `merchantName` is the category while `details` is the merchant. |
| [`pdf_parsers.py`](pdf_parsers.py) | The document archive's extraction (one `pdfplumber` read per PDF: its text and the word positions two tables need) and the names the loader reads each kind by. Each kind has a reader module of its own, pure functions over the extracted pages: [`soa_positions.py`](soa_positions.py) with [`soa_transaction_list.py`](soa_transaction_list.py), [`account_statement.py`](account_statement.py), [`maturity_notice.py`](maturity_notice.py), [`payment_advice.py`](payment_advice.py), [`securities_advice.py`](securities_advice.py), [`quarterly_report.py`](quarterly_report.py), and what they share in [`pdf_common.py`](pdf_common.py). |
| [`prune.py`](prune.py) | Reclaim disk from the bronze tree and the `/debug` mount; see [Reclaiming disk](README.md#reclaiming-disk). |
| [`load.py`](load.py) | Parse bronze artifacts into a queryable SQLite silver database using the schemas in [migrations/](migrations/). Applies pending migrations on startup; each dump loads atomically (compound-key UPSERT on transactions, content-hash dedup for documents, skip on `dump_runs` for idempotency). Parses the card surface via [`card_parsers.py`](card_parsers.py), and the interest conditions via [`rate_parsers.py`](rate_parsers.py). Also walks the documents archive — the scraped one plus any bank-delivered PDFs under `supplied-documents/` — and reads it with one reader module per document kind, named in [`pdf_parsers.py`](pdf_parsers.py) (extracted with `pdfplumber`, bundled in the image): positions with their cost, and the transaction list, from each "Statement of assets"; cash balances and movements from each "Account Statement"; mortgage balances from maturity notices; payments from credit and debit advices; capital calls and contract notes; and the capital account and per-investment table of each private-markets quarterly report ([DESIGN.md](DESIGN.md) §3.6–§3.12). Each document is extracted once and parsed once per reader generation: both are cached under the collector's cache root, and every later walk replays them. Each pass is a module of its own beside it ([DESIGN.md](DESIGN.md) §4). |

### Why both CSV and MT940?

UBS offers three transactions exports per cash account: CSV, PDF
(server-rendered, bronze-only), and SWIFT MT940 (light + enriched
variants). This toolkit captures **CSV and the enriched MT940**.
They overlap but neither is a strict superset:

- **CSV gives more per-line detail.** Full beneficiary name +
  address, payment reference (RF/SCOR), counterparty IBAN, cost
  code, four distinct timestamps (Trade date, Trade time, Booking
  date, Value date), clean UTF-8.
- **MT940 carries opening + closing balances.** The CSV does not
  expose statement balances per chunk; MT940's `:60F:` / `:62F:`
  lines do, which is useful as an integrity check.
- MT940 truncates the `:86:` narrative and uses a Latin-1-ish
  encoding (mojibake on non-ASCII names).

`load` parses the CSV. The MT940 files stay in bronze as the
balance record; no loader reads them.

Both are a **cash-account** concern: SWIFT MT940 is not defined for
card transactions, and the card surface is not fetched as an export at
all (below).

### Why the card surface is fetched as JSON, not as an export

The card toolbar offers the same CSV and PDF exports the cash surface
does, and `download.py` fetches **neither**. The SPA reads its card area
from a REST API, and that JSON is strictly richer than what the export
renders from it: it carries a per-row `_id`, which the CSV has no
column for at all (a per-session handle, not a key; DESIGN.md §5.3),
plus the
purchase and booking dates, the posted and original amounts with their
currencies, the row's billing state, and the merchant category. Fetching
the export too would cost a request per account for a lossy copy of what
is already on disk.

Statement PDFs are the exception, and are fetched: the eDocuments
archive carries no card category, so a card statement exists nowhere
else. `--no-card-statements` keeps the periods and their figures while
skipping the rendered documents; `--no-cards` skips the surface
entirely.

The window is driven by `--lookback` like every other surface, with one
source-specific choice: the API filters on either the purchase date or
the booking date, and the collector asks for **booking date** — the date
the balance moved and the date a billing period is drawn on, so a
window's edges line up with the invoices captured beside it. Each row
carries both dates regardless, so nothing is lost to the choice.

The ledger pages at 300 rows behind a cursor, which the collector
follows to exhaustion. Both the ledger and the invoice archive reach
back about two years and no further — there is no deeper channel and no
statement backfill (DESIGN.md §5.5).

### Interest rates

The `rates` pass saves what each cash account earns and pays.

- For each cash account on the homepage, it opens the account's
  "Account information" page. It saves the SPA's own response to
  `/api/v3/cash-accounts/<accountId>?include=INTEREST_RATES` as
  `rates/<accountId>.json`.
- The legacy asset view's "Account balances" list links an account
  page for every cash account, mandate accounts included. The pass
  opens the list the way the portfolio overview's menu does. For each
  account the API did not state conditions for, matched by IBAN, it
  opens the account's "Account details" link in the list's frame. It
  saves the page the browser renders as
  `rates/legacy-<sha256 of the IBAN>.html`.
- The pass requests nothing itself. A route guard on the page aborts
  any write to the legacy app or the account API while it runs.

`load` writes the conditions to `account_rates` (DESIGN.md §3.11). An
account that states no condition gets no row, so it reads as "no rate",
not as 0%. Gold puts the credit side on the account's cash balances
([the adapter doc](../../wealthdb/docs/adapters/ubs.md)).

```sh
wealthdb collect ubs-web download --only rates         # the rate pass alone; the dump is marked partial
wealthdb collect ubs-web load
```

### The two UBS export caps

UBS enforces two hidden caps that `download.py` works around by
bisecting the request window:

| Surface | Cap | Behavior at the cap | Workaround |
| --- | --- | --- | --- |
| Documents list (`#/documents/bank-documents`) | 999 rows displayed | Banner "Not all documents are displayed right now" | `_walk_window` bisects `[--lookback..today]` recursively until each leaf window has < 999 docs |
| Transaction export, CSV and MT940 | 1000 transactions | MT940: an info-only dialog "A maximum of 1000 transactions can be exported" with no Export button. CSV: a dialog instead of a file | `_export_with_split` reads the rendered transaction count for the window; above 1000 it bisects and writes one file per leaf window, named `cash_<sha256-prefix>_<yyyymmdd>_<yyyymmdd>.<csv\|mt940>` |

Both bisections cap at `WINDOW_MAX_DEPTH = 20` and will not sub-divide
below `WINDOW_MIN_DAYS = 1`.

### Bronze layout

```
<bronze-dir>/
├── supplied-documents/                                            bank-delivered PDFs; no run, no manifest
│   └── <anything>.pdf                                             identified from the text it prints
└── 20260101T120000Z/                                              one run = one UTC-timestamped dir
    ├── run.json                                                   manifest (status, window, accounts, file inventory)
    ├── positions/
    │   ├── positions.csv                                          the consolidated default view
    │   └── positions_<sha256-prefix>.csv                          one per portfolio
    ├── transactions/
    │   ├── cash_<sha256-prefix>_<yyyymmdd>_<yyyymmdd>.csv         one or more per cash account
    │   └── cash_<sha256-prefix>_<yyyymmdd>_<yyyymmdd>.mt940       one or more per cash account
    ├── portfolio_transactions/
    │   └── transactions_<sha256-prefix>.csv                       one per managed portfolio
    ├── documents/
    │   └── <sha256>.pdf                                           content-addressed by the PDF bytes
    ├── rates/
    │   ├── <accountId>.json                                       the account API's answer, one per homepage account it answered for
    │   └── legacy-<sha256>.html                                   a legacy account page, named by its IBAN's hash
    ├── cards/
    │   ├── accounts.json                                          the card roster, whole
    │   ├── transactions_<sha256-prefix>_<yyyymmdd>_<yyyymmdd>.json  every ledger page for one card account
    │   ├── invoices_<sha256-prefix>.json                          that account's billing periods
    │   ├── invoice-details_<sha256-prefix>.json                   each period's reconciling totals
    │   ├── statements_<sha256-prefix>.json                        which statement file came from which period
    │   └── statements/
    │       └── <sha256>.pdf                                       content-addressed by the PDF bytes
    └── screenshots/                                               only with `download --debug`; never read by load
```

`supplied-documents/` holds the documents UBS produces only on request:
they appear in no e-banking listing, so `download` cannot reach them and
no manifest describes them. Each is identified from its own text rather
than its filename, keyed by its content hash, and skipped if the scraped
archive already holds the same bytes. The directory is not a run slug, so
`load` never walks it as a dump and `prune` never deletes it; it lives
inside the bronze tree so that `load --force` still rebuilds silver from
bronze alone. See [DESIGN.md](DESIGN.md) §3.7a.

The `<sha256-prefix>` collapses the opaque UBS account-id token to
16 hex chars. UBS account-ids all share a ~34-char per-customer
prefix, so a naive slice would collide silently — hashing avoids it.

The `run.json` status lifecycle is the fleet's
([collectors/README.md](../README.md#debug-artifacts-run-status-and-pruning-bronze)).
Specific to ubs-web:

- `--dry-run` writes nothing to bronze, not even a `run.json`.
- `--only PASS` finalizes the dump as `partial`, not `complete`.
- `load` reads `complete`, `partial` and statusless (legacy) dumps.
  It skips every other dump, and `prune` keeps exactly what `load`
  reads.

[DESIGN.md](DESIGN.md) §4 has the detail.

### Silver schema and gold-merge contract

Silver lives at `$XDG_DATA_HOME/wealthdb/ubs-web/ubs-web.db` by default;
companion PSN silver is at `$XDG_DATA_HOME/wealthdb/ubs-psn/ubs-psn.db` (from
`ubs-psn`). The schema is built by the files in
[migrations/](migrations/), and each file's header says what it adds.
Silver holds:

- what the live fetch reads: `banking_relationships`, `portfolios`,
  `accounts`, `positions`, `mortgages`, `transactions` and `documents`;
- a managed portfolio's trades from the portfolio export:
  `portfolio_transactions` (DESIGN.md §3.7b);
- the credit-card surface: `card_accounts`, `card_transactions`,
  `card_invoices` and `card_statements` (DESIGN.md §5.9);
- what the PDF archive states: `historical_position_snapshots`,
  `historical_cash_balances`, `historical_mortgages` and
  `statement_overview_totals` (DESIGN.md §3.8), `advices` (§3.9),
  `statement_trades` (§3.10) and
  `private_market_reports` with `private_market_report_lines` (§3.12).
  The statement-era cash movements land in `transactions` (§3.6);
- the cash accounts' interest conditions: `account_rates`
  (DESIGN.md §3.11);
- bookkeeping: `dump_runs`, `parser_generations` and `schema_meta`.

[DESIGN.md](DESIGN.md) holds the design notes: identifier
conventions, IBAN ↔ PSN AcctId conversion, the transaction splice and
the historical-snapshot reconstruction.

## Session lifecycle

A UBS netbanking session has two layers:

- **Session cookie.** UBS's auth gateway sets it once the login and
  the QR challenge complete. `login` saves it to the state file at
  `--state-path`, and `download` and `explore` reuse that file. UBS
  sets its lifetime by policy.
- **Access App QR challenge.** Every fresh login raises one. It cannot
  be scripted away.

So `login` runs once, and `download` runs freely while the cookie
lives. When `download` reports the session is dead, `login` runs
again.
