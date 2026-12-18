# manual

This collector records holdings that have no bank or website behind
them:

- a house or a flat you own directly;
- a loan you made privately;
- a convertible loan (CLA) into a private company: a loan that is
  expected to turn into shares at the company's next funding round;
- a direct stake in a private company, such as a German GmbH or a Swiss
  AG;
- a stake in a fund or an SPV that no other collector reads;
- anything else of value with no portal, such as money held back after
  a sale (escrow).

Every other collector fetches data from a source. This one has **no
source**: you type the holdings into a few CSV files, which any
spreadsheet can save. `load` checks the files and puts them into the
collector's own database. The holdings then show in
`wealthdb holdings positions` and the other reports.

The files record each holding, its value over time, the money paid in,
and what a sale brought. Cash stays with the banks
([What does NOT belong here](#what-does-not-belong-here)).

What you need: a spreadsheet or a text editor. There is nothing to sign
in to, so there is no password, no `~/.secrets/manual.env` and no
container.

[collectors/README.md](../README.md) describes what every collector
shares, and [the architecture overview](../../DESIGN.md) how wealthdb
fits together. [DESIGN.md](DESIGN.md) says how this collector works
inside.

## Tools

| Script | Purpose |
| --- | --- |
| [`load.py`](load.py) | Checks `accounts.csv`, `positions.csv`, `valuations.csv`, `cost_basis.csv` and `exits.csv`, and rebuilds the collector's database from them. The checks are strict: one bad row fails the whole load, with its `file:row:column`. |
| `login` | **N/A.** No source, no session. `wealthdb collect manual login` does nothing and says so. |
| `download` | **N/A.** Nothing to fetch; you keep the CSVs by hand. `wealthdb collect manual download` does nothing. |
| `prune` | **N/A.** Nothing to clean up (see [below](#reclaiming-disk-prune)). |

## Layout

```
$XDG_DATA_HOME/wealthdb/manual/            <- the data folder you keep by hand (outside the repo)
├── accounts.csv             OPTIONAL: one row per account, for holdings taxed differently
├── positions.csv            one row per holding
├── valuations.csv           what each holding is worth, one row per (holding, date)
├── cost_basis.csv           OPTIONAL: money paid in so far, one row per (holding, date)
├── exits.csv                OPTIONAL: what a sold holding brought, one row per holding
└── manual.db                the collector's database (written by load; safe to delete and rebuild)
```

`$XDG_DATA_HOME/wealthdb` is `~/.local/share/wealthdb` unless you moved
it ([INSTALL.md](../../INSTALL.md#your-files)).

## Quick start

1. Pick "Manual holdings (CSV files)" in `wealthdb config`.
2. Write `positions.csv` and `valuations.csv` in the data folder above.
   The smallest useful pair is in [A first example](#a-first-example).
   [`examples/`](examples/) holds a larger sample, made up, with most
   kinds of holding: a note that converts into shares, a fund paid in
   over several capital calls, a sale, and a second account. Copy it as
   a starting point and replace the made-up holdings with your own.
3. Run `wealthdb refresh`. It loads the files and updates the reports.

Add `accounts.csv` when holdings are taxed differently, `cost_basis.csv`
when a commitment is paid in over time, and `exits.csv` once something
is sold.

In a checkout, build the collector's environment once with
`make build-manual`
([collectors/README.md](../README.md#build-scaffolding)). An installed
copy needs no build. To load the files without the rest of a refresh:

```bash
# Check the CSVs and rebuild $XDG_DATA_HOME/wealthdb/manual/manual.db
wealthdb collect manual load
```

The CSV folder is the collector's data folder. `--data-dir` and
`--silver-db` move it and the database, in the order every collector
follows
([collectors/README.md](../README.md#the-wrapper--the-wealthdb-collect-contract)).
`-v` shows debug messages. Every load rebuilds the database in full
from the CSVs as they are, so a load after an edit shows the new state.
There is no history of downloads to reconcile.

To try it on the made-up sample, from this folder:

```bash
wealthdb collect manual load --data-dir examples --silver-db /tmp/manual-example.db -v
```

### A first example

A house bought in 2019 and a private loan made in 2023. Both are made
up. `positions.csv` names each holding once:

```
id,kind,vehicle,display_name,currency,acquired_at
house-1,real_estate,,House A,CHF,2019-05-01
loan-1,other,loan,Private loan B,USD,2023-03-01
```

`valuations.csv` says what each one is worth, and when. The first row of
each holding is dated on its `acquired_at` day: that is what it cost.

```
position_id,as_of_date,value,currency,notes
house-1,2019-05-01,800000,CHF,Purchase price
house-1,2024-12-31,1010000,CHF,Appraisal
loan-1,2023-03-01,50000,USD,Amount lent
```

The house is worth 800,000 CHF from May 2019, and 1,010,000 CHF from
the end of 2024. The loan is worth 50,000 USD until a later row says
otherwise. The columns this example leaves out are optional, and
[The CSV files](#the-csv-files) explains each one.

## The CSV files

Each file has the same columns for every kind of holding. Anything that
only one kind needs goes in a JSON column, `payload`. So a new kind of
holding, or a new field for one, never needs a new column. A column
marked optional can be left out of the file. [DESIGN.md](DESIGN.md)
has the full details and how the holdings reach the reports.

**accounts.csv** has one row per account. It is **optional**. Without
it, every holding lands in one account: `manual`, of kind `other`,
taxed as `taxable_personal` and `self_directed`. That is right for
holdings with one owner and one tax treatment.

Add the file when two holdings are taxed differently. A stake held
through a trust or a company is not the holder's own taxable property.
Putting both into one account makes every report by tax treatment
wrong. An account here is a *declaration*, not something fetched. It
says "these holdings are held under this tax treatment, managed this
way". Such an account is also called a sleeve.

| column | notes |
| --- | --- |
| `id` | a stable id you choose, such as `manual` or `sleeve-b`. Unique. `positions.account_id` names it. |
| `display_name` | a label (made up, in any file committed to the repo) |
| `account_kind` | the kind of account, from wealthdb's list. `other` fits a holding owned directly, with no institution around it, which is the usual answer here. The full list is `ACCOUNT_KINDS` in `load.py`. |
| `tax_wrapper` | optional: the tax treatment, from wealthdb's list (`trust_non_grantor`, `custodial_utma`, `pillar_3a`, …). Blank means `taxable_personal`. The list is `TAX_WRAPPERS` in `load.py`. |
| `management_style` | optional: `self_directed` \| `advisory` \| `discretionary` \| `automated`. Blank means `self_directed`. |
| `notes` | free text (optional) |
| `payload` | a JSON object (optional) |

`load` checks all three of `account_kind`, `tax_wrapper` and
`management_style` against wealthdb's lists. So a near-miss, such as
`trust` for `trust_non_grantor`, fails with its row number in hand,
instead of reaching the reports unnoticed.

> An entry for the same account in `account_overrides` of
> `wealthdb.cfg` still wins, because the config is applied last. For
> holdings kept by hand, this file is the better place: it sits next to
> the holdings it describes.

**positions.csv** has one row per holding.

| column | notes |
| --- | --- |
| `id` | a stable id you choose, such as `re-001`, `pe-001`, `cn-001`, `pf-001` or `spv-001`. Unique. |
| `account_id` | optional: the `accounts.csv` row that holds it. Blank means the default account above. Naming an account that the file does not declare is an error: no account is made silently. |
| `kind` | what the holding is: `real_estate` \| `private_equity` \| `convertible_note` \| `private_fund` \| `spv` \| `mortgage` \| `other`. `other` takes everything else, such as a receivable. wealthdb works out the asset class from `kind` and `vehicle` together. A new kind takes one line in `POSITION_KINDS` in `load.py`, and the database needs no change. |
| `vehicle` | optional: how the holding is held ([TAXONOMY.md](../../wealthdb/docs/TAXONOMY.md)): `physical` \| `stock` \| `fund` \| `spv` \| `convertible_note` \| `loan` \| `escrow` \| `mortgage` \| … Blank takes the default for its `kind`: real_estate→physical, private_equity→stock, spv→spv, private_fund→fund, convertible_note→convertible_note, mortgage→mortgage, other→other. Set it on a `kind=other` row, so that the reports show the right vehicle: money held back after a sale is `escrow`, a private loan is `loan`. The full list is `POSITION_VEHICLES` in `load.py`. |
| `display_name` | a label (made up, in any file committed to the repo) |
| `currency` | the ISO 4217 code, such as `CHF` or `USD` |
| `acquired_at` | `YYYY-MM-DD` |
| `closed_at` | `YYYY-MM-DD`. Blank while still held. Set it when the holding is sold in full, or when a note converts. |
| `notes` | free text (optional) |
| `payload` | a JSON object of the fields for its kind (optional; see below) |

**valuations.csv** says what each holding is worth: one row per holding
and date. Columns: `position_id`, `as_of_date`, `value`, `currency`,
`notes`, `payload`. The value on a date is the latest row on or before
it. The row dated on the holding's `acquired_at` is its cost basis, the
book value the reports show, unless `cost_basis.csv` covers the holding.

**cost_basis.csv** is optional. It holds the money paid into a holding
as of a date, for a holding whose cost is not its first valuation: a
fund commitment paid in over several capital calls, say. Columns:
`position_id`, `as_of_date`, `amount`, `currency`, `notes`. Each row is
the total paid in so far, before any capital paid back. A holding with
rows here takes its book value from them: the latest row on or before
the date, and none before the first row. A holding without rows keeps
the valuation on its `acquired_at`.

**exits.csv** is optional. It holds what a holding brought on the day
it left. Columns: `position_id`, `exit_date`, `proceeds`, `currency`,
`notes`. One row per holding. The proceeds include any part an agent
holds back; that part is a holding of its own, of vehicle `escrow`. A
write-off is proceeds 0. The holding's `closed_at` is the exit date: a
blank one is filled in, and a different one fails the load. wealthdb
books the exit as a sale, with the gain measured against the holding's
cost basis.

### `payload` cheat-sheet

Each kind can carry fields of its own in `payload`, as a JSON object.
These are the usual ones:

```jsonc
// real_estate
{"property_type": "residential", "ownership_pct": 100, "city": "...", "country": "CH"}
// convertible_note  (0% venture note)
{"principal": 25000, "interest_rate": 0, "cap": 5000000,
 "maturity_date": "YYYY-MM-DD", "conversion_terms": "...", "counterparty": "..."}
// private_equity
{"ownership_pct": 10, "share_cnt": 1000, "fiduciary": "...",
 "converted_from_position_id": "..."}   // last key present only if it came from a note
// private_fund  (LP interest)
{"role": "limited_partner", "commitment": 500000}
// spv  (single-deal vehicle)
{"spv_name": "...", "company": "...", "round": "Series X", "post_money_valuation": 250000000,
 "carry": 0.20, "deal_lead": "...", "platform": "...", "funding_account": "..."}
```

In the CSV file, the JSON sits in double quotes, and each double quote
inside it is written twice, as in
[`examples/positions.csv`](examples/positions.csv). A spreadsheet does
this by itself when it saves.

## Maintaining the files

Every change is a line in a CSV, followed by `wealthdb refresh` or
`wealthdb collect manual load`. The load rebuilds the database from
scratch each time. So there is no state to reconcile, and a change is
never half applied: fix the line, and run it again.

**Add a holding.** Add one row to `positions.csv`, and one row to
`valuations.csv` dated *exactly* on its `acquired_at`. That first
valuation is the cost basis, and without it the holding has none. Then
add new values as they arrive.

**Record a capital call.** For a commitment paid in over time, add a row
to `cost_basis.csv` on each call date, with the total paid in so far.
The book value then follows the capital called, not the commitment.

**Value it again.** Add one row to `valuations.csv` per holding and
date. The value on any date is the latest row on or before it, so a
value carries forward. A property appraised every few years needs a row
only when the appraisal arrives, not one a year. Values may be
irregular and far apart.

**Sell it.** Add one row to `exits.csv` with the date and the proceeds;
the holding's `closed_at` follows. It leaves the portfolio from that
date. No row is deleted, so its history before that stays. Pick the day
the cash arrives in an account that wealthdb already tracks. Then the
holding hands over to that deposit with no gap and no overlap. A holding
written off is an exit with proceeds 0.

**Close it without a sale.** Set `closed_at` on the holding and add no
exit: a note that converted, or a holding that moved elsewhere.

**Convert a note to shares.** Close the note (`closed_at`), and open the
shares with `payload.converted_from_position_id` naming the note. The
load checks that the name resolves. No transaction is recorded on
either side. The conversion lives in the two holdings, because no cash
moved.

**Move a holding into another account.** Add the account to
`accounts.csv`, and set the holding's `account_id`. Nothing else
changes. Holdings without an `account_id` stay where they were.

**Record a holding with estimated values.** When no statement reports a
holding's value, enter it as a holding and value it from whatever
evidence exists. Say in `notes` and `payload` that the values are
estimates, so that a later reader does not take them for reported
figures.

**Money held back after a sale.** Proceeds that an agent holds back
after a sale are a holding of their own (`kind=other`,
`vehicle=escrow`). It opens the day the sale closes, at the amount held
back, and its value goes down as claims are paid from it. A claim paid
to someone else is only a lower value: it needs no row anywhere else.
The sold holding closes at the cash it produced, and the held-back
holding carries the rest. Together they should add up to the gross,
less any fee; that check catches a wrong share count. A release is
held-back money that comes back to you. When it comes back with no bank
in between, the *cash* side of the release goes in the CSV file that
the config key `equity_transfers` names, not here: [DESIGN.md](DESIGN.md)
§6.

### What does NOT belong here

Cash. A wire that pays for a purchase, pays a fee or returns a
distribution is a real movement in a bank account that another
collector reads already. Recording it here would count it twice. The
purchase date lives on the holding; the money lives with the bank. See
[DESIGN.md](DESIGN.md) §6.

Anything a source can be read or exported from. A brokerage, a bank, a
crypto exchange: each of those gets its own collector, and a collector
that fetches beats one that is typed.

### A trial load

```bash
wealthdb collect manual load --silver-db /tmp/manual-check.db -v
```

This checks the CSVs into a throwaway database, and leaves the real one
untouched. It is worth it after many edits at once. A load is
all-or-nothing either way, but a failure is easier to read before the
real file is touched.

### Saving from a spreadsheet

The files are CSV: UTF-8 text with a comma between the cells.

- In Excel, choose "CSV UTF-8 (Comma delimited)". In some locales a plain
  "CSV" puts semicolons between the cells, and `load` refuses that file.
- A number has a dot before its decimals and no thousands separator:
  `1250.50`, not `1'250,50`.
- A date is `YYYY-MM-DD`.
- The row in an error message is the row the spreadsheet shows.

## Validation

`load` refuses the whole load, with a `file:row:column` message and a
non-zero exit, on any of these:

- a file that is not UTF-8 text, or one with semicolons between the
  cells;
- a required column that is missing, a column that is unknown
  (misspelled) or repeated, or a row with more cells than the header;
- a duplicate id;
- an unknown `kind` or `vehicle`;
- an `account_kind`, `tax_wrapper` or `management_style` that is not on
  wealthdb's list;
- a bad date, currency or number, or a negative amount;
- a `closed_at` before `acquired_at`;
- a `positions` `account_id` not present in `accounts.csv`;
- a `valuations`, `cost_basis` or `exits` `position_id` not present in
  `positions.csv`;
- a `valuations`, `cost_basis` or `exits` currency that differs from the
  holding's;
- two rows for one (holding, date) in `valuations.csv`, or in
  `cost_basis.csv`; two exits for one holding;
- an exit dated before the holding was acquired, or on another day than
  its `closed_at`;
- a `converted_from_position_id` that names a holding not in
  `positions.csv`;
- a malformed JSON `payload`, or one that is not a JSON object.

It warns, and still loads, in two cases:

- a valuation dated before the holding's `acquired_at`;
- an account that holds no holding. This is usually a typo in an
  `account_id`, or an account left behind after its last holding
  closed.

When `positions.csv` is missing or empty, the database keeps what it
held. `load` warns and exits 0. `load --force` stops with an error and
exits 1.

## Reclaiming disk (`prune`)

`prune` does nothing here. `wealthdb collect manual prune` says why and
exits 0. The collector keeps no download folders and writes no debug
files. The CSVs are what `load` reads, and the only copy, so they are
never cleaned up. `load` rebuilds `manual.db` from them, so deleting it
by hand is safe. [DESIGN.md](DESIGN.md) §1 gives the reasons.
