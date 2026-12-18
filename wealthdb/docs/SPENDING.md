# Spending

The spending report shows where a household's money went. It reads the
payments, card purchases and fees on every account wealthdb tracks. It
puts each one in a category, such as groceries, travel or bank fees.
Money that only moves between the household's own accounts is left
out. So is money invested, and a payment that pays down a mortgage or
a loan. The report shows the rest as totals per period or per
category, or line by line.

These categories are for spending only. Holdings have a classification
of their own, by `asset_class` and `vehicle`, in
[TAXONOMY.md](TAXONOMY.md).

## Reading the report

The report answers questions such as these:

- How much did the household spend each month?
- Which categories take the most, and which grew since last year?
- Which merchants were paid, and how much?
- What did each portfolio cost in fees, against what it held and
  earned?
- Which payments could wealthdb not place yet?

Some examples:

```sh
# The last twelve months, one row per month
wealthdb spending summary

# The year 2025, one row per category
wealthdb spending categories 2025 --period annual

# The last twelve months per category, beside the twelve months before
wealthdb spending categories --vs-last-year --period total

# Every payment to a merchant whose name holds "market",
# with the step that chose its category
wealthdb spending transactions -F "merchant contains market" -C +provenance

# What each portfolio cost in 2025
wealthdb spending fees 2025
```

With no dates, a view covers the last twelve months. A year, a month or
a day picks that period, and two dates pick a range. `--period` sets
the size of each row's period: `monthly` by default, and `total` on
`fees`. `-x` names the currency, by default the config's
`default_currency`. Each amount is converted at the rate of its own
day, or the latest rate before it. A view prints a table. `-f csv` and
`-f json` print the same rows for another program. The Spending
dashboard shows the same figures in a browser.

### The main columns

- `spend`: money paid out, as a positive amount.
- `refunds`: money paid back, also positive. A merchant's refund counts
  here, and so does a repayment linked to the payment it answers, such
  as an expense claim paid back.
- `net_spend`: `spend` less `refunds`.
- `txn_count`: the number of lines.
- `category`: the category's name as it reads, such as "Groceries".
  On the `categories` view, `category_id` behind `-C` is its exact
  value, such as `FOOD_AND_DRINK_GROCERIES`. That view groups by about
  a dozen broad categories, such as "Food and drink".
  `--level detailed` splits them into the finer ones.
- `share_pct`: the category's share of its period.
- `merchant`: who was paid. It is the name a model gave the merchant,
  or else a short form of the statement text, in capitals. It is blank
  on a line that paid no merchant, such as cash taken out or a gift. On
  a card bill it names the card company, but only where wealthdb's
  built-in card rule knows that company's wording. Any other card bill
  shows a blank (§7).
- On the `transactions` view a payment is negative, as on a bank
  statement.

### Categories that mark something

- `(uncategorized)`: nothing could place the line yet.
  `wealthdb categorize` works on these lines.
- "Uncategorized card spend": a bill paid to a credit card that
  wealthdb does not collect. The bill is the only trace of that
  spending, so it counts. Once the card is collected, its own purchases
  replace the bill.
- "Cash withdrawal": cash taken out. What the cash bought has no
  record.
- "Gift": money given to a person. Only a rule or a pin from the config
  places it.

### What chose each category

On the `transactions` view, `-C +provenance` names the step that chose
the line's category. The first six are listed from strongest to
weakest:

- `manual`: a pin, a correction written for one transaction.
- `matcher`: a movement whose two halves wealthdb found and paired,
  such as a move between two of the household's own accounts.
- `rule`: a rule built into wealthdb, or one from the config.
- `provider`: the bank's or card company's own category for the line.
- `model`: the answer a language model gave for the merchant.
- `kind`: the kind of the transaction, such as a fee or a tax, where
  nothing else placed the line.
- `signature-only`: nothing placed the line. It waits for
  `wealthdb categorize`.
- `reimbursement`: a repayment set against the payment it answers.

### Quality tags

- `--vs-last-year` adds `year_before`, the same days a year earlier,
  and `change_pct`, the change in percent. Its `quality` column marks
  what a comparison misses:
  - `in_progress`: the period has not ended, so its figure still grows;
  - `no_year_before`: the data starts after the year before begins, so
    there is little or nothing to compare with.

  Each side is converted at its own days' rates, so a currency move can
  read as a change.
- On `fees`, a row is a portfolio, or an account outside any
  portfolio. `fee_rate_pct` is its fees as a yearly share of its mean
  value. `twr_pct` is its time-weighted return: the return with money
  paid in or taken out left aside. Its `quality` column says what the
  row misses:
  - `no_mean_value`: its mean value is not above zero, so there is no
    rate;
  - `part_window_value`: it held a value on only part of the period;
  - `no_return`: the returns report has no monthly return for it in
    the period;
  - `unpriced_fees=N`: N fee lines have no rate to the output currency.

  It also carries the quality tags of the monthly returns it chains.

### When a figure looks wrong

- **One line is in the wrong category.** Write a pin: a row in the CSV
  file the config key `spending.pins` names. A pin names a transaction
  by its source, account, day, amount and currency, and sets its
  category ([§3, *Pins*](#pins)).
- **A payee that recurs is in the wrong category, or in none.** Add a
  rule to `spending.rules`. A rule matches text on the statement line
  and sets the category
  ([§3, *Config-supplied rules*](#config-supplied-rules)).
- **The model gave a merchant the wrong category, on every line.**
  `wealthdb categorizations spending` lists the model's answers, each
  under its merchant key in the `signature` column.
  `wealthdb categorizations spending --forget "SIGNATURE"` removes one,
  and the next `wealthdb categorize spending` asks again
  ([§8, *Undoing a merchant verdict*](#undoing-a-merchant-verdict)).
- **Many lines are `(uncategorized)`.** `wealthdb categorize spending`
  asks the language model the config names. By default it sends only
  short merchant keys taken from the statement text, each with a count
  of its lines. It also sends examples already answered. A key that
  looks like a transfer is never sent. By default neither is a bare
  person's name on a bank account. A rule or a pin places those
  ([§5](#5-what-leaves-the-machine), [§6](#6-the-model-tier)).
- **A move between two of the household's own accounts counts as
  spending, or a real payment is missing as a transfer.** Add a `match`
  or an `unmatch` line to the file `spending.transfer_overrides` names
  ([§3, *The override ledger*](#the-override-ledger)). Where the bank's
  text names the other account, list that text in
  `spending.internal_transfer_matching.names`. Such moves then pair
  with the right partner
  ([§3, *Named counterparties*](#named-counterparties)).
- **A card bill reads "Uncategorized card spend".** Collect that card.
  Its purchases replace the bill on the next load
  ([§2](#2-the-taxonomy)).
- **A card's spending counts twice: once as its purchases, and again as
  "Uncategorized card spend".** This happens when the card bills in one
  currency and is paid from an account in another, so the payment and
  the card's record of it do not pair. Add the text that names the card
  account on the bank's line to
  `spending.internal_transfer_matching.names`, and the two pair. A pin
  or a config rule on the bill fixes it too
  ([§3, *The reference road*](#the-reference-road)).
- **A refund or an expense claim does not reduce the payment it
  answers.** Add a `reimburse` line to the file
  `spending.transfer_overrides` names
  ([§3, *Reimbursements*](#reimbursements)).
- **An account should not count at all.** A donor-advised fund is one
  example: its grants repeat giving already counted when the fund was
  paid into. List its account id under `spending.accounts.exclude`
  ([§1](#1-scope-outflows-only)).

A change to `spending.rules`, `spending.accounts` or
`spending.internal_transfer_matching` takes effect at the next
`wealthdb load -a`. So does a change to the CSV files `spending.pins`
and `spending.transfer_overrides` name. `wealthdb refresh` runs a load
too.

The numbered sections below are the reference: the exact rules each
step follows.

## For developers

Related design in [DESIGN.md](DESIGN.md):

- §4.11: the `categorize` and `categorizations` subcommands;
- §4.12: the `spending` read command and its flags;
- §5.1: the `spending` config block;
- §10.10: the report macros;
- §13.10: the pins ledger.

Every macro below lives in `wealthdb/internal/gold/derived/40_flows.sql`.
A table, a column or a seeded row names the gold migration that adds it.

---

## 1. Scope: outflows only

Spending counts money that leaves the tracked accounts. Money that
arrives, and investments bought or sold, belong to other reports:

- Income, credited interest and dividends are
  [INCOME.md](INCOME.md)'s. The same steps sort them, in the same run
  as spending.
- Buys and sells are the cash flow statement's
  ([CASHFLOW.md](CASHFLOW.md)).

One inflow joins: a repayment linked to the outflow it answers nets as
a refund (§3, *Reimbursements*).

The taxonomy carries only what this side may assign. It drops five of
Plaid's primaries: `TRANSFER_IN`, `TRANSFER_OUT`, `LOAN_PAYMENTS`,
`LOAN_DISBURSEMENTS` and `OTHER` (§2). Plaid's `INCOME` primary is
vendored for the income family. Investment fees stay
in: they are money leaving, and they have a value of their own (§2).

The population is layered in SQL, each layer narrower
than the one it reads, so no Go-side predicate restates any of it:

| macro | what it is |
|---|---|
| `spend_scoped_accounts()` | which accounts count at all: EVERY account by default, because whether an account can pay a fee is not a property of its kind. A `spend_account_scope` row is the only thing that takes one out |
| `spend_enrichment_population(f, t)` | what the enrichment pass may write a verdict for |
| `spend_matcher_pool(f, t)` | what the internal-transfer matcher sees — deliberately BROADER on two axes: the transfer-eligible KINDS, which include the income side the spending base excludes, on EVERY account rather than the scoped ones. ONE pool for both families: income reads its verdicts and pairs nothing ([INCOME.md](INCOME.md) §1). The legs the pass builds from it also carry the reference their source stamped, which is not a column of the macro but a second read over `transactions` (§3, *The reference road*) |
| `spending_lines_own(f, t)` | the population with its category resolved, less own-account moves, capital deployed, debt repayments and crossings to untracked plans (§2) |
| `spending_lines_base(f, t)` | what a report charts: `spending_lines_own` plus each linked repayment, as a refund in its outflow's category (§3, *Reimbursements*). A bill on a card not itemized (`card_spend`) and a cash gift (`gift`) stay in |

The layering is not decoration. The enrichment pass is the thing that
*decides* which rows are own-account moves, so it cannot read a
population that has already dropped them — that would be circular. And
the matcher pool is not a narrowing of either: a matcher can only pair
legs it can see, and the receiving half of a movement out of a cash
account lands wherever the money went, which is usually an account no
spending report charts. A pool restricted to the spending scope leaves
every such movement one-legged, and a one-legged outgoing leg is
indistinguishable from spending.

The reports over that base — `report_spending_{summary,categories,
transactions}` and the multi-currency
`report_spending_transactions_multi`, and the `web_spending` serving
view — restate none of it. Sign-split magnitudes, period bucketing,
shares, and why the summary-equals-categories identity cannot catch a
wrong exclusion: DESIGN.md §10.10.

`wealthdb spending <view>` is the CLI over those macros, and restates
none of it either — see §7.

`spend_account_scope` is the only place an account leaves the scope. A
donor-advised fund is one
example: its grants would double-count giving already booked when the
fund was contributed to. Such a rule argues about a particular
arrangement rather than about a kind. It is configuration
stamped into gold, on the
`SetFxPriorities` precedent: the report macros need no runtime config
injection, and removing an entry from `spending.accounts` removes its
effect on the next pass rather than leaving it behind. The key is an
account id — `spend_scoped_accounts()` joins the stamped row to
`accounts` on exactly that — so an entry naming a nickname or a display
name scopes nothing; the pass counts those and the load summary reports
how many there were.

---

## 2. The taxonomy

The categories come from Plaid's published list for personal finance,
version 2. The values wealthdb keeps are copied word for word, and it
adds values of its own. On the spending side, thirteen are for money
no merchant category fits. Examples are a move between own accounts,
cash taken out, and a bill for a card wealthdb does not collect. Three
more name costs Plaid's list has no word for: online subscriptions,
investment fees and tax withheld at source.

### Provenance

The vocabulary is **Plaid's Personal Finance Category taxonomy,
version 2**, vendored verbatim into
`internal/canonical/spendtaxonomy.go`. The source is the PFCv2 columns
of `pfc-taxonomy-all.csv`, retrieved 2026-10-03. Version 2 has 18
primaries and 127 detailed values. Values and descriptions are copied
exactly, with only trailing whitespace trimmed, so a refreshed CSV
diffs cleanly against the table.

It is vendored rather than fetched, so a taxonomy revision arrives as
a reviewable diff instead of silently re-labeling history. Gold's
`spend_categories` dimension holds this table. The derived set stamps
it whole: each value with its label, its catch-all flag and its roles
(`canonical.CategoryRoles`: which base it leaves and where the cash
flow statement draws it). So the two cannot drift. A new value is a
row here and a new derived version. A value that is renamed or retired
also needs a migration that moves the stored verdicts.

wealthdb vendors 13 of the 18 primaries:

- The spend side is **the 12 spending primaries and their 82 detailed
  values.**
- `INCOME` and its 13 values are vendored for the other family. One
  table, one dimension, and a `family` column tell the two vocabularies
  apart. See [INCOME.md](INCOME.md) §2.

It leaves out the other five, each for its own reason:

- `TRANSFER_IN` and `TRANSFER_OUT` say money moved, not whose account
  it reached. The matcher pairs an own-account move, and the crossing
  deltas below name the rest.
- `LOAN_PAYMENTS` and `LOAN_DISBURSEMENTS` are a debt paid down and
  money borrowed. Deltas name both. An installment is `debt_repayment`,
  `card_spend` or `mortgage_transfer`. Money borrowed is the income
  side's `loan_proceeds`, or `mortgage_transfer` for a mortgage
  tranche.
- `OTHER` is Plaid's bucket for a row it could not place. A row no
  tier places stays uncategorized instead, and so stays in the model
  tier's backlog (§3).

`LOAN_PAYMENTS` is the load-bearing drop. A mortgage payment leaving a
cash account never counts as spend. Where gold holds the mortgage
(`AccountKindMortgage`), the matcher pairs the two legs as
`internal_transfer`: the payment moves value between two accounts the
product already holds. Otherwise a built-in rule reads the narrative
and places `mortgage_transfer`. An installment on any other loan is the
`debt_repayment` delta below, which is what the dropped primary was for
minus the interest share nothing in the data splits out.

### The thirteen deltas the spending side reads

Thirteen values the SPENDING side reads are the product's own rather than
Plaid's — eighteen rows across both families, of which these thirteen
reach this one. They are primary-level (primary == detailed, so each
groups as its own bucket) and keep the repo's lowercase enum idiom,
which also marks them at a glance as not-from-Plaid. The ones marked
*both* mean the same thing read from either direction and are ONE row
in the dimension:

| value | meaning |
|---|---|
| `internal_transfer` | *(both)* movement between two accounts the product already tracks, either leg — card payments, funding wires, payments to a tracked mortgage, a pension contribution arriving |
| `cash_withdrawal` | cash taken out at an ATM or a counter; what it was then spent on is unobservable |
| `card_spend` | a credit-card bill paid to an issuer whose card is not itemized in wealthdb — generic card spend, in the base until the card is collected |
| `gift` | *(both)* a cash gift or family support, given or received — with no merchant, employer or issuer behind it; not a gift item bought in a shop, and not a donation to a non-profit |
| `investment` | capital deployed from a cash account — a securities subscription, a deposit into a wallet — to a destination the product does not track; not consumed, and not an own-account move |
| `other` | *(both)* money moved that no rule, matcher or model could place — a payment on the outflow side, a receipt on the inflow side |
| `debt_repayment` | an installment to a lender the product does not track — a car or student loan serviced, a credit line paid down; a liability reduced rather than anything consumed |
| `retirement_transfer` | *(both)* a crossing to or from a retirement plan the product does not track; the row's own direction says which |
| `education_transfer` | *(both)* the same for an education plan or savings account |
| `health_transfer` | *(both)* the same for a health savings account |
| `trust_transfer` | *(both)* the same for a trust that is a separate taxpayer |
| `deposit_transfer` | *(both)* the same for a bank's own deposit product the collector does not list as an account — a call deposit, a fixed-term deposit, a notice account; the interest it pays is income and is not this |
| `mortgage_transfer` | *(both)* an installment paid to, or a tranche drawn from, a mortgage servicer the product does not hold as an account; drawn under financing, where the interest/principal split applies, rather than as a crossing |

The last seven serve the cash flow statement
([CASHFLOW.md](CASHFLOW.md)) and leave `spending_lines_base`:

- the crossings, because the money is still the holder's;
- `debt_repayment` and `mortgage_transfer`, because they reduce a
  liability rather than buying anything. That is `investment`'s
  argument read against a debt.

No spending report shows them. They exist so the movement has an
honest home rather than reading as uncategorized spend.

`cash_withdrawal` is its own primary rather than a guess, so a report
can show how much of a period's spending is simply unattributable
instead of hiding it inside a plausible-looking category. The built-in
atm rule places it from a narrative that names the machine; the
provider tier places it from a booking type that does (§3), which is
how the rows whose narrative is nothing but a bank tag are reached. The
rule stands down where the provider filed the row as a bank fee or as a
payment on a debt (§3).

`investment` encodes one policy: **capital deployed is not spending.**
It is an `internal_transfer` when the destination is an account the
product tracks — the matcher sees both legs, or a rule knows the account
— and an `investment` when it is not. The vendored vocabulary is
consumption through and through, so without a value of its own an
outright securities purchase from a cash account, which the bank books
as a plain withdrawal, has no honest home: `internal_transfer` would be
false, `other` is excluded from nothing and explains nothing, and every
vendored category says the money was consumed. It is excluded from
`spending_lines_base` exactly as `internal_transfer` is, and it is a
delta, so the model may never emit it; the rule tier and the pins are
what place it.

`card_spend` encodes the opposite policy, and is the one delta that
*is* spending: **an unpaired card bill is spend on an unitemized card,
never an own-account move.** A household pays its card bills from its
cash accounts. When wealthdb collects the card, the bill pairs with
the card's own `card_payment` leg through the matcher and nets out as
`internal_transfer` — correctly, because the purchases are itemized on
the card. When it does not — and no user collects every card — the
bill is the only trace of that spending, and filing it as
`internal_transfer` deletes real consumption from every total,
silently, at whatever size the bill was. So the built-in card-payment
rule (§3) places `card_spend`: a placeholder primary, **included** in
`spending_lines_base`, whose exclusion list names each excluded
value, not "every delta". It is shown as its own line
in every category report so it is
visible rather than hidden, and replaced by itemized purchases the day
the card is collected, because the matcher outranks the rule. It is a
delta, so the model may never emit it; the built-in rule, a config
rule, a pin, or the provider tier where the bank's own booking type
names a bill paid to a card (§3), is what places it.

`gift` is the other delta that *is* spending: **a cash gift is
spending, and it is visible as what it is.** A household gives money
away — a cash gift, an allowance, support for a relative — and the
bank books it as a plain transfer to a person. The vendored vocabulary
has no honest home for it: `GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES`
means buying gift items in a shop, `GOVERNMENT_AND_NON_PROFIT_DONATIONS`
means a non-profit, and left to itself the model files such a transfer
under `GENERAL_SERVICES_OTHER_GENERAL_SERVICES`, which is false —
nothing was bought and no service rendered. `internal_transfer` would
be false too, since the money left the household. So `gift` is a
primary in its own right, **included** in `spending_lines_base` by the
same construction as `card_spend` and shown as its
own line in every
category report. It is a delta, so the model may never emit it; and
no built-in rule places it either, because nothing in a transfer's
narrative says a person is family rather than a contractor or an
untracked account of the holder's own. A config rule or a pin (both
§3), carrying the holder's own knowledge, is what places it.

### Extensions

An EXTENSION is the third class: a value wealthdb adds in the vendored
SHAPE, a `PRIMARY_DETAIL` pair filed under an existing primary. It
fills a gap where the vendored vocabulary has no word for something a
household pays for often. The spending side has three.

`GENERAL_SERVICES_DIGITAL_SERVICES` (migration 0056): software and
online subscriptions, for which the taxonomy offers ELECTRONICS
(physical goods), ONLINE MARKETPLACES (retail) and INTERNET AND CABLE
(the connection), none of which is a password manager or a model
subscription.

`BANK_FEES_INVESTMENT_FEES` and
`GOVERNMENT_AND_NON_PROFIT_WITHHOLDING_TAX` (migration 0065) exist
because brokerage accounts are in scope (§1). Holding investments
costs money in two ways the vendored vocabulary cannot name. Both
arrive in volume, and together they are most of what a managed
account books.

Every vendored BANK_FEES value is a fee for BANKING: ATM fees,
foreign-transaction fees, insufficient funds, interest charges,
overdrafts, late payments, cash advances. A custodian's ADR depositary
charge, a pension platform's
quarterly fee and an investment manager's bill are fees for INVESTING,
and filing them under `OTHER_BANK_FEES` buries the cost of being
invested inside the cost of having an account. They sit under
BANK_FEES all the same — that is the primary for "what a financial
institution charged".

Withholding belongs beside TAX_PAYMENT and is not the same thing: a
tax payment is assessed and then paid, while withholding is deducted
before the money is ever received. A report that cannot tell them
apart cannot answer "what was paid in tax that was never seen", which
where a portfolio holds foreign dividend payers can be the larger
share.

It differs from a delta in the one way that matters: **the model MAY
emit an extension.** A delta is decided from structure a merchant name
cannot reveal — whose account the money reached, whether a card is
itemized — so the gauntlet refuses one. An extension is an ordinary
merchant judgment of exactly the kind a merchant name answers.

It goes under an existing primary rather than becoming one, which is
the opposite of the choice `gift` made. A delta earns its own primary
BECAUSE it is not a merchant category and must not fold into a
plausible-looking one; an extension is a merchant category, so it
belongs beside its siblings, rolls up with them, and — when the
vendored taxonomy eventually adds the value — is superseded by the
refreshed CSV as a clean diff instead of sitting beside it.

### Two validity predicates, and why

`canonical.ValidSpendDetailed` admits everything storable — the 82
vendored values, the extensions, *and* the thirteen deltas.
`canonical.ModelSpendDetailed` is the stricter sibling: it admits
what a model may emit — vendored and extension — and refuses only the
deltas.

The model tier validates against the stricter one. A model verdict is
keyed by MERCHANT and therefore applies to every transaction that
merchant ever produced, forever, across every account. An
`internal_transfer` in that position would silently and globally
remove a merchant from spending — the one verdict whose effect is
invisible in a report, because the rows simply stop appearing. The
others are milder but no more legitimate: every delta is decided
from structure a model cannot see (a matcher that watched both legs of
a movement; a rule that knows which accounts the product itself
tracks and which card legs it holds; a provider whose own booking type
names the movement; a pin the holder wrote) or from the absence of a
decision. `card_spend` and `gift` are the two a model
might be tempted toward, being in the base — but the first is decided
by the *absence* of a counter-leg, which is exactly what a
merchant-keyed verdict cannot know, and the second by who the
counterparty is to the holder, which the narrative does not say and
the fence (§5) keeps from the model in any case.

The predicate is derived from the table rather than restated as a list,
so a delta added to `canonical` is refused by the gauntlet without the
command changing. `spending.rules` and `spending.pins` validate against
the wider predicate, `ValidSpendDetailed`: both are the holder's own
local input, applied inside the pass and never shown to the model, so
the model's restriction has no reason to reach them.

### Reading the taxonomy

The vendored values shout in full caps and repeat their primary in the
detail; the deltas are lower-case, because one vocabulary is
Plaid's and the other is wealthdb's. Each row therefore carries what it
should READ as beside what it IS: `spend_categories.label` and
`.primary_label`. The derived set stamps both from
`canonical.SpendLabel` and `canonical.SpendPrimaryLabel`.
`FOOD_AND_DRINK_GROCERIES` reads "Groceries",
`GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE` reads "Other general
merchandise", `internal_transfer` reads "Internal transfer".

The rule is mechanical, so a value it reads wrongly is corrected by
hand in `canonical.spendLabelOverrides`, and the dimension carries the
correction. Six values carry one:

- `card_spend` reads **"Uncategorized card spend"**. The rule reads it
  "Card spend", which is true of every card purchase in the product.
  Among the merchant categories on a chart it would read as a KIND of
  spending, not as the placeholder defined above.
- `INCOME_OTHER` reads "Other income". The rule reads it "Other", which
  is the label of the `other` delta. The two are different things. A
  catch-all declines a row, while `other` is a verdict that takes the
  row out of the backlog.
- `INCOME_MILITARY` reads "Veterans benefits". The value names
  veterans' benefits. "Military" reads as military pay, which is
  salary.
- `BANK_FEES_CASH_ADVANCE` reads "Cash advance fees". "Cash advance"
  names the advance itself, which is borrowed money and not a fee.
- `INCOME_LONG_TERM_DISABILITY` reads "Long-term disability", and
  `INCOME_ENERGY_FEED_IN` reads "Energy feed-in". The rule cannot spell
  a hyphenated compound.

The label is presentation and nothing more. The value stays the join
key, the name a rule and a pin write, and what the model gauntlet
validates, so a taxonomy refresh still diffs against the vendored
spelling. The CLI's `category` column and the Metabase pickers render
the label. `category_id` and the Metabase models' `spend_*_id` columns
carry the value, for a caller that needs a key a rewording cannot
move.

---

## 3. The tiers and the precedence lattice

Six steps, called tiers, can give a line its category, and the
strongest one that answers wins. Four follow fixed rules, cost nothing
and run inside every `wealthdb load`:

- a pin, a correction written by hand for one transaction;
- the matcher, which finds the two halves of one movement, such as a
  move between two accounts;
- the rules;
- the provider, the bank's or card company's own category.

The fifth asks a language model about the merchant. It costs money and
runs only when `wealthdb categorize` is invoked. The sixth is a floor
under both: the kind of the transaction, such as a fee or a tax.

```
             transaction scope                       merchant scope
   ┌──────────────────────────────────────┐   ┌────────────────────────┐
   │ pin > matcher > rule > provider      │ > │ model                  │ > kind
   └──────────────────────────────────────┘   └────────────────────────┘
             spend_txn_enrichment                spend_merchant_categories
        (per source; derived, pins re-stamped)     (GLOBAL, paid for)
```

The **kind** floor (in `spend_txn_categories`)
comes last. It stands outside both stores and reads no verdict anyone
wrote. It takes the transaction's own kind, for a row nothing else
placed:

- `fee` is an investment fee, or a bank fee on a bank account or a
  card (below);
- `tax` is withholding;
- `interest` with a negative amount is an interest charge.

The sign is tested rather than assumed, because this macro is read at
transaction grain too, where credited interest reaches it and is
income. The floor exists because a
brokerage books rows no narrative explains — a security-level fee or tax
withheld at source, whose narrative is the SECURITY or, on some sources,
nothing at all. There is no payee in them for a rule to key on. But the
kind is not a guess: each adapter derives it from whatever evidence its
own source gives, which is where source-specific knowledge belongs, so
the floor reads that verdict rather than re-deriving it from prose.

A fee's floor reads its account as well. A bank account
books fees too — account maintenance, card and payment charges — and so
does a card: an annual, late or cash-advance fee. On an account that
holds no investments "investment fee" is simply wrong. So a fee on a card,
or on a `cash` account that belongs to no portfolio, floors to
`BANK_FEES_OTHER_BANK_FEES`. The kind alone cannot draw the line: the
cash side of an investment mandate is also `cash`, and its management fee
is exactly the investment fee the floor was built for — which is why,
on a `cash` account, membership in a portfolio decides. A fee whose
account gold does not hold keeps the investment floor.

The floor sits UNDER the model, and that ordering is the whole design. The
model files a "Foreign Transaction Fee" as the vendored
FOREIGN_TRANSACTION_FEES, finer than any floor; a floor written into
`spend_txn_enrichment` would beat the merchant store and quietly
coarsen every such row. Resolving it in the macro instead means it
applies only where the pass AND the model both declined — so `kind`,
like `model`, is a provenance that exists only at query time and is
never stored.

**Across scopes**, `spend_txn_categories()` resolves with
`COALESCE(transaction scope, merchant scope, kind floor)`: a
per-transaction verdict beats the merchant-wide one. The macro lives in
`derived/40_flows.sql`. Both
`spending_lines_base` and the transaction reports read that
macro, so the lattice has exactly one definition. The merchant store is
reached *through* the enrichment row's signature, which is why the pass
records a signature even for rows it cannot categorize. The same macro
publishes the merchant column, in three steps (§7):

1. a delta line shows its issuer label or nothing at all, whatever the
   store holds for its signature;
2. otherwise the store's name;
3. otherwise the line's own signature. Every line this lattice places
   above the model tier, and every line it places nowhere, has that
   instead of a store row.

**Within the transaction scope** the order is pin > matcher > rule >
provider, and it reads weakest-first:

- The **provider** is the weakest signal. It is a third party's
  opinion about a row, published without any knowledge of which other
  accounts the product tracks. Weakest in precedence, not in
  vocabulary: **the provider tier may place a delta** when the
  provider's own word names the movement rather than a merchant's line
  of business — a bank's `ATM WITHDRAWAL` is `cash_withdrawal`, an FX
  conversion between the holder's own currency accounts is
  `internal_transfer`, a `PAYMENT TO CARD` is `card_spend`. The
  no-deltas restriction (§2) is the model tier's alone: a provider
  verdict is per transaction, placed from the provider's structured
  filing of that row rather than from a merchant's name, and every
  tier above still overrules it.

  **A card issuer's catch-all is not a verdict.** Where the issuer's
  value translates only to a primary's own catch-all, its `OTHER` or
  `OTHER_*` value, the tier records what the issuer said and DECLINES
  the row. A catch-all carries no more than
  the primary already did, and claiming with one would pre-empt the
  model — the only tier that reads the merchant name, and the one that
  can do better: the issuer knew the row was "shopping", and the
  descriptor said Apple. Declining is not the same as the issuer
  saying nothing; both leave the row for a later tier, and
  `provider_spend_detailed` tells them apart (*The issuer's view,
  kept*, below). A bank's booking type is different. It says how the
  bank booked the entry, such as a fee of its own, and no later tier
  can know more about that row. So even its catch-all claims the row.
- A **rule** beats it because a rule encodes something structural that
  no issuer can know: that cash out of an ATM is unattributable, that a
  narrative naming a mortgage is debt service.
- The **matcher** beats those because it is not an inference at all:
  it has SEEN both legs of the movement. A provider that labels a card
  payment "Shopping" is simply wrong, and evidence outranks opinion.
  This is also what makes `card_spend` safe: the same card-bill
  narrative is `internal_transfer` via `matcher` when the card's own
  leg is in gold and `card_spend` via `rule` when it is not, and
  collecting the card flips the verdict on the next pass.
- A **pin** beats everything. It is the holder's own word about one
  transaction, written for exactly the row where every tier below has
  nothing to go on — or got it wrong.

`manual` is the provenance a pin lands with. The pass owns it exactly
as it owns the derived provenances (see *Pins* below).

### Pins

`spending.pins` names a CSV ledger of per-transaction corrections
(DESIGN.md §13.10 has the columns and the mechanics). It exists for the
row nothing else can classify: an FX roll settling as a bare
withdrawal has no descriptor for a rule and no counter-leg for the
matcher; a subscription booked as a plain debit looks exactly like a
large purchase. The only thing that identifies such a row is *which*
row it is, so a pin keys on the transaction's observable identity —
source, account, day, amount within a cent, currency — and applies to
**every** row matching it. Two identical rows on one day are
indistinguishable by design; that is a property of the data, not a
limitation the ledger could remove.

A pin may carry one more thing, and only cashflow reads it: an
optional `asset_class`, admitted beside `investment` alone, saying what
the capital went into. The cash flow statement's investing class is
otherwise the instrument's, and a bank payment order names none
(CASHFLOW.md §4). A config rule carries the same field on the same
terms.

A pin may set **any** valid value, vendored or delta — the same
vocabulary a config rule may place. Pins are the override surface: a
rule fires on every narrative its pattern matches, a pin names one
transaction and outranks everything, including a matcher pairing the
holder knows to be wrong.

The ledger is config, and the pass treats it as it treats
`spending.accounts`: re-stamped whole on every pass, after every other
tier. So a pin removed from the ledger is gone on the next pass, a
fresh-file `reload -a` needs no carry-across, and a pin whose row has
not loaded yet is *counted* as unmatched — on the pass result and on
its family's `load` summary line — rather than treated as an error.

Income has its own ledger, `income.pins`, with `income_detailed` in
place of `spend_detailed`. Everything above holds for it word for word; only
the vocabulary differs, and each ledger is validated against its own
(INCOME.md §3).

**A pin outside its family's population is written and never seen.**
The ledger keys on a TRANSACTION, and the overlay is keyed by
transaction alone — so a pin naming a row the family's population does
not admit (a `sell` pinned on the income side, a positive `interest`
pinned on the spending side) reaches the overlay, counts as matched,
and then reaches no base, no report and no dashboard, because every
read path joins the population first. Nothing is wrong and nothing is
orphaned; the verdict is simply invisible to the family that wrote it.
`wealthdb transactions` reads the resolution macro directly and is the
one surface that shows it, which is also how to tell this case from a
pin that matched nothing at all — the latter is counted as unmatched
and says so.

### The full re-assert

The deterministic pass runs after every load, over the whole history,
and re-derives every verdict it is capable of reaching. Three
properties a cheaper incremental pass would have to give up:

- **Late arrivals.** A provider's category can appear days after the
  row; a counter-leg loaded from a different source turns yesterday's
  apparent spending into today's own-account move. Only re-deriving
  both sides catches either.
- **Idempotence.** A full re-assert has no accumulated state to be
  wrong about, so a re-run after a crash or a partial load produces
  exactly what an unbroken run would have.
- **Evolution.** When a rule or the normalization changes, the whole
  history moves at once instead of leaving a stratum of rows enriched
  by whichever build first saw them.

The pass runs after the per-source loop, not per source: the
withdrawal that funds a card payment and the card payment itself
routinely arrive from two different sources, and neither leg is
recognizable as internal until both are in gold.

### The matcher

`internal/spending/matcher.go` calls gold's shared transfer-matching
core with spending's own settings: same-source pairing is **allowed**
(the commonest own-account move is cash account to card inside one
bank), **every** account in gold participates whatever its kind and
whether or not spending is scoped to it, and amounts and currencies
are **native**, converted only in the converted phase.

A leg's amount is its `net_amount`, which gold keeps to four places.
A coin's leg booked in the coin itself can be smaller than that. Its
`net_amount` then reads zero, so the matcher reads its quantity, kept
to eight places, instead. The dust keeps its size and its sign, and it
pairs like any other leg (the pool's `match_amount`). An override line
names it by that amount too.

**A coin pairs by the coin rule.** A leg moves a coin when its
instrument is its currency and that instrument is a coin: asset class
`crypto`, vehicle `physical`, the row's own where it states them, else
the instrument's. A coin leg's amount is a quantity of the coin, so a
cent and the absolute cap are no bound for it. Two coin
legs are one transfer when all of these hold:

- the receipt lies within 2 days of the withdrawal, in either order,
  as venues stamp the two ends at different times;
- the coin received is at most 0.1% more than the coin sent;
- the fee, sent less received, is at most the larger of 0.1% of the
  coin sent and 100 USD's worth, and always less than a quarter of the
  coin sent.

The USD price is the coin's own rate in `fx_daily` on the withdrawal's
day, the latest one at most 7 days old. A coin with no such rate may
lose 1% of what it sent. Among several candidates the smallest shortfall
wins, then the nearest day. So a small withdrawal never takes the
receipt of a larger one beside it. The same rule pairs a coin in
returns and in the lot engine (RETURNS-NOTES "Netting and closure",
[LOTS.md](LOTS.md) §3.4). Every other leg pairs on the window and the
tolerance below, as cash.

The core pairs in **seven phases**, each withdrawing the legs it claims
before the next one looks, in the order of what the evidence is worth:

1. **the override ledger** — the holder naming two rows as one movement;
2. **a shared reference** — the source stamping one transaction number
   on both halves (*The reference road*, below);
3. **a described counter leg** — the source writing, on one row, the
   currency and figure the other row holds (*The reference road*,
   below);
4. **a named counterparty** — one leg's narrative naming the other's
   account (*Named counterparties*, below);
5. **amounts** — the greedy banded pass, which is everything the data
   says when nothing has said it outright;
6. **a converted pair** — a named pair in two currencies the day's rate
   joins (*Named counterparties*, below);
7. **a reversal on one account** — a leg still unpaired and its own
   account's leg that reads as its reversal (below).

Phases 4 to 7 are windowed. `window_days` bounds all four, and
`tolerance_pct` bounds the named, amount and reversal phases. Two coin
legs take the coin rule's days and amounts instead. The
converted phase has its own band of 1%, and it needs a name: one leg's
narrative must name the other's account. The first three read what
the holder or the source said, so there is no band to draw around
them. In the named phase a name decides only between candidates that
amount and day already admit.

**Two legs of one account pair last, as a reversal.** A withdrawal
and a deposit of one amount on one account may be two movements: a
payment out and a transfer in. So every cross-account phase goes
first, and a leg with a partner on another account keeps it. A leg
still unpaired then pairs with an opposite leg on its own account,
within the window and the tolerance, when the two read as one movement
out and back: the same merchant signature on both, or a reversal's
wording on either (a refunded fee, a canceled or returned wire, a
`STORNO`). A payment out and a credit that merely share an account and
a size stay two rows. A reversal pair's legs read `internal_transfer`,
with their own account as the far account, so they leave income and
spending and the cash flow reads them as internal. With
`returns_transfer_matching` enabled, returns counts a reversal pair of
deposit and withdrawal legs as two flows at the accounts grain and nets
it above (DESIGN.md §5.8). A `match` line pairs what it names, and an
`unmatch` line keeps a leg out.

The kind set below excludes `purchase` and `refund`, so a card
purchase and its refund never reach the matcher at all. When a
withdrawal finds equally good partners on two other accounts, one at
its own source wins over another source's. Moves inside one
institution are the commoner kind.

### Named counterparties

A bank's narrative often names where the money went — "EXAMPLE
BROKERAGE MONEYLINK", "EXAMPLE BANK EXT TRNSFR", an exchange's
banking partner — while the receiving row is silent. When several
transfers of one round size cross the same accounts in a week, amount
and day cannot tell them apart, and a greedy pass hands each debit the
nearest credit: an earlier, silent debit takes the credit a later one
named, and both are stranded or crossed.

`spending.internal_transfer_matching.names` says which narratives name
which account: each entry is a `source`, optionally one `account` of
it, and a `match` regular expression. The expression is case-sensitive.
Start it with `(?i)` to ignore case. A pattern that matches the empty
string is refused. A leg whose narrative matches
names that account as its other side; a name for the leg's own source
or account is its own institution speaking and names nothing. Then:

- in the phases that match on amount, a leg that names an account
  pairs with nothing else, however well amount and day agree;
- pairs whose legs name each other are claimed first, then pairs one
  leg names, then everything else on amount alone;
- the named phases pair as many legs as they can — a debit takes its
  best free candidate, and one left with none moves an earlier debit to
  that debit's other candidate — so a run of identical transfers
  between two accounts leaves no leg stranded;
- a deposit dated on or after its withdrawal wins over an earlier one.
  A debit left holding an earlier deposit moves to its best candidate
  dated on or after its own day, when no other debit holds that one and
  its amount is no further off. No other pair moves, and the deposit
  it leaves goes back to the pool.

With no names configured the matcher pairs on amount and day alone.

**A named pair may cross currencies.** A move between two own accounts
in two currencies has two figures that differ by the rate, so the
amount pass, which partitions by currency, cannot reach it. The
converted phase can, after the amount pass. It pairs a debit and a
credit in two currencies when all of these hold:

- one leg's narrative names the other's account;
- they sit inside the window;
- the debit at its day's rate (`fx_daily`, direct pairs only) is the
  credit within 1%;
- each is the other's only such candidate.

The name is what makes it safe. A size and a day across a currency
pair are far more often a coincidence than a conversion, so the name
is required. Where no narrative names the pair, the override ledger's
`match` line is the declared pair (below).

Two further bounds close what those leave open, because amount and day
proximity alone are only ever a coincidence of size, never evidence
about what either row IS.

**A leg may demand a rail of its partner.** A card's record of being
paid — "payment thank you", "payment received thank you" — is
unmistakable: nothing but a payment TO that card produces the line. So
it demands that its partner be a card payment, and any other debit of
about the right size is refused. The demand is one-directional: the
bank-side half of the same movement often carries only the issuer's
name, the holder's own, or nothing, so a card payment demands nothing
of its partner and a leg that names no rail constrains nothing at all.
Without this the receipt pairs with whatever is nearest in amount — a
utility bill, a check, a payment to a person — and because a pair
removes BOTH legs, that debit is real spending that silently
disappears, in the one direction a chart cannot show.

**The tolerance is capped in absolute terms.** The percentage exists to
absorb a fee deducted in transit, and such a fee is FLAT: a fixed
charge per wire, not a share of the sum. Uncapped, half a percent of a
large transfer is tens of units — more than any real fee, and wide
enough to reach an unrelated credit. `DefaultTransferFeeCap` bounds it
so a genuine wire fee still pairs and a coincidence at that distance
does not.

### The override ledger

`spending.transfer_overrides` names a CSV file of decisions about
transfers that the data cannot settle. It works like the pins file,
and for the same reason. Each half of a movement, a leg, is named by
what a person reads off a statement: source, account, day, amount and
currency. It is never named by wealthdb's internal transaction id. The
columns are `verb`, `silver_source_id`, `account`,
`occurred_at`, `amount` and `currency` for the first leg, the same
names with a `_b` suffix for the second, and an optional `note`.
Columns are found by header name, and a column the format does not
know is refused, as in the pins. `account` is an
`account_external_id`; a nickname does not resolve here. An amount
names a leg within a cent. A coin's leg it names by the coin rule
instead: the two amounts have one sign, and the smaller is what a
transfer of the larger would deliver.

| verb | legs given | meaning |
|---|---|---|
| `unmatch` | both | those two may not pair with **each other**; each stays free to find its real partner |
| `unmatch` | first only | that leg is not half of a movement at all, whatever sits near it |
| `match` | both | assert the pair, ahead of the day window, the tolerance, the rail rules **and the currency partition** |
| `reimburse` | both | the leg with the positive amount repays the other, an outflow; it pairs no transfer (*Reimbursements*, below) |

`match` exists for the movement whose halves no window can reach: a
bank posting its side of an ACH days after the other side credited, or
a coin staked and returned weeks later with its reward.
Forced pairs are asserted first of all and withdrawn from the pool, so
a stated pair cannot lose either half to a nearer coincidence.

Because it asserts rather than infers, `match` also reaches **across
currencies**: the native-currency partition belongs to the amount pass
alone, and a stated pair never meets it. That is the correction surface
for a conversion whose source stamped no reference on either leg and
whose narrative names neither account.

The ledger binds **every** phase, a reference pair included. An
identity the bank asserted is the strongest evidence the data holds,
and it is still weaker than a person saying these two rows are not one
movement: the clerk stamped a number, the holder was there.

A rule that names no leg is **reported, not dropped** — the pass counts
it exactly as it counts an unmatched pin. An override is something a
person wrote down about a row they believe exists, so one that quietly
does nothing is the worst outcome available. A `match` line that names
both legs but pairs none is reported too. Its two legs read as one
direction, one of them is zero, or another line took one of them first.

One matcher reads the ledger, and returns reads the pairs it stores
(DESIGN.md §5.8). So a pair the ledger settles is settled the same way
in every report. A movement called internal in one report and external
in another is worse than either answer alone.

The kind set — `deposit`, `withdrawal`, `card_payment`, `transfer_in`,
`transfer_out` — is the one narrowing that stays. Those are the kinds
that mean "cash moved into or out of an account" *and* carry a pinned
canonical sign, so every leg can be oriented as debit or credit. The
catch-alls (`journal`, `other`) and the unsigned kinds (the `fx`
family, `corporate_action`) carry whatever sign the source supplied;
`contribution` and `distribution` are both booked from the funding
account's own perspective, so neither can ever be the receiving half
of a movement out of it. Widening the set buys false pairs, and a
false pair does not read as a wrong category — it deletes a real
spending line.

### Reimbursements

A repayment is an inflow whose income category is `reimbursement`: an
expense claim settled, a merchant's credit, a utility's refund. Income
leaves it out. Spending nets it against the outflow it answers, as a
refund in that outflow's category. The first road that answers links
it:

1. a `reimburse` line in the override ledger names the repayment and
   its outflow. Each leg must describe exactly one transaction. The
   outflow must be a line spending counts, and the repayment must
   already read `reimbursement`. A line that fails a test is counted
   as naming none, not applied;
2. the latest spending line on or before the repayment, at most 365
   days earlier, in its currency, of at least its amount, whose
   merchant signature is the repayment's payer signature;
3. the merchant store's category for that signature.

Roads 1 and 2 link only to a line spending counts, so a repayment never
nets against an own-account move or an investment. A repayment joins
the spending base only on an account spending is scoped to.

A repayment no road links stays out of both bases, and the load counts
it. A `reimburse` line is the remedy. The second and third roads are
read at query time, so a verdict the model places later links too. The
cash flow statement draws a linked repayment on the outflow's side
([CASHFLOW.md](CASHFLOW.md) §4). An insurance payout is income, not a
repayment ([INCOME.md](INCOME.md) §2).

The matcher skips a `reimburse` line.

### The reference road

**The amount pass cannot join a currency conversion.** It partitions
candidates by native currency. Matching amounts converted to a display
currency would make one movement pair differently per output currency,
and a report's display currency must not change what counts as
spending. A conversion's two legs carry different figures by
definition. So no same-currency amount test can pair them. The
converted phase pairs such legs at their own direct rate on the day,
and only where a narrative names the pair (*Named counterparties*).
Every other conversion needs a road below.

A **shared reference is not an amount test.** Where a bank stamps one
transaction number on both halves of a move between two accounts of
one relationship, it is asserting that the two rows are one movement,
and an identity is currency-blind. The matcher's second phase pairs on
that, spending neither the tolerance nor the window.

The reference travels as `payload.$.bank_ref`, one key whichever feed
wrote the row, filled by each adapter from whatever its own feed calls
its reference. A generic reader decoding one source's id composition
would be the wrong layer and would mis-fire on the next source whose
ids merely looked similar.

What makes it safe is **uniqueness, tested twice**:

- in SQL, over the whole of `transactions` and scoped to one silver
  source: a reference carried by any number of rows other than two is
  not offered at all. That census deliberately spans rows the matcher
  pool cannot see — a fee booked under the reference of the payment it
  belongs to, an FX leg, any unsigned kind — because those are exactly
  the cases a pool-level census is blind to;
- in the matcher, over the legs actually offered: the reference must
  name exactly one debit and one credit, on **different accounts** of
  the **same source**, neither amount zero, within a staleness bound of
  a quarter. One account's two rows under one reference are the bank's
  own bookkeeping, not money crossing between accounts; two banks can
  mint the same string, so a cross-source pair would be a coincidence
  wearing the clothes of a fact; and a "pair" resolving across a span
  no settlement takes is a reference space that has wrapped.

Anything that fails a test pairs **nothing** rather than its best
guess, and falls through to the amount pass.
Refusing costs a match; guessing costs a real spending line, because a
false pair withdraws both legs.

The load says how much traffic the road carried, and how many
references it had to refuse — a road whose traffic nobody can see is a
road nobody can tell has stopped carrying any. The references live in
the payload, so a source loaded before the adapter that stamps them
carries none until a `reload`, and a count of zero where pairs are
expected is what says so.

#### When the source describes the other leg instead

A reference is READ. A **description** — "this became CCY 1 234.56" —
must be MATCHED against a row that answers to it, and two conversions
of that size on one day would answer equally. It is the weakest of the
three joins the matcher asserts on, and it is guarded hardest: the
described leg must be the **only** leg answering and the **only** leg
so described, on the same day, on another account of the same source.
Anything else pairs nothing.

It earns its place because it reaches what neither sibling can. A bank
converting between two of the holder's own accounts may stamp no
shared reference at all — a statement reconstructed from a printed
page carries none — while the two figures differ by the rate, so the
amount pass is blind to it too. The sentence in the narrative is then
the only link the two rows have.

**What is still out of reach:** a movement whose rows carry no shared
reference, no described counter leg and no configured name. Also out
of reach is a movement whose description more than one row answers. A
`match` line in the override ledger pairs either. A chain — a
same-currency transfer into an account followed by a conversion out of
it — is the shape that produces the second: three rows then carry the
described figure and none can be told from the others. Those stay
one-legged and are left to the rule tier, and `wealthdb categorize`
surfaces them as *cross-currency near-pairs* rather than pretending to
fix them.

That residue has a sharp edge once a card IS collected. A card ledger
mints its own ids, so the bank-side payment order and the card's record
of being settled share no number and no reference can join them. A card
billed in one currency and settled from an account in another therefore
leaves both legs one-legged, unless a configured name joins them in the
converted phase (*Named counterparties*). Then its purchases are
itemized *and* its bill stays in the base as `card_spend` — the same
spending, counted twice. The card rule is not narrowed to prevent it:
the alternative, suppressing `card_spend` wherever the source holds any
card account, would delete a genuine bill for a card that is not
collected, and an over-count is visible in a
report where an under-count is not. The near-pair canary is what makes
the shape findable; a pin or a config rule is what fixes a deployment's
own.

### The rule tier

The built-in rules are evaluated in order, first match wins. They are
**engine constants, not user configuration**: each exists because a
whole class of rows is structurally mis-read without it, and the right
answer follows from what the product already knows about its own
accounts rather than from anyone's preference.

The rule names below are labels for this table, not identifiers in the
code.

| rule | verdict | why |
|---|---|---|
| `card_payment` | `card_spend` | A card bill with no counter-leg in gold is a bill for a card wealthdb does not itemize — a card no collector exists for, or the deep era, where a card payment is dated before the card's own ledger begins — and the bill is the only trace of that spending. So it is kept in the base as generic card spend, not deleted as an own-account move; a bill whose card *is* in gold never reaches this verdict, because the matcher outranks it. Matched on card-payment phrases and an issuer table, never on a store card that names its merchant, and refused outright on a row the `atm` rule matches — cash taken at a machine carries the same masked card number — or a row the provider filed under another value. A match on a named issuer's descriptor also LABELS the bill with that issuer, which is what the line carries as its merchant (§7). |
| `atm` | `cash_withdrawal` | The money is gone, but *what it bought* has no record anywhere. Stands down on a row the provider filed as a bank fee or as a payment on a debt, since the fee for taking cash and the repayment of a cash advance are booked in the same words as the cash. |
| `mortgage` | `mortgage_transfer` | A mortgage installment is debt service; counting it as spend would double-count against the liability it reduces. It matches a NARRATIVE, so it fires whether or not the lender is tracked, and the value reaches the cash flow statement's `financing · Mortgage` with or without a far account. A payment the matcher pairs with a mortgage gold holds is an own-account move instead. The rule places the payment whole. Only the principal share is an own-account move, and the cash flow statement derives the interest/principal split from the mortgage balance ([CASHFLOW.md](CASHFLOW.md) §5); a rule sees one row's text and never a balance. |
| `investment_fee` | `BANK_FEES_INVESTMENT_FEES` | A custodian's per-security pass-through, such as an ADR depositary charge, booked once per security per period. The narrative names the security and never a payee, so nothing else can reach it. It is a cost of INVESTING rather than of banking, which is what the extension exists to say. Stands down where the provider named a specific bank fee, as every fee rule does. |
| `wire_fee` | `BANK_FEES_OTHER_BANK_FEES` | Sits on the same statements as the pass-through above and is deliberately not one: paying to move money is a banking service, and filing it as an investment fee would overstate what holding the assets costs. Not the wire itself, which no rule places — that is the matcher's to pair or nobody's to guess. |
| `withholding` | `GOVERNMENT_AND_NON_PROFIT_WITHHOLDING_TAX` | Tax deducted at source on foreign dividend income. The gross dividend is booked as income, so leaving the withholding out would report the gross as though it were net. |
| `management_fee` | `BANK_FEES_INVESTMENT_FEES` | The fee an account pays for being managed. It is levied on the account where the pass-through is levied on the security, but both are the cost of holding the assets, which is why they share one value. |

Rules run against three texts, each on its own: the merchant
**signature**, and the raw `counterparty` and `description` it was
built from. All three go through the same fold, so a rule sees
upper-case, punctuation-free tokens and does not restate a narrative's
spelling variants; each field is tested whole, so a phrase never
straddles the join between two of them, and rule order outranks field
order. The raw fields are read because the signature is not always
where the creditor is: the UBS adapter's counterparty is silver's
promoted first narrative segment, which on a PDF-era transfer is the
bank's own name while `C/O UBS CARD CENTER` sits in the description,
and a description can run past the signature's cap.

One rule declines rather than fires. Cash taken at a machine is booked
against the card that opened the drawer, so its counterparty is the
masked card number the card-payment rule reads as a bill — and the
card rule leads the table, which would file cash out of an ATM as
spend on a card, inflating the `card_spend` placeholder and emptying
the `cash_withdrawal` line. It stays wrong even once the card is
collected, because a withdrawal is not on the card statement either.
So the card rule refuses any row the `atm` rule's own patterns match,
and the row goes to whichever tier can place it: the `atm` rule, where
the narrative names the machine, or the provider tier, where only the
bank's booking type does.

The card rule also stands down where the provider filed the row under
another value, whether the provider tier claims it or only records it.
AUTOPAY, EPAY and "AUTOMATIC PAYMENT" say how a bill was paid. They do
not say to whom. A lender or a utility is paid that way as often as a
card. A provider that filed the row as a loan installment or a utility
bill has said to whom, and its verdict stands. A filing under a
catch-all is recorded and declined, so the row goes on to the model,
which reads the merchant name. The rules after the card rule still read
the row, so a mortgage narrative still meets the mortgage rule. Where
the provider filed the row as a card bill, or filed nothing the
vocabulary translates, the card rule fires.

The `atm` rule stands down where the provider filed the row as
something other than cash taken out:

- as a bank fee: any value under `BANK_FEES`, claimed or only recorded;
- as a payment on a debt: `card_spend`, `debt_repayment` or
  `mortgage_transfer`.

The fee for taking cash is booked in the words the rule reads. A card's
cash-advance fee says CASH ADVANCE, and a foreign machine's charge says
ATM. The repayment of a cash advance says CASH ADVANCE too. The patterns
cannot tell these rows from the cash, and the filing can. A filing
outside those values leaves the rule in force, a catch-all included: a
withdrawal filed under an unrelated value says nothing about cash. The
card rule's refusal reads the `atm` rule's patterns alone, so a row the
`atm` rule stands down for is still no card bill.

A row the `atm` rule stands down for goes on like a row it never
matched:

- The rules after it and the config rules still read it.
- The fee rules stand down where the provider named the fee: any
  `BANK_FEES` value except the catch-all and
  `BANK_FEES_INVESTMENT_FEES`. "FEE CHARGED" also ends a bank's own fee
  narratives, and a provider that named the fee knows which one it was.
- A filing the provider tier claims is then its verdict. A row filed
  `BANK_FEES_CASH_ADVANCE` or `BANK_FEES_ATM_FEES` stays that fee.
- A catch-all that a categorical vocabulary only records claims
  nothing. That row resolves to the model's verdict for its signature,
  or else to the kind floor.

One case is lost: an issuer that files the cash itself under its fee
bucket. That row does not read as `cash_withdrawal`, and a pin restores it.

These refusals are the only things a built-in reads the
**provider's filing** for. It may never place a verdict from it — that
would be the provider tier wearing this tier's provenance and
outranking it — but declining a row on it is the opposite move: it
hands the row down to the tier that owns the filing.

The description is read up to its **memo separator** only (§4). What
follows it is the payer's own words, not the bank's narrative, and a
built-in that matched on them would place a delta from the payer's
vocabulary — `Hypothekarzins` typed on a wire to a lender the product
does not track, `Bancomat` on a payment to a shop — with this tier's
provenance and, for `mortgage_transfer`, by taking the row out of the
base: the failure that is invisible in a report. **Built-in rules read
the narrative only; config rules read narrative and memo** (below).

The card-payment rule's issuer table (`cardIssuers` in
`internal/spending/rules.go`) is a list of ISSUERS. Each entry holds the
phrases a deposit-account export prints on a bill paid to that issuer,
one per statement format. Some examples, with digits masked:

- `PAYMENT TO CHASE CARD ENDING IN ####` and `CHASE CREDIT CRD AUTOPAY`;
- `AMERICAN EXPRESS ACH PMT` and `AMERICAN EXPRESS CREDIT CARD`;
- `CITI CARD ONLINE PAYMENT ####`, `CITI AUTOPAY PAYMENT ####` and
  `CITI CREDIT CARD PAYMENT`;
- `UBS SWITZERLAND AG;C/O UBS CARD CENTER`, the Swiss direct-debit
  shapes `…; UBS CARD CENTER; CREDIT CARD STATEMENT …` and
  `…; CARD PAYMENT …`, and `VIS1W`, the objection code the card center
  prints on its own direct debit.

A masked card number as the whole counterparty is a card top-up. Two
masking conventions occur:

- the spaced `XXXX XXXX XXXX ####`;
- the one-token `####XXXXXXXX####`: the first and last four digits
  kept, the middle eight masked, often followed by a date fragment.

The two masked forms name no issuer. They say a row is a card bill and
nothing about whose card it is, so they place the verdict and label
nothing.

Each descriptor is a whole-word phrase matched *anywhere* in the
signature or in either narrative field. So the mandate notice a direct
debit puts before the creditor
(`DIRECT DEBIT; <CODE> OBJECTION TO <BANK>; WITHIN 30 DAYS;`, §4)
makes no difference, whether or not the normalizer stripped it. The
one-token mask is the exception. Its digits differ per card, so it is
matched as a token *shape* rather than a phrase. The shape is narrow:
exactly four digits, eight `X` and four digits, so a plain 16-digit
number does not match.

The table holds **issuers only**. A store card that names its merchant,
such as a fuel card or a retailer's own card, is that merchant's spend.
It belongs in that merchant's category, which the model or a config
rule places. A retailer in the table would re-file its purchases as
generic card spend, which is the information the placeholder exists to
keep. It would also put a retailer's name in the merchant column of a
line that is not its purchases.

The name in each entry is what a bill matched by it is **labeled**
with, and the label is the merchant column of the `card_spend` line
(§7). It is the rule's own output, carried out of the tier beside the
category and stored on the enrichment row. No other tier writes one. A
tier that overrules the card rule clears it with the verdict it
replaces, so the label never outlives the bill it describes.

Phrases in every built-in rule match whole tokens, never substrings, so
`SCORECARD PAYMENTS` does not carry the phrase `CARD PAYMENT`.

#### Config-supplied rules

`spending.rules` holds rules written in the config. It is the one input
to the rule tier that is not built into wealthdb. Each entry has these
fields:

- `match`, a regular expression, compiled case-insensitively;
- `category`, the `spend_detailed` value a match places, with
  provenance `rule`;
- `scope`, optional, below;
- `far`, optional, below;
- `asset_class`, optional, on the same terms as on a pin (*Pins*
  above).

`match` is tested against three fields of a row, each on its own:

- `counterparty`;
- `description`, whole, memo included, so a rule may key on what the
  payer wrote a payment was for;
- **`provider_category`, the issuer's own filing of the row.**

That third field is how a rule reaches a class of merchant the
descriptor never names, such as a membership or a trade. It makes the
issuer an input to the engine's classification rather than a tier that outranks
it. The key is named `rules` because the entries are rules in the same
tier as the built-ins, with the same provenance.

**Scoping a rule.** `scope` narrows where and when a rule may fire. Its
fields are `source` (a silver_source_id), `portfolio`, `account`, and
the inclusive date range `from` / `to` (`YYYY-MM-DD`, compared against
the row's own day). Every field is optional, and an omitted one does
not constrain. A rule with no scope matches everywhere.

It exists because a pattern specific enough for one booking is rarely
specific enough for the whole future. A pattern such as
`^\s*settlement\s*$` can read one booking exactly right, and is a
liability the day another bank writes "Settlement" on something else.
Scoped to the account and the month, it stays surgical: a later row
that merely reads the same falls through to be asked about rather than
inheriting last year's answer. Prefer the narrowest scope that still
admits what the rule is FOR. A self-describing phrase wants the account
but not a date, because a later row on that account with the same phrase
means the same thing. A generic word wants both.

An inverted range is a config error rather than a rule that silently
never fires — a scope that can admit nothing is a typo every time.

**Naming the far side.** A rule placing `internal_transfer` may carry
`far`, the id of a `declared_accounts` entry: the holder's own account
at an institution the product does not collect, declared with the
kind and wrapper it would carry if it were. The row's link in
`transfer_links` then names the declaration. The cash flow statement
places the move by that wrapper instead of drawing it as a move to a
destination nothing identifies (CASHFLOW.md §4). `far` is refused
beside any other category, because only an own-account move has a far
side. It is also refused where it names no declaration.

Config rules exist for three populations neither the matcher nor the
model can ever reach. One is own-money movement whose receiving side is booked
nowhere in gold: a wire to the holder's own account at a bank the
product does not track, money sent to a family member's account
elsewhere, a transfer to a crypto exchange the holder also tracks. The
receiving side never arrives, so the outgoing leg is one-legged
forever — and one-legged outgoing legs are indistinguishable from
spending. The second is capital deployed to a destination the product
does not track — a subscription the bank books as a plain withdrawal —
which is `investment` by the policy in §2. The third is **consumption
paid by wire**: a lawyer, a contractor, a tax office. For a European
household most genuine spending off the card moves this way, and where
the narrative is person- or IBAN-shaped the fence (§5) keeps it from
the model — correctly, and by design; a creditor named with nothing
but a postal address is the model's to place. In all three the only thing
that identifies the row is text in the narrative, and that text is
personal: a name, an IBAN, a fund's or an exchange's legal entity, a
payee's.

So the knob is **deployment-specific by nature**. It holds the
account holder's own name, own account numbers at untracked
institutions, own exchange counterparties, the funds subscribed to and
the recurring wire payees. It lives in a deployment's config, never in
the repository.

The category may be **any** valid `spend_detailed` value, vendored or
delta (`canonical.ValidSpendDetailed`), in the taxonomy's own
case-sensitive spelling. A consumption category is allowed on
purpose: a rule is the holder's own local input, which the model never
sees, so the no-deltas restriction — which guards what the *model*
may say (§2) — does not apply to it. A recurring fenced counterparty,
a lawyer or a contractor or a tax office paid by wire, is kept from
the model by design and would otherwise be classifiable by nothing but
a per-transaction pin, one row at a time; a rule is the instrument for
a counterparty that recurs. `ModelSpendDetailed` still gates what
the model may say. A merchant the model can see and has mis-placed
still belongs in the merchant store, where the verdict is per-merchant
and visible; a single row belongs in the pins.

A config rule is consulted after the built-ins, so an ATM
withdrawal that happens to carry the holder's name is still
`cash_withdrawal`. The exception is a row the `atm` rule stands down
for, which the config rules do read. The matcher outranks a config
rule as it outranks every rule: a withdrawal whose counter-leg *is* in gold is
`internal_transfer` via `matcher`, rule or no rule. Among the config
rules the first written wins.

Rules are compiled at config load, with `(?i)` prepended. An invalid
pattern fails the load with an error naming the entry's index and
text; so does one that matches the empty string (`""`, `.*`, `^`),
which would fire on every row and re-label the whole population; so
does a category string the taxonomy does not know, a known value in
the wrong case included. An empty or absent list is the default and
changes nothing.

Config rules read the raw narrative as the built-ins do, each field on
its own — an IBAN or a legal entity may fall past the signature's
64-character cap, and a pattern anchored to one field must not
straddle the join — but never the signature: a regex is the holder's
own spelling, written against what the bank printed. Unlike the
built-ins they read the description's memo as well: what the payer
typed on an order is the holder's own input about the holder's own
rows, and a deployment rule is the right place to act on it.

### The provider tier

Providers already file the rows they publish. The filing is carried
into gold verbatim as `transactions.provider_category`: a card issuer's
spend category, or a bank's booking type. The translation maps are per
**product** rather than per source, because the vocabulary belongs to
the provider's product (`providerVocabularies` in
`internal/spending/providermap.go`; each kind's tables in
`vocab_<kind>.go`):

- a map's key is a silver kind, optionally narrowed to one account kind
  (`ubs/card` before `ubs`);
- an account kind with no entry of its own inherits the source's map;
- lookups fold case and surrounding space, so one entry covers every
  era's spelling of a value.

UBS needs the narrowing. It files a bank account's rows by booking type
and a card's by merchant category. The two shapes disagree about what
an unmapped value *means*, so they are two vocabularies, one
categorical and one not.

The shape of a vocabulary decides what a value the map does not
translate *means*:

- A **categorical** vocabulary files every row under one of its
  categories rather than naming a payment rail. Examples are a card
  issuer's (`chase`, `amex`, `ubs/card`), a bank's own category list
  (`raiffeisen_at`) and Plaid's category taxonomy (`plaid`). **The
  unmapped case is the load-bearing one.** The map is the vocabulary
  this build translates, which is narrower than what a provider can
  publish. A value it does not hold is one nobody reviewed. It falls
  through to the model tier and is *counted* as drift, never guessed
  into a plausible neighbor. A wrong category is invisible in a
  report, while an uncategorized row shows as backlog and an
  unmapped-value count shows as drift. `wealthdb categorize` prints
  those counts, and `load` prints the pass's.

  The exceptions are the values the vocabulary lists as
  `untranslatable` beside the translations:

  - the provider's own residual bucket, its literal "Other";
  - any value that names a money MOVEMENT rather than a line of
    business, such as a card issuer's catch-all for card rows that
    transferred money instead of buying something.

  Both are reviewed, so a miss on either is not drift. Both stay
  untranslated on purpose: a row the provider could not place, or
  placed under a movement, is the row the model tier exists for.
  Translating one would lose the row to a bucket. Counting it would
  inflate the drift signal with a value there is nothing to review.
- A **booking-type** vocabulary (`ubs`) names how each entry was
  booked, in whichever spelling the era used: the statement PDF's
  `E-BANKING PAYMENT ORDER`, the MT940 feed's `NTRF`, the web
  export's `e-banking payment order`. Most values name a payment rail,
  and a rail says nothing about what the money bought. So only the
  types whose meaning is the movement itself translate:

  - the bank's fee and charge types to `BANK_FEES_*`;
  - ATM and Bancomat withdrawals to `cash_withdrawal`;
  - FX conversions between the holder's own currency accounts to
    `internal_transfer`, without a far account;
  - a bill paid to a card to `card_spend`.

  A value the map does not hold is the normal case, not drift. The row
  falls through exactly as an unmapped category does, and nothing is
  counted. The shape is a flag on the map (`categorical`), so a bank's
  payment orders can never drown the canary a card issuer's drift is
  meant to trip.
- An **invented** vocabulary is not categorical either. The demo source
  `synthetic` writes the taxonomy's own values, and the practice bank
  `practice` writes a category list of its own. Their data is invented,
  so each value is the verdict on its row. A value the map does not
  hold is not drift: it is not a provider's vocabulary moving.

The UBS **card** vocabulary is the categorical one: ISO 18245 merchant
category descriptions in UBS's own spelling, typos and airline names
included, written as UBS prints them rather than corrected. One value is
deliberately left untranslated — the bank's own catch-all for a card row
that moved money rather than bought something (a mobile-payment
transfer, a card top-up). It names no line of business, so a translation
would file person-to-person transfers as shopping; leaving it unmapped
sends the row to the model, which sees the descriptor.

The FX entries cover every UBS spelling, but they place almost nothing.
An FX booking reaches gold as an `fx` kind, and the enrichment
population excludes that kind (§1). So the kind, not the tier, keeps
those rows out of spending. The one exception is an MT940 `NFEX`
reversal, which the adapter leaves as a deposit or a withdrawal.
[adapters/ubs.md](adapters/ubs.md) §6 has how the adapter kinds them.

The UBS web export puts the payer's own message ahead of the booking
type in the column the adapter reads (`THANKS; e-banking payment
order`); the adapter splits it off, so the provider tier sees the
booking type alone and the message travels as the row's memo, which
gold stores at the end of the description behind the memo separator
(§4, [adapters/ubs.md](adapters/ubs.md) §7).

### The issuer's view, kept

`transactions.provider_category` holds what the issuer called a row,
verbatim. `spend_txn_enrichment.provider_spend_detailed` holds what the
provider vocabulary translates that string to (migration 0057), and
`spend_txn_categories()` publishes it beside the engine's own verdict together
with the primary it rolls up to.

It is a record, never the engine's verdict. It is written for every row
the vocabulary translates — whether or not the tier went on to claim
the row, and whether or not a tier above overruled it — so the
disagreement between the issuer and the engine is a reportable number instead
of a silent overwrite. Three values, three meanings:

| `provider_spend_detailed` | the issuer |
| --- | --- |
| a specific value | filed the row under a real line of business |
| a catch-all (`*_OTHER` or `*_OTHER_*`) | filed the row, but said no more than the primary |
| NULL | published nothing this build translates |

The last two must never be collapsed. A mapped catch-all is a real if
uninformative opinion; NULL is no opinion at all, and the distinction
is exactly what the decline rule turns on.

Reports show the engine's verdict by default and the issuer's on request.
Nothing sums across the two. They often disagree, which is the reason
both are kept.

A rule may also MATCH on `provider_category` (*The rule tier*, above), which
is what makes the issuer an input to the engine's own classification rather
than a tier that outranks it.

---

## 4. Merchant signatures

A merchant prints its name a little differently on each statement
line: a store number, a reference, a city. wealthdb reduces the text of
each line to a short key, the merchant signature. Every visit to one
merchant then shares one key, and is categorized once.
`spending.Normalize` builds the key. Each field goes through these
steps:

1. fold to upper-case ASCII, Latin-1 accents included, because the
   same merchant is spelled with and without them depending on the
   export;
2. collapse every non-alphanumeric run to a space;
3. strip leading direct-debit mandate boilerplate (below);
4. drop a leading payment-processor token (`SQ`, `TST`);
5. drop reference-number-shaped tokens: four or more digits and
   nothing else;
6. drop every phone-shaped run of what is left (below);
7. cap the result at 64 characters, on a whole-token boundary.

A **phone-shaped run** is two or more consecutive all-digit tokens with
six digits or more between them, at least one group of three digits or
more. That is a phone number as a statement spaces it, with or without
its country code, even once a four-digit group has gone to the
reference test. These stay:

- a single digit group between words, such as a house number or a
  numbered chain;
- a house number in front of a postcode, which is a lone group once
  the postcode is gone;
- a run under six digits: two house numbers, `24/7`, a day and month
  once the year is gone, a time, a price in francs and cents;
- a run of pairs with no group of three: a date with a two-digit year,
  a day and month with a time behind them, three house numbers, and,
  on purpose, a number written as five pairs.

A narrative is also read for its **head**: the segment that names the
payee. A statement narrative is written in segments: the payee, the
street, the country and town, then what the payment was for. An MT940
`:86:` narrative leads with the structured-field tag the payee was
written into (`Z44?`: a letter, two digits, a question mark). The head
is the narrative less that tag and less everything from the first `;`.
Neither dropped part is the merchant:

- the tag names the field slot and differs across bookings of one
  merchant;
- the address is spelled differently across bookings too, such as a
  town in full or abbreviated, or a postcode before the name or after
  it.

Left in, either gives one merchant a separate signature per spelling,
and an address trailing a name reads to a model as part of it. Only the
KEY is trimmed. The fence that decides whether a signature may be sent
anywhere reads the whole narrative (`RowTransferShaped`), so no rail
written in a later segment slips through.

Both fields are reduced, and the signature is chosen on the reduced
forms. The first case that applies wins:

1. **The counterparty is, whole, an e-bill rail marker** (`EBILL-RECHNUNG`,
   `EBILL INVOICE` or `E-BILL`, hyphen or space, any case). The
   signature is the creditor from the description's segments after the
   marker, less the payment order's boilerplate (below). The marker
   names the rail the bill came in on, never the creditor. It has words
   in it, so no later step would refuse it.
2. **The description reduces to nothing.** The counterparty, whatever
   it holds. A bare code is kept over an empty signature, which would
   drop the row out of every store.
3. **The counterparty holds no word** (`hasWord`). If a field tag
   led the narrative, the head when it carries a word, and no signature
   at all when the tag is all there is. Otherwise the description whole.
   The tag is what says the first segment is the payee. An untagged
   narrative leads with the booking type as often as with a payee
   (`Direct debit; <merchant>; <what for>`), and trimming that to its
   first segment would file every direct debit under one key.
4. **The head begins with the counterparty's tokens and carries more.**
   The counterparty is then a truncation, and the rest of the segment
   tells one creditor from another, so the head wins. The exception is
   a phone-shaped run right after the counterparty's tokens. A name with
   its number behind it is the whole name, so
   `<counterparty>; <phone>; <more>` keys on the counterparty alone.
   This is the person-to-person contact line: the payee, the number and
   the rail's reference. It keys the same whether the number sits in the
   description alone or in both fields. Only the spaced form is a run: a
   number printed unbroken is gone to the reference test before this
   case is read.
5. **Otherwise the counterparty.** It is the merchant field proper, and
   adapters are bound not to reformat it.

Cases 3 and 4 exist because an adapter's counterparty can be silver's
promotion of the narrative's first segment. That segment can be nothing
but the bank's own notice (`CRD1W OBJECTION TO UBS`) while the creditor
sits in the description. What the head trim leaves behind is not lost:
the rule tier reads the raw narrative. So a card bill written
`UBS SWITZERLAND AG;C/O UBS CARD CENTER` keys on the payee and is still
placed by the card rule.

The description is read only up to its **memo separator**
(`canonical.DescriptionMemoSeparator`, a spaced em dash). Some sources
carry the payer's own free text about a row, such as the message typed
on a UBS e-banking order. The adapter emits it apart, as the change's
`Memo`. The gold writer stores it *after* everything the bank wrote
(`canonical.JoinDescriptionMemo`). Every adapter's rows enter gold
through that one writer, so the separator has exactly one meaning
there.

The writer folds every shape in the narrative that a split would read
as a separator:

- the separator itself, wherever it occurs, two adjacent ones
  included;
- a bare separator at the start or the end of the narrative;
- a narrative that is nothing but the dash.

So a narrative that happens to print a spaced em dash is never read
back as carrying a memo. The split (`canonical.SplitDescriptionMemo`)
tests the memo-only prefix first. A description with no narrative is
therefore memo whole, even when the payer's own words carry the
separator.

What follows the separator is the payer's words, not the payee's
identity:

- it is shown wherever the description is shown;
- a config rule can key on it (what a payment was for);
- it never enters the signature;
- it never fires a built-in rule (§3);
- `categorize` cuts it from a descriptor before the narrative stands in
  for a missing counterparty (§5).

On the UBS caption shape the description is the field the signature is
built from. Without the cut, every message would be its own merchant.

Two boilerplate steps rewrite a narrative rather than fold it.

**The direct-debit mandate notice.** A Swiss direct debit (LSV) arrives
with the mandate notice *before* the creditor:
`DIRECT DEBIT; CRD1W OBJECTION TO UBS; WITHIN 30 DAYS; EXAMPLE CREDITOR AG; …`
(synthetic values, exact structure). Keyed on its leading tokens, every
such row would fold to the notice. That is one fake merchant covering
every creditor on the rail, for the model to name and file as one. The
notice is the bank's format, not the holder's data, so it comes off
before the signature is built, and the signature starts at the
creditor. The match is narrow, and only at the head of the narrative:

1. the `DIRECT DEBIT` marker, optional, because the web adapter carries
   it as a booking type;
2. `<CODE> OBJECTION TO <BANK>`, required, one token each: the notice's
   fingerprint;
3. `WITHIN <N> DAYS`, optional.

A narrative with the words but not the shape is untouched. When the
notice is all there was, the mandate code is kept as the signature. It
is the creditor's LSV identity, and being a code it is refused at
candidacy by `Uninformative` rather than becoming an empty signature.
That is every direct debit on the UBS adapter, whose counterparty is
the promoted first segment and holds only the notice. Case 3 of the
precedence above reaches the creditor there, from the description.

**The e-bill rail marker.** The precedence alone cannot reach this one.
In the statement era the bank prints the rail marker as the *first*
narrative segment and the creditor second. The adapter promotes the
marker into the counterparty and composes the description as
`PAYNET ORDER; EBILL-RECHNUNG; EXAMPLE TELECOM AG; CH EXAMPLETOWN 9999; QRR; 0000…; 1 times E-Banking domestic`
(synthetic values, exact structure). The marker has words in it and is
no prefix of the description. Keyed on the counterparty, every e-bill
would share one signature per spelling of the marker, and all their
creditors would share one verdict.

So when the counterparty is the marker, the signature is built from the
description's segments after the marker, and the creditor leads. These
lines the payment order prints around the creditor come off:

- the `QRR` marker;
- the `<N> times E-Banking domestic` execution line;
- a page footer: `Form without signature Page …`, then a line with the
  form id, a counter and the statement date. Both lines go as a pair
  wherever the page break falls, between the marker and the creditor
  included;
- any segment with no word in it at all, such as a lone country code.

The creditor's own slot, the first segment kept, is exempt from the
no-word test, since a name can be an abbreviation. Nothing else is
stripped. The postal address stays, because a creditor named with
nothing but an address is still that creditor, and the fence (§5) tells
an address from an IBAN. A marker with nothing behind it yields no
signature. Unlike the mandate code it carries no creditor identity, and
having words in it, it would reach the model as one fake merchant.

A plain payment order (`E-BANKING PAYMENT ORDER; EXAMPLE PAYEE AG; CH; 1 times E-Banking domestic`,
its counterparty the payee) is untouched. So is a creditor whose name
merely carries the word: only a field that holds the marker and nothing
else is the rail.

`SignatureVersion` stamps every signature the current rules produce.
It tells a change to the normalization apart from a change in the data.
The merchant store keys paid-for verdicts by signature, and a silent
re-normalization would orphan them behind keys nothing computes any
more. On a bump, the pass carries older-version verdicts forward onto
the new keys, under these rules:

- only where the new key has no verdict yet, so a stale copy never
  undoes a real re-categorization;
- `model_name` is kept verbatim, so a carried verdict does not claim to
  be new work;
- **only across a one-to-one move**: every row that carried the old key
  must now carry the same new key;
- when several old keys collapse onto one new key, the first in row
  order carries its verdict, and the others stay behind at keys nothing
  computes. Each old key moved whole, so these are not splits.

A one-to-one move is what a refinement of a genuine merchant's
signature looks like, such as a store number dropped or a processor
prefix stripped. A verdict about the merchant is as true at the new key
as at the old. When an old key's rows **split** across several new
keys, the old key was never a merchant. It was a shape several
creditors shared, and the verdict bought at it describes the shape. The
mandate-notice strip above is the example: one notice key covered every
creditor on the rail. So a split verdict stays in the store,
unreachable, and `load` reports the count
(`spending: N merchant verdict(s) left behind …`). Those merchants are
back in the backlog, visibly. A partial move, where some rows stay at
the old key and others leave, is a split too. The rows that stayed keep
their verdict.

`wealthdb categorizations --forget` (§8) removes a verdict outright.
Forgetting an artifact's key *before* a bump keeps it from carrying
anywhere, one-to-one move or not.

A bump can come from an adapter change as well as from a Normalize
rule. It is what lets the carry run for the rows whose input changed.
What each version moved, with every other narrative keyed as before:

| version | what moved |
|---|---|
| 1 | the original reduction |
| 2 | Swiss direct-debit mandate boilerplate stripped: a notice is keyed by its creditor |
| 3 | an empty or truncated counterparty yields to the description |
| 4 | an e-bill rail marker is never the merchant; the payer's memo is cut; phone-number runs are dropped |
| 5 | the memo fold covers the separator's edge shapes (adjacent separators, a narrative opening on one) |
| 6 | a description that is all memo stays memo, and the lone-dash narrative is a narrative again |
| 7 | UBS: the export's record of a booking folds onto the MT940 row, which is keyed on the payee instead of a code |
| 8 | UBS: a booking two eras both recorded folds to one row, carrying the statement's narrative |
| 9 | a narrative is read down to its head, without field tag, address or reason; UBS does not promote a booking type to payee |
| 10 | a narrative that is only a field tag yields no signature |
| 11 | UBS: a charge for the bank's own service names the bank |
| 12 | Schwab's web feeds lead the narrative with the movement, the security after it; swissquote and viac project one where none reached gold |
| 13 | UBS: a payee the bank cut at its line width is joined to the name's remainder on the next line |

---

## 5. What leaves the machine

`wealthdb categorize` sends merchant keys to the language model the
config names, which can be a service run by a third party. Two
**independent** settings limit what is sent, and neither can loosen
the other:

- the FENCE decides which keys may be sent at all;
- the CONTEXT LEVEL decides how much is said about each key that
  passes.

The same limits apply to the payers of the income report. A payer's key
leaves the machine by the same door a merchant's does (INCOME.md §6).

The fence has five arms, and the last three are refusals about waste
rather than privacy:

| arm | refuses |
|---|---|
| `TransferShaped` / `RowTransferShaped` | rails, IBAN-shaped runs, masked contact numbers — in the signature, the provider's filing, the counterparty or the narrative |
| `PersonShaped` | a signature that IS a bare person's name, on a non-card account, unless `fence_person_names` is off |
| `Uninformative` | a signature with no word in it, and no brand with its order number — nothing to name |
| `FilingOnly` | a signature that is nothing but the provider's own booking type — how the row was booked, not whom it paid |
| `MechanismOnly` | a signature that names only how money moved (`MOBILE DEPOSIT`, `WIRED FUNDS RECEIVED`, a bare `CHECK`), or carries the NACHA verification literal `ACCTVERIFY` |

### The fence gates candidacy

`spending.TransferShaped` reports whether a narrative looks like money
moving between accounts or between people rather than money being
spent at a merchant: whole-token rails (`WIRE`, `ACH`, `SEPA`,
`ZELLE`, `P2P`, …), multi-word spellings of the same rails, and an
IBAN-shaped run — two letters, two check digits and an account body,
spaces removed — that begins where a token begins. The anchor is what
keeps a postal address out of it: `HAUPTSTRASSE 12; CH EXAMPLE 9999`
holds the same letters-digits-letters sequence once its spaces are
gone. A fence that read it as an account number would keep every
wire-paid bill (a tax office, a dentist, a utility) from the model, and
that is the population only the model can place.

It is a **fence, not a classifier**. The rule tier decides what such a
row *is*; this decides what may be shown to a model at all. A P2P
narrative carries a counterparty's NAME where a merchant would be and
an IBAN carries an account number, so the fence errs toward firing —
a false positive costs nothing worse than one uncategorized row.

The fence gates **candidacy, at every context level**. A wire never
becomes a candidate whatever the context is set to. This is what makes
the context knob a *description* setting rather than a *scope*
setting: widening it changes how much is said about the same
candidates, never which signatures are candidates.

A signature is a folded, capped view of the narrative it came from, so
a rail token past the 64-character cap survives in the narrative and
not in the key. The row reading below sees it there, so the candidate
is fenced at every level. The wider levels test each narrative they
send once more, and drop a fenced one while its candidate stays.

A reduction can also drop a rail the row still carries. A mobile
person-to-person rail *leads* a narrative rather than naming the payee,
so a reduction that prefers the counterparty leaves a key that is a
private individual's name and nothing else — not transfer-shaped,
carrying a word, and not the provider's filing, so every key-only
refusal passes it. `spending.RowTransferShaped` is the reading that
closes that: it applies the fence to the reduced key, to the provider's
own filing of the row, to the counterparty as the source wrote it and
to the description's narrative half, and fires if the rail is written
in any of the four. The counterparty is read raw because the fold that
makes the key drops the stars of a masked number, the digit groups of
a spaced IBAN and everything past the cap. The memo half is not
read — it is the payer's words about the row, it names no rail, and
reading it would refuse a merchant over a note beside it.

That is the reading candidacy uses, and it is applied to a SIGNATURE
rather than to one row: the reduction is many-to-one, a key is what
leaves the machine, so a key is refused when ANY row under it is
fenced, whichever other row would have carried it in. `wealthdb
categorize` therefore reads the fence over the whole spending
population once and applies the result at all three places a signature
leaves: the candidate list, the neighbor lists the `transaction` level
attaches, and the anchor block. Reading it row by row at each site
would fence less — a key admitted from a clean row while the rail sits
on a row that site never sees.

### The person-shape arm

Everything above reads a marker BESIDE the name — a rail token, an
IBAN, a starred mobile number. A narrative that carries none of them
and is a bare person's name slips through all of it: `TransferShaped`
sees no rail, `Uninformative` sees a word, `FilingOnly` sees something
other than the bank's tag. That shape is where inbound bank rows live,
because a credit transfer's narrative IS the sender.

`spending.PersonShaped` is the arm that closes it, and it is the one
fence that reads the name itself. A signature is person-shaped when it
has **two or more tokens**, **every one of them letters only**, **no
organization marker** and **no rail token**. The markers are what a
business puts in its name that a person never does — legal forms (`AG`,
`GMBH`, `LLC`, `SARL`), institutional words (`BANK`, `PAYROLL`,
`PENSION`, `FINANZAMT`), trade words (`STORE`, `CAFE`, `MARKET`) — whole
tokens. The legal forms are the engine's one list (`canonical.LegalForms`).

It applies to rows on **non-card accounts only**. Most card merchants
are two or three plain words with no marker, and a name-shaped arm over
them would refuse half the model tier to fence a shape that does not
arrive on a card statement. Like the RAIL arm it is read over the whole
population and answers per SIGNATURE, so a key carried by both a card
row and a bank row is refused on the bank row it also has. (The word
and filing arms are key-only, and need no row: they read what the
signature is, not where it was booked.)

It is **on by default** and `spending.categorization.fence_person_names:
false` turns it off. The default is on because the product is published
and most deployments point `categorize` at a remote endpoint; turning it
off is for a model endpoint on this machine, where nothing leaves and a
person-shaped payer is just another payer worth naming. `income`
inherits the setting with the rest of the block. The run report counts
what it fenced, and says so by name when it is off.

**The cost is real and it runs one way.** Nothing about a two-word
all-letter signature distinguishes `JANE EXAMPLE` from `MORGAN
STANLEY`, `SWISS POST` or `GENERAL ELECTRIC` — so on a non-card account
the arm refuses all of them. That is not a corner case: a great many
organization names carry no legal form, no institutional word and no
trade word, and a bank account is where a household's direct debits,
standing orders and inbound wires live. The arm is on by default
because the product is published and a person's name reaching a
third-party endpoint is the one failure that cannot be undone; the
price is that a deployment which keeps the default places those payers
by rule or by pin instead of by model, and one whose endpoint is on
this machine turns the arm off and gets them named.

A person whose name happens to contain a marker is NOT fenced, which is
why this is an arm on top of the rail fence rather than instead of it —
and why the marker table errs toward listing fewer tokens rather than
more.

One residue: a verdict already bought at a person-shaped signature stays
applied locally — the enrichment lookup is by signature and is
version-independent — and stops being offered as an anchor while the row
is in the population. An ORPHANED verdict, whose rows have left gold,
carries no account kind to exempt a card by, so the anchor filter cannot
read this arm on it; `categorizations --forget` is what removes one.

ATM narratives are deliberately not fenced **by the rail arm**: they
name a bank and a place, never a person, and the rule tier categorizes
them (`cash_withdrawal`) without any model involvement — so fencing them
would achieve nothing and would hide a rule-tier regression. The person
arm does not exempt them, and does not need to: a placed row is not in
the backlog, so it is never a candidate for the fence to reach.

### The context level decides depth

`spending.categorization.context`, in increasing order of what leaves
the machine:

| level | what is sent |
|---|---|
| `merchant` *(default)* | merchant signatures and a transaction count — folded, truncated, reference-number-free strings. No amounts, no dates, no accounts. |
| `descriptor` | plus the raw statement narratives the signatures were folded from, which carry the spelling, the branch, the city. Capped by `descriptor_samples`. |
| `transaction` | plus date, amount, currency, account kind, and the signatures of what was bought within a day of it on the same source. |

Every level also sends the anchors: up to `--max-anchors` signatures
the store already holds, with their names and categories (*Anchors*,
§6). A retry sends back the answers the gauntlet refused.

The fence gates candidacy at every level, so the person-shape arm is not
a context level and cannot be relaxed by widening one.

**The default is the most private level, by decision.** Every level
above it improves accuracy on ambiguous merchants and widens what a
third-party endpoint learns about a household in exchange. A
deployment that wants that trade makes it explicitly; nothing makes it
silently. The name is validated at config load, so a typo fails rather
than resolving to some other level.

### What `resolve-symbols` sends

`wealthdb resolve-symbols` asks the endpoint that
`symbol_resolution.model` names. No fence and no context level apply to
it. Each batch sends:

- each instrument that has a name and no symbol, but for the cash
  class: the id of its source, its identifier there (an ISIN, a CUSIP
  or the source's own id), its name and its currency;
- each distinct description of a booked line that names no instrument,
  as the source wrote it, with the id of its source and a currency. The
  line is a dividend, interest, a coupon, a capital gain, a trade, a
  corporate action or a transfer of a quantity. Such a description can
  hold a date, an amount or a name;
- as examples, up to `--max-anchors` instruments of each of those
  sources that have a symbol, with the same fields and the symbol;
- on a retry, the answers the validation refused.

`--no-currency` leaves the currency out. No field carries a quantity, a
value or an account.

---

## 6. The model tier

`wealthdb categorize` asks a language model to name each merchant that
no other tier placed, and to pick its category. It asks **once per
merchant signature**, never once per transaction, and keeps the answer
in one table for every source, the GLOBAL `spend_merchant_categories`.
So a merchant met on several accounts, at several sources, is paid for
once and answered once. This is a
deliberate departure from `symbol_resolutions`, which is per-source
because a symbol is only meaningful inside its source's id space.

**Candidates** are the backlog: signatures with at least one
transaction nothing deterministic could place *and* no verdict in the
store. `--all` widens that to every signature in the spending
population — what re-asks a merchant after a taxonomy revision or a
model change. The fence applies to both.

Three narrower refusals apply to both too, at every context level.
They are about waste rather than privacy:

- **`spending.Uninformative`**: a signature with nothing to name. It
  holds no all-letter token of three or more letters, and no token that
  opens with five or more letters and then carries a digit, which reads
  as a brand with its order number. That is what an MT940
  `:86:` narrative reduces to when the bank wrote nothing but its own
  booking code or a two-digit tag. A model can only echo it back, and
  the gauntlet can only reject the echo. The claim is *not* about which
  words are merchants. Any other token mixing letters and digits is a
  code. An all-letter code cannot be told from a word and goes to the
  model, where the gauntlet's verbatim-echo check is the backstop.
- **`spending.FilingOnly`**: a signature that is nothing but the
  provider's own filing of the row. That is the booking type an adapter
  composes a description from when the bank wrote nothing else
  (`order`, `credit`, `FEES`), reduced as the signature was. It names
  how the bank booked the row, not whom it paid. One such key covers
  every row the bank filed that way, and a verdict bought at it would
  cover them all. A narrative that carries more than the filing
  (`credit; Ref 7`) is not refused.
- **`spending.MechanismOnly`**: a signature that names how the money
  moved and no party (`MOBILE DEPOSIT`, `REMOTE ONLINE DEPOSIT`,
  `WIRED FUNDS RECEIVED`, a check printed as `CHECK` and its serial),
  or one that carries `ACCTVERIFY`, the entry description NACHA
  mandates on a verification micro-deposit.

The plan prints a count per gate, so a row that stayed uncategorized
for any of these reasons is accounted for:

- "N signature(s) fenced as transfer-shaped and never sent";
- "N signature(s) fenced as person-shaped and never sent";
- "N signature(s) uninformative and never sent", which counts all three
  refusals above.

**Anchors** are verdicts already in the store, newest first, shown as
in-context examples. They exist to steer the model toward its own
prior vocabulary: left to itself it will place one coffee chain under
`FOOD_AND_DRINK_COFFEE` and the next under
`FOOD_AND_DRINK_RESTAURANT`, and a report that splits one habit across
two categories is worse than one that puts it in a single wrong
category. An anchor carrying a delta value is skipped — it would
teach exactly the vocabulary the gauntlet then rejects. So is an
anchor whose signature the current transfer fence refuses: the store
is append-only across signature revisions, so a verdict keyed on a
signature an older fence admitted would otherwise keep going out in
every prompt, long after no transaction carries it. The verdict itself
stays usable locally — the enrichment lookup applies it by signature —
and the fence is read both ways here, on the key alone (all an orphaned
verdict offers) and over the rows that still carry it. Within a run
the set is refreshed between batches: the verdicts a batch has just
had accepted are the freshest sample of the model's vocabulary there
is, so they are folded in ahead of the store's rows and the block is
cut back to `--max-anchors`. It never grows with the run.

**Batches.** The candidates are sent `--batch` at a time (default 40).
The size is set by what a local model answers inside the transport's
five-minute call ceiling: a backlog offered whole in one call times
out, and no local model should be asked for an answer that size.
Each batch carries the same instructions,
the whole taxonomy and the anchor block; each retries on its own
feedback, so a bad row costs its batch a round-trip and never the run;
and each batch's accepted verdicts are **stored as it completes**, in
their own transaction, before the next batch is asked. A run that
dies part-way therefore keeps every batch before the failure, says so,
and a re-run asks only about what is still unanswered — the backlog
excludes whatever the store now covers. The batch plan (count, sizes,
anchors, the first prompt's size and rough token count, the best- and
worst-case call count) prints before the first call, and one progress
line prints per batch; the run summary aggregates across batches.
`--show-prompt` prints the first batch's prompt in full and each later
batch's size only.

**The protocol** is CSV at temperature 0, with retry-on-feedback: each
rejected row is quoted back with its reason and the model re-emits.

**The gauntlet** rejects a row when:

- the signature was not in the candidate set that was sent;
- the category is one of the deltas (rejected with a specific reason,
  so the retry says *why*, in any casing);
- the category is otherwise outside what a model may emit: the
  vendored values and the extensions (`canonical.ModelSpendDetailed`);
- the merchant name is empty, or is the signature verbatim.

The row must carry exactly three columns. Unlike the resolve-symbols
parser — where the key is three columns and the value is one, so "the
last column" disambiguates a padded row — two of these three fields
are free text and a padded row cannot be read without guessing.

**A dry run is a pure read.** It opens gold read-only, which means it
*cannot* run the deterministic pass first, because that pass is a
write. So it does not, and it labels its plan as computed against the
enrichment *as of the last load* rather than quietly planning against
a different world than a real run would see. It still asks the model,
batch by batch, exactly as a real run does, as `resolve-symbols` does:
it is the only way to see verdicts without writing them. That is why
the batch plan prints before the first call. It is the cost signal
that arrives before any waiting.

**Every run over spending ends with canaries**, because the run's own
counters say whether the model behaved and nothing about whether the
spending picture is right:

- **categorization rate per source** — one source falling behind the
  others is usually a normalization or adapter problem, not a model
  one;
- **provider-map misses** — a card issuer's categorical vocabulary has
  moved and the map has not; a bank's untranslated booking types are
  rails, and the values the map marks `untranslatable` — an issuer's own
  residual bucket, and a category that names a money movement rather
  than a line of business — are reviewed, so none of those is a miss
  (§3);
- **the matched-pair listing, both legs** — the audit surface for the
  matcher, the one tier that *removes* rows from spending. Its
  mistakes are invisible in a chart: an over-eager pair makes a month
  cheaper, it does not make a category wrong. Only pairs with at least
  one leg in the spending population are listed — those are what left
  spending. The matcher pool is every account in gold, so most of what
  it pairs was never a spending candidate (a move between two
  brokerage accounts, wallet to wallet); those are counted on one
  line, `N pair(s) matched outside the spending population, not
  listed`, rather than listed or silently dropped. Each pair says which
  phase asserted it, because the check a reader runs on two legs
  depends on the answer. Legs that disagree in size or currency are the
  defect the listing exists to catch on an amount pair, and the
  expected shape on an asserted one. Asserted pairs are listed first,
  so the cut cannot swallow the pairs that are least self-evident;
- **the largest unmatched legs**, including the opposite-sign
  cross-currency near-pairs no phase could pair;
- **a stratified sample of what is still uncategorized**, spread
  across sources rather than taken from the head of the biggest one,
  then every other uncategorized signature, one per line. A signature
  can carry a person's name, and this listing has no `-p`, so the
  report is narrative data.

### Re-asking the model: `--all` and `--refine`

A run asks about the backlog: signatures no tier could place. Two
flags widen it, and they choose different things:

- `--all` re-asks every signature candidacy admits, placed or not. That
  is what a taxonomy revision or a model change wants.
- `--refine` re-asks only where the MODEL's own verdict is a catch-all:
  it was asked, and could say no more than the primary already did.

`--refine` is scoped by PROVENANCE, not by value, and that is the whole
point. A catch-all a rule or a pin placed is a considered decision. The
taxonomy may have no word for a given trade, and the catch-all is then
the right answer. A pass that re-asked those would undo the work and
push private individuals at a model.

A value is a catch-all when its detail part is `OTHER` or starts with
`OTHER_`. The detail part is the value with its primary's prefix taken
off, and the convention is Plaid's own.
`GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE` is one, and so is
`INCOME_OTHER`, the income side's only catch-all. A delta never is.
`spend_categories.catch_all` is `canonical.CatchAllSpendDetailed` and
`CatchAllIncomeDetailed` stamped as data, so the query and the
enrichment pass share one definition of what a catch-all is.

---

## 7. Reading it: `wealthdb spending <view>`

`wealthdb spending` has three views, one per report macro:

- `summary` gives a total per period;
- `categories` gives a total per category;
- `transactions` lists every line.

A fourth, `fees`, sets what each portfolio cost against what it held
(below). `categories` also compares each category with the year before
(below). The view is the first word after `spending`, and everything
else is a flag, as in the returns report. DESIGN.md §4.12 has the
flags.

| view | a row is |
|---|---|
| `summary` | a period bucket: `txn_count`, `spend`, `refunds`, `net_spend` |
| `categories` | a (bucket, category) pair, plus its `share_pct` of the bucket |
| `transactions` | a spending line: merchant (the store's name, else the line's own signature; none on a delta line, the issuer on a card bill), category, provenance, amount |

The window is positional and defaults to the **trailing twelve
months**, where the returns window defaults to inception. A return is a
cumulative fact about the whole history; spending is read against
recent habit, and a window reaching back past the day a source's card
ledger begins covers a cash-only population — a `total` over it answers
a different question than it appears to.

`--period` (default `monthly`) is the returns family's vocabulary with
`daily` and `weekly` added. Spending is worth reading by the day or the
week. A return is not.

**`-F` keeps the rows where every condition holds** (`wealthdb help
filter`). It reads the printed rows after the report has run. So a
share stays a share of its whole bucket.

### The provenance column

`provenance` names the tier that decided the category, in the
vocabulary of §3. Eight values:

| value | what it means |
|---|---|
| `manual` | a pin — the holder's own word about one transaction |
| `matcher` | the internal-transfer matcher, which has seen both legs |
| `rule` | a built-in or configured rule |
| `provider` | the source's own filing of the row |
| `model` | the merchant store's verdict for the line's signature |
| `kind` | the floor: what the transaction's own kind says a row IS, where nothing else placed it |
| `signature-only` | no verdict: the pass reached the row, recorded its signature and could not place it |
| `reimbursement` | a repayment linked to the outflow it answers, netted in that outflow's category (§3, *Reimbursements*) |

Five of them are stamped on the overlay row by the enrichment pass and
are what the `spend_txn_enrichment` CHECK admits (migration 0041).
Three are stored nowhere:

- `model`: the model tier writes to the merchant store, not the overlay;
- `kind`: the floor reads no verdict at all;
- `reimbursement`: `spending_lines_base` writes it on a linked
  repayment's row.

`spend_txn_categories()` derives `model` and `kind` where the two
scopes meet. That is the one place a store verdict is
distinguishable from the backlog. At table level such a line carries
`signature-only`, the same value an unplaced row carries.
`signature-only` is the backlog
`wealthdb categorize` asks about (§6).

### The merchant column

`merchant` resolves in three steps, and the first that answers wins:

1. On a line whose resolved category is a **delta**, the enrichment
   row's `merchant_label` — the issuer on a card bill, and nothing on
   every other delta (below).
2. Otherwise the **merchant store's name** for the line's signature:
   the prose a model wrote for that merchant.
3. Otherwise the **line's own `merchant_signature`**, verbatim.
   A line whose signature is absent, empty or blank shows nothing.

Step 3 is there because step 2 can only ever answer for a line the
model tier saw. The store is written by the model tier alone, and the
model tier is the weakest scope in the lattice (§3): a line a stronger
tier placed is never a model candidate, unless `--all` asks for it,
and so never acquires a store row — a card row the provider filed
under its own merchant category, a row a rule or a pin named. A line
nothing placed has no store row by
construction, a store row being exactly what would have resolved it.
All of them carry a signature the pass computed, which is the very key
a store row would have hung on, and that signature is a merchant
identity: the fold of the statement narrative the merchant printed.
Falling back to it publishes what the line already knows instead of a
blank.

The fallback is deliberately **not** restricted to a resolved
category. The backlog names its merchants too — which is most of what
makes a backlog readable at all.

It is not restricted by **candidacy** either, and that is the one
widening to know about. `Uninformative`, `FilingOnly` and
`MechanismOnly` (§6) refuse the model a signature that is nothing but
a booking code, the provider's own filing of the row, or a payment
mechanism. One such key covers every
row the bank filed that way, so a verdict bought at it would be
bought for all of them. Those gates fence the STORE, not this column,
and the normalizer keeps such a fold rather than storing an empty
signature — so a line whose whole narrative was the bank's own tag
shows that tag here, and ranks under it in a report that ranks
merchants. The alternative is a blank, which says less and hides a
line a reader could recognize.

**Verbatim, not cased for display.** A store name is prose and a
signature is upper-cased tokens (§4), and the column keeps both as
they are. The cell is then the fold itself: the exact value of the
`merchant_signature` column beside it, where casing would print a
string that exists nowhere else in gold. The fold also labels itself —
upper case tells a reader the name was derived rather than written,
without consulting `provenance`. And identity is a stable rendering by
construction, so one signature always renders one way and a report
groups its lines as one merchant. A display caser could fold two
distinct signatures, or a signature and a store name, onto one label
and merge rows the resolution holds apart.

**A delta line carries no store name**, whatever the
store holds for its signature, and no fallback either, because a delta
line is not a merchant transaction: a gift names the recipient, an
own-account move the holder's own bank, cash out of an ATM a bank and
a place, and none of those is who the money was spent with. The rule
is per line, not per signature: a pin that
places `gift` on one row of a signature the store has named blanks
that row alone, and its siblings keep the name and the category the
store gave them. Nothing else moves. The store keeps the verdict —
`wealthdb categorizations` still lists it — and the resolution
underneath is the lattice of §3, unchanged: the delta placed at
transaction scope outranks the store's verdict, and the merchant
column follows whichever value won.

**A card bill is the one exception, and it names its ISSUER**.
A `card_spend` line is a bill for a card wealthdb
does not itemize, so there are no purchases to name — that absence is
the whole reason the placeholder exists — and the issuer the bill was
paid to is the only handle there is on which card the money went to.
Without it the line is one undifferentiated bucket per period. The
name does not come from the store, which holds whatever a model made
of a narrative naming the payer's own bank: it comes from the
card-payment rule's issuer table (§3), carried out of the tier as a
label and stored on the enrichment row (`merchant_label`), and the
macro reads it exactly where the store's name is refused. It is the
card rule's alone — a bill recognized by a generic card-payment phrase
or by a masked card number names no issuer and stays blank, and the
model tier, the provider tier, a config rule, a pin and the matcher
never write one — so an issuer appears in the column only on a line
this rule filed as a bill to that issuer.

The label is a merchant column, not a merchant. A report that ranks
merchants excludes the delta categories rather than reading a blank
merchant as "not a delta", or an issuer would rank among shops. The
dashboard's merchant lists do exactly that
([web/DESIGN.md](../../web/DESIGN.md)). A line named by the fallback
ranks as the merchant it is.

Delta-ness is read off the `spend_categories` dimension rather than
restated as a list: a delta is primary-level (`spend_primary =
spend_detailed`, §2), so a delta added to `canonical` is
blank in the merchant column with no change to the macro — and, being
unlabeled, blank whatever the enrichment row holds. Everything
downstream inherits the column from `spend_txn_categories()` by name —
`spending_lines_base`, the three spending reports,
`report_spending_transactions_multi`, `report_transactions` (so
`wealthdb transactions` shows no merchant on an own-account move or a
subscription either, and shows the fold on a provider-placed
purchase), `web_spending` and the dashboard's merchant rankings. None of them re-derives the column.

### What `-p` redacts

`merchant` redacts as **free text**, like the narrative it was named
from, and the fallback is the plainest reason why. The fence (§5)
gates candidacy for the merchant STORE, not the column: a wire, an
ACH, a P2P narrative — the shapes that carry a counterparty's NAME
where a merchant would be — is refused a verdict and therefore has no
store name, and lands on step 3 with a signature folded from that
narrative. So a payment to a person surfaces its payee here, on
the non-private view, exactly as `merchant_signature` and
`counterparty` beside it already do. The column is free text rather
than a name because that is what it holds.

Step 2 carries the same exposure by a slower route. The store is
append-only across signature
revisions and across widenings of the fence itself, and the enrichment
lookup applies a stored verdict by signature for as long as it is
there: a name bought while the fence was narrower outlives the fence
that would now refuse it, and the name is what a model wrote from the
narrative it was shown. The guarantee is about what may reach the
store, not about what is in it — and never about what the column
prints.

`counterparty`, `description` and `merchant_signature` reach the same
class more directly: they are the raw narrative and its fold, present
for every row the fence let through *and* every row it stopped.

Free text means the cell is replaced whole by `***`, in every output
format, whatever the value looks like. That last part is the point.
The narratives that carry a person's name — a wire, a P2P transfer, a
check payee — are multi-word, so a redactor that first asks "is this
shaped like an identifier?" hides the harmless single tokens and
prints the names in full. A merchant name is the other half of the
same trap: a single legible token, exactly what such a redactor waves
through.

The account's external id and display name redact as account ids — a
card's display name is typically its masked number — and amounts
redact as money. A display name that may be typed shows the account's
id instead. That id redacts where it is shaped as one, and prints as a
pseudonym otherwise. A typed name, such as the nickname or a category
from the config, prints as a pseudonym such as `nickname-1`
([DESIGN.md §4.6](DESIGN.md), *Typed names*). Spending categories,
provenance and `share_pct` stay legible, like the returns percentages.

### Against last year

`wealthdb spending categories --vs-last-year` says which categories
grew. Each row stands beside the same bucket of the window a year
earlier. Three columns follow the plain view's:

| column | reads |
|---|---|
| `year_before` | the category's `net_spend` over the same days a year earlier |
| `change_pct` | the change from `year_before`, in percent of its size. Blank where `year_before` is zero or has no rate |
| `quality` | `no_year_before`, `in_progress` |

Both sides cover the same days. A window from 15 March compares with
the year before from 15 March. A window from 29 February starts the
year before on 28 February. A window through 28 February ends the year
before on the 29th where that year has one. A category that only one
side has reads 0 on the other.

`--period` is `monthly`, `quarterly`, `annual` or `total`. A day or a
week a year earlier is a different weekday, so those two are refused.

The macro `report_spending_categories_vs` defines the figures. The MCP
`spending` tool takes the same option as `vs_last_year`, and the
Spending dashboard's two tiles read the same macro by month and primary
category (web/DESIGN.md). `-p` hides both amounts and keeps
`change_pct`. The dashboard's twin shows each side as a share of its
own window.

Limits:

- `in_progress`: the bucket's part of the window ends today or later,
  so this side is still accruing. The dashboard's rows stop at the last whole month.
- Each side converts at its own lines' historic rates, so a currency
  move can read as a change.
- `no_year_before`: gold's first spending line falls after the year
  before starts, so the first year has little or nothing to compare
  with.

### Fees by portfolio

`wealthdb spending fees` says what each portfolio cost, in money and as
a share of the value it held. A row is a bucket and an entity with a
fee line: a portfolio, else an account outside any portfolio.

| column | reads |
|---|---|
| `fees` | the spending lines in primary `BANK_FEES`, net of refunds |
| `fees_investment`, `fees_bank`, `fees_atm`, `fees_other` | the same lines by detailed group: `BANK_FEES_INVESTMENT_FEES`; other bank fees, overdraft and insufficient funds; ATM fees; the rest |
| `mean_value` | the entity's mean daily value, over the days it held one. A portfolio's leaves out its mortgages and cards, as its `twr_pct` does |
| `fee_rate_pct` | `fees` over `mean_value`, annualized over the days the entity held a value, on a 365-day year. Blank where the mean value is not above zero (a millionth or less counts as zero) |
| `twr_pct` | the entity's monthly returns from a since-inception run of `returns portfolios` or `returns accounts`, chained over the months that end inside the window. Blank where `returns` has no month, as for plumbing cash accounts. A month that lost everything is left out of the chain |
| `quality` | `no_mean_value`, `part_window_value`, `no_return`, `unpriced_fees=N`, and the tags of the months chained |

`--period` is `monthly`, `quarterly`, `annual` or `total`, the default.
A return and a rate need more than a day or a week to mean anything.

**It reads the spending lines, never the cash flow statement.** The
statement's boundary leaves out what a vehicle pays
([CASHFLOW.md](CASHFLOW.md), "What follows from the boundary"), so a
trust's or a pension plan's fees are not on it. The spending report
counts them, and over one window the rows sum to its `Bank fees` row.

`twr_pct` can differ from `returns accounts FROM TO --period total`.
That run chains Modified Dietz on the valuation days of the window and
sees only the window's flows. This view chains calendar months of one
run from inception, because the dashboard needs a figure it can build
for any picked window, and a run per window cannot be stored. For a
thin or sparsely valued entity the two can be far apart. Read the
`returns` run for a return in its own right, this one beside the fee.

Returns stay net of fees. This view states the cost and adds no
gross-of-fees mode.

`-p` redacts the amounts, the ids and the entity's name, as the returns
views do. Rates and returns stay legible.

Limits:

- Only booked fee lines count. Trading costs sit inside the trades.
- Fund costs sit inside fund prices.
- A fee debited from another account lands on that account. Grouping by
  portfolio fixes this where a portfolio exists.
- A yearly fee in a short window annualizes as if it recurred.

The Spending dashboard's fee tiles read `web_fees`:
the same lines, daily values and monthly returns, at day grain. A
portfolio's value there leaves out its mortgages and cards too. So
every figure on them is this view's over any window. The tiles compute
`fee_rate_pct` and `twr_pct` with the macros `fee_rate_pct` and
`chain_returns`, the same rules as this view.

## 8. Storage and lifecycle

wealthdb keeps the spending results in a few tables of its main
database. All but one are rebuilt whole on every load. The exception
is the merchant answers bought from a model. Nothing could rebuild
them, so they survive a `reset` and a `reload -a`.

| table | keyed by | lifecycle |
|---|---|---|
| `spend_txn_enrichment` | (silver_source_id, transaction_external_id) | derived; rewritten whole by every pass, pinned rows included (below) |
| `spend_merchant_categories` | merchant_signature | GLOBAL and paid for; survives `reset`, and `reload -a` carries it across the fresh-file swap because nothing could regenerate it; a row leaves only by `categorizations --forget` |
| `spend_account_scope` | (silver_source_id, account_external_id) | configuration stamped into gold; re-stamped whole every pass |
| `spend_reimbursement_pairs` | (silver_source_id, transaction_external_id) of the repayment | derived; rewritten whole by every pass from the ledger's `reimburse` lines (§3, *Reimbursements*) |
| `transfer_links` | (silver_source_id, transaction_external_id) of the leg | derived; rewritten whole by every pass: the far account, partner leg and evidence of each row whose far side the pass knows, and both legs of each move one equity-transfer ledger row states (DESIGN.md §13.9; evidence `equity-ledger`, measure `in_kind`) |

`transfer_links` holds each move's far side. Three readers use it:

- the cash flow statement places a move by it
  ([CASHFLOW.md](CASHFLOW.md) §4, which lists the roads to a far
  account);
- returns nets its pairs when `returns_transfer_matching` is enabled
  (DESIGN.md §5.8);
- the lot engine pairs its `in_kind` links first
  ([LOTS.md](LOTS.md) §3.4).

`reset <source>` clears THAT source's enrichment rows only. The
surviving leg of a cross-source matcher pair keeps its
`internal_transfer` verdict until the next `load -a` re-asserts the
pass, and `reset` says so. A fresh-file `reload -a` does not carry
`spend_txn_enrichment`: the rebuild re-projects the transactions it is
derived from, and the pins are re-stamped from the ledger.

The enrichment pass deletes every row it owns, which is every row, and
re-asserts them. It does not scope the delete to the current
population: an account fenced out of scope, or a transaction a
re-projection dropped, would otherwise leave rows the pass can no
longer reach and so no longer clean up. `manual` rows are owned too.
The decision behind one is not in gold but in the pins ledger, which is
config, and a preserved manual row would outlive the pin that made it.

### Undoing a merchant verdict

The model is sometimes wrong at merchant scope, and the store has no
tier above it: a per-transaction pin outranks a verdict for one row,
not for the merchant. `wealthdb categorizations --forget SIGNATURE`
(repeatable) is the undo. It deletes the rows whose signature matches
exactly: the `signature` column of the dump, quoted. DESIGN.md §4.11
has its write gate, dry run and output. Nothing else changes. The next
`categorize` run re-asks a forgotten merchant, because the backlog is
whatever the store does not cover.

Forgetting is also how a verdict is kept out of a signature-version
re-key (§4). The pass carries a verdict only across a one-to-one move
and leaves a split behind, but an artifact whose rows all happen to
move to one creditor would still follow them; forgetting its key before
the bump stops it carrying anywhere. Forgetting it after the bump only
tidies the store — by then the rows have moved on.

---

## 9. Decisions of record

The main choices behind the spending report, in one list. Each points
to the section that gives its reasons.

- **Family name `spending`; outflows only** (§1). Income is
  [INCOME.md](INCOME.md); buys and sells are the cash flow statement's
  ([CASHFLOW.md](CASHFLOW.md)).
- **Plaid PFC version 2, vendored verbatim**, plus extensions and
  deltas (§2). A revision arrives as a diff. One dimension carries both
  families, told apart by a `family` column. The two
  vocabularies are fenced from each other by predicate, so a spending
  rule cannot place an income value.
- **A rewards credit is income, not an offset against card spend**
  (`income_txn_categories`). The `reward` kind is outside the spending
  population. A statement credit, an account-opening bonus and a
  referral bonus all arrive under it, and only the first relates to
  spending at all.
- **Capital deployed is not spending** (`investment`, §2). It is an
  own-account move when the destination is tracked and an
  `investment` when it is not. Either way it leaves the base.
- **An unpaired card payment is card spend, not an own-account move**
  (`card_spend`, §2). Filed as `internal_transfer`, the bill for a card
  no collector covers would vanish from the totals, and it is the only
  trace of that card's spending. The matcher outranks the rule, so
  collecting a card replaces its bills with its purchases on the next
  pass.
- **A cash gift is spending, visible as what it is** (`gift`, §2). No
  vendored value fits, and the model would file it under general
  services. Only a config rule or a pin places it.
- **No merchant on a delta line, except a card bill's issuer**
  (§7). A delta line is not a merchant
  transaction. A card bill names the issuer from the card rule's table,
  because that is the only handle on which card the money went to.
- **A line with no store row falls back to its own signature,
  verbatim** (§7). The signature is already a merchant
  identity, and verbatim is the only rendering stable by construction.
- **Merchant-keyed categorization**, stored globally (§6). A merchant is
  the same merchant whichever card met it.
- **The description outranks a counterparty that names no merchant**
  (§4, cases 3 and 4). An adapter's counterparty can be a promotion of
  the bank's notice or the bank's own name, with the creditor in the
  description. The built-in rules read both narrative fields as well as
  the signature, so a creditor named only in the description is found.
- **A rail marker is never a merchant** (§4, the e-bill strip). Keyed on
  the marker, a utility and an insurer would be one merchant.
- **An address is not part of the merchant's name, and only a
  STRUCTURED narrative is trimmed to its head** (§4). The field tag is
  what says the first segment is the payee. The transfer fence still
  reads the whole narrative.
- **The bank's booking type is not a payee** (§4). The UBS adapter does
  not promote a booking type into the counterparty, so the description
  names the merchant instead.
- **The model may never emit a delta** (§2). A stricter predicate in
  `canonical` enforces it, not a list in the command.
- **The provider tier may place a delta** (§3). A provider verdict is
  per transaction, placed from the provider's structured filing. Where
  that filing names the movement, the delta is the only honest verdict,
  and the tiers above still overrule it.
- **An unmapped booking type is a rail, not drift** (§3). The shape is
  a flag on the map, which keeps the misses canary meaningful for the
  categorical vocabularies.
- **A payer's memo never enters the signature** (§4). A payment is
  keyed the same whatever was written on it, and the memo is never sent
  as a descriptor.
- **Built-in rules read the narrative only; config rules read
  narrative and memo** (§3). The payer's words can name a mortgage or a
  cash machine on a row that is neither. A config rule is the holder's
  own input and may key on them.
- **A built-in may read the provider's filing to DECLINE a row, never
  to place one** (§3). Placing from the filing would be the provider
  tier wearing the rule tier's provenance. Declining hands the row down
  to the tier that owns the filing.
- **Card-rule order is a refusal, not a re-order** (§3). The card rule
  leads the table because its narratives are the most specific. The
  one row type both it and the `atm` rule match is settled by the
  refusal.
- **The built-in rules are engine constants** (§3). A per-deployment
  override could quietly break the arithmetic they protect.
  `spending.rules` sits *below* the built-ins, so a local rule can add a
  verdict but never override one.
- **Deterministic enrichment is folded into `load`**; the model tier
  is only ever explicit (§6).
- **The matcher's window defaults to 5 days.** With
  `returns_transfer_matching` enabled, returns reads the pairs it stores
  (DESIGN.md §5.8).
- **Two legs of one account pair only as a reversal, last** (§3). A
  leg with a partner on another account keeps it; a leg still unpaired
  pairs with its own account's leg that reads as its reversal (one
  signature, or reversal wording).
- **The catch-all kinds (`other`, `journal`) are outside the
  population.** Neither carries a reliable sign. `wealthdb status -v`
  counts the in-scope rows of either kind, so the gap is visible.
- **Context defaults to `merchant`**, the most private level (§5).
- **The read CLI defaults to the trailing twelve months** (§7).
- **A narrow correction surface: `spending.rules` and `spending.pins`**
  (§3). Rules key on narrative text for a counterparty that recurs.
  Pins name one transaction. Both are config, re-stamped whole on every
  pass, and both hold the holder's own identifiers, so they live in a
  deployment's config and never in the repository.
- **A config rule may place a consumption category** (§3). The fence
  keeps wire-paid creditors from the model, and a recurring one would
  otherwise need a pin per row. A rule is local input the model never
  sees, so the model's delta restriction does not apply to it.
  `spending.rules` validates against `ValidSpendDetailed`, as the pins
  do.

## 10. Known limits

- **Model-tier measurements.** Tests cover the `categorize` loop with a
  stand-in for the model. A batch of 40 fits well inside the
  five-minute limit on one call (§6). Two things are not measured:
  - whether the rolling anchor set converges the vocabulary across a
    full backlog;
  - whether 40 is tuned rather than merely safe.
