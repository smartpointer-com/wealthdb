# Lots

Some banks and brokers do not say what was paid for a holding, or what
the shares a sale sold had cost. The lot engine works it out from the
trades. It replays a source's trades in order and keeps each purchase
as a lot: one purchase, with its date, quantity and cost. A sale takes
shares from those lots, and what those shares cost is the sale's cost
basis.

On a source it fills (§1), the engine gives every holding a cost basis,
and every sale a realized lot. It does so only where the source states
none. A realized lot records what one part of a sale brought in, what
it cost, and the gain. A rebuilt figure says so: its basis stamp is
`rebuilt/<method>/<fees>` (DESIGN.md §7.4). A figure a source states is
never replaced.

## Reading the results

The lot engine has no report of its own. Its figures show in the gains
report ([GAINS.md](GAINS.md)) and in `wealthdb holdings positions`. They
answer questions like these:

- What did the shares a sale sold cost, when the bank does not say?
- What is still held, lot by lot, and what did each lot cost?
- Where do the rebuilt costs disagree with what a bank states?

Some examples:

```sh
wealthdb lots rebuild                          # replay the trades (every load does this by itself)
wealthdb lots rebuild --force                  # replay even when nothing changed
wealthdb gains lots                            # each lot still held, with its date and cost
wealthdb gains realized 2025 -C +basis_stamp   # each sale of 2025, and where its cost basis comes from
wealthdb gains check                           # the rebuilt figures beside what the banks state
```

A few words, explained once:

- **Cost basis** is what was paid for a holding, with the costs of
  buying it.
- **A snapshot** is a bank's list of what an account held on a day.
- **A method** says which lot a sale takes first. **First in, first
  out** (`fifo`, the default) takes the oldest lot first. The others
  take the newest lot, the lot with the highest or the lowest cost per
  unit, or every lot alike at the average cost (§3.2).
- **A seed** is a lot of unknown cost and date. The engine opens one
  where a snapshot holds more than the trades explain: shares bought
  before the history starts, say.
- **A wash sale** is a loss on a sale close to a purchase of the same
  holding. A US tax rule defers such a loss. The engine does not apply
  that rule (§5.3).

The columns to read:

- `basis_stamp`: where a cost basis comes from. `rebuilt/fifo/included`
  is the engine's, at the `fifo` method, with purchase fees included.
- `quantity_without_basis` on `wealthdb holdings positions` (add it
  with `-C +quantity_without_basis`): the quantity held with no known
  cost.
- `engine_cost`, `stated_cost` and `cost_delta` on `wealthdb gains
  check`: the engine's cost, the bank's, and the difference (§9).

The gains report's `quality` column carries the engine's markers:

- `seed_lots=N`: the engine opened N lots of unknown cost.
- `implied_disposals=N`: N times a snapshot held less than the trades
  explain. The missing shares left with no proceeds.
- `snapshot_blips=N`: N times a snapshot was off for less than 45 days.
  The lots stand as the trades left them.
- `dated_by_settlement`: the source dates its trades by settlement, so
  a sale held about a year can land on the wrong side of the one-year
  line.
- `wash_sales_not_applied=N`: N rebuilt losses fall within 30 days of
  a purchase of the same holding.

[GAINS.md §6](GAINS.md#6-quality) lists every marker.

When a figure looks wrong:

- **Shares of unknown cost** (`seed_lots`). `lots.basis` in
  wealthdb.cfg states their cost per unit and their purchase date (§7).
- **A rebuilt cost that differs from the bank's.** `wealthdb gains
  check` shows where. A difference is a finding, not a failure (§9).
  On a sale, it says which lots the bank sold: banks sell the oldest
  lot first unless a specific lot was chosen. On a holding, it says
  where the bank's own cost and the trades disagree, such as over a fee
  the amounts leave out.
- **A source the engine should treat another way.** The `mode` of the
  source in `lots.sources` changes it (§1, §7).

The numbered sections below are the reference: the exact rules the
engine follows.

**For developers.** DESIGN.md §7.4 (the stated cost basis), §7.5 (the
engine's place), §8.1 (where the pass runs), docs/GAINS.md (the
readers), migrations 0118 and 0121 (the tables), and
`derived/50_gains.sql` (the macros).

---

## 1. What it covers

The engine does not treat every source alike. Each kind of source has a
lot policy, set in its code (`silver.Source`, [DESIGN.md](DESIGN.md)
§6.3). The policy says how the engine treats the source:

| kind | mode | what the engine does |
|---|---|---|
| cointracking | fill | every coin, pooled per portfolio (§6) |
| fidelity (also the svb collector's sources) | fill | every security the statements leave without a basis; the history before and between the stated lot sets |
| schwab | fill | the same, around the statement lots |
| ubs, swissquote, viac, trumpaccount, practice | shadow | the ledger only, at the average method; `gains check` compares it with the average cost the source states |
| carta, equityzen, angellist, manual | stated | no book; a sale realizes against the paid-in basis the position states (§5.3) |
| every other kind | off | nothing |

The modes:

- **fill** writes the ledger, the cost basis of every position row
  that states none, and a realized lot per sale.
- **shadow** writes the ledger only.
- **stated** writes a realized lot per sale, against the stated basis,
  and no ledger.
- **off** replays nothing.

Config can change a source's mode and grain (§7).

## 2. Where it runs

The engine runs at every load: `wealthdb load` and `wealthdb reload` run
it after the enrichment pass. `wealthdb lots rebuild` runs it by hand.
Like the enrichment pass, it is a pass over wealthdb's main database.

- One pass replays every fill and shadow source, together, and realizes
  the stated sources' sales. A move can link two sources: securities
  that move between them carry their cost with them (§3.4).
- A pass replays nothing when no input changed since the last one: the
  rows the engine reads, the config, the engine's version. It still
  replays when a reload dropped what the last pass wrote.
  `wealthdb lots rebuild --force` replays anyway.
- One database transaction writes the whole result. A reader sees the
  last pass or this one.

## 3. The replay

The engine reads each holding's trades and snapshots in time order, and
keeps its open lots up to date. The subsections say how it reads each
kind of row, which lot a sale takes, and what it does when a snapshot
disagrees with the trades.

### 3.1 Keys and events

The engine keeps one book of lots per holding: one instrument held in
one account of one source. It calls that holding a key. A pooled source
keys on the portfolio instead of the account (§6). A key's open lots are
its book.

The feed reads wealthdb's main database into events, per key, in time
order. A row reads by its kind and the sign of its quantity, or by its
action where the adapter states one (`transactions.action`): the
source's own words tell a deposit from an airdrop, or name a corporate
action's rule.

| event | from |
|---|---|
| acquire | a buy; income received in kind; a transfer in nothing pairs |
| dispose | a sell; a fee or spend in kind; a loss or gift; a transfer out nothing pairs; a cash merger, cash in lieu or expiry |
| depart, arrive | a transfer out and a transfer in of the same instrument and quantity (§3.4) |
| reorg | a merger, conversion, name change or reverse split: one instrument's lots become another's, or several others' |
| split | shares that arrive on an instrument already held |
| adjust | a return of capital |
| anchor | the lots a source states at a snapshot (§4) |
| observe | a snapshot's quantity |

Within one second the events apply in this order:

1. acquisitions, so what arrives from outside opens before anything
   leaves, and a receipt and a transfer out of the same day do not seed;
2. transfers between keys;
3. corporate actions;
4. disposals, so a same-second buy and sell never dips below zero;
5. a source's stated lots, then the snapshot.

A snapshot stamped at UTC midnight states its date's closing balance,
so it observes at the day's last second. A snapshot stamped at any
other time is a moment.

No key is made for cash, a mortgage or an FX forward (GAINS.md §1), nor
for an instrument the source ever holds short: the book is long only.

### 3.2 Methods

A method says which lot a sale takes first: the order a book is
relieved in:

| method | relieves first | structure |
|---|---|---|
| `fifo` (default) | the earliest acquisition | a list ordered by acquisition date |
| `lifo` | the latest acquisition | the same list, from the back |
| `hifo` | the highest unit cost | a heap on unit cost |
| `lofo` | the lowest unit cost | a heap on unit cost |
| `average` | every lot alike, at the pool's average cost | a costed pool and an uncosted pool |

A lot without a cost sorts last under `hifo` and `lofo`. A lot without
an acquisition date (a seed, a receipt nothing pairs, a spin-off)
sorts first under `fifo`. A seed stands for holdings older than any
trade the history shows.

A disposal takes lots in that order and splits the last one it needs.
A partly relieved lot keeps its unit cost. Under `average` every lot
that enters the book merges into its pool, and the pool has no single
date.

### 3.3 Reconciliation

A snapshot can disagree with what the trades add up to. Each snapshot
is compared with the book, within max(1e-8, 1e-6 ×
quantity):

- **The snapshot holds more.** A **seed** opens for the difference: a
  lot of unknown cost and unknown date, unless config states its basis
  (§7).
- **The snapshot holds less.** An **implied disposal** relieves the
  difference, seeds first. It has no proceeds and realizes nothing.
- **A blip.** Quantity an implied disposal took that comes back within
  45 days is restored, with its cost and date. A seed an implied
  disposal takes back within 45 days was a trade the snapshot showed
  early. Either way the findings count one blip, not a seed and a
  disposal.

A disposal larger than the book first restores what an implied
disposal took within 45 days, then seeds the rest.

Which snapshots observe:

- A key held at a snapshot observes the quantity its rows sum to.
- A key the account held at its previous snapshot, or traded since,
  observes zero when the account appears without it.
- An account absent from a snapshot observes nothing. Sources leave
  accounts out of snapshots. A wallet of a pooled key that a snapshot
  leaves out holds what it held when it last appeared, moved by its
  trades since. One its trades emptied holds nothing: a source drops
  an empty wallet.
- A snapshot of a sending key taken between a receipt recorded first
  and its departure is not reconciled (§3.4).

### 3.4 Transfers

Shares that move from one account to another keep their cost and their
purchase date, where the engine pairs the two halves of the move. This
section says how it pairs them. A transfer in that nothing pairs opens a
lot of unknown cost and date, unless a ledger row or the config states
its cost (below).

A move one row of the equity-transfer ledger states (DESIGN.md §13.9)
pairs its two legs first, where they name one instrument at sources of
one kind. Every other transfer out and transfer in of the same holding
pair when they are one move, as the returns engine pairs them
(RETURNS-NOTES "Netting and closure"):

- **The same holding** is one where any identity of the two
  instruments agrees: the same ISIN, the same CUSIP, or the same
  instrument id among the sources of one kind (RETURNS-NOTES,
  *Identity*). So shares moved between two brokers pair by ISIN
  whatever their kinds.
- **Days** count calendar days, not hours.

What one move is depends on the asset class and vehicle, each the row's
own where it states one, else the instrument's:

- **A coin** (class `crypto`, vehicle `physical`) can arrive short by a
  network fee, so it pairs by the coin rule the transfer matcher applies
  (SPENDING.md §3, "The matcher"). The smallest shortfall pairs first.
- **Everything else is a security** (a share, an option contract, a fund
  unit, a bond): a share of a fund or trust that holds coins (class
  `crypto`, vehicle `etf` or `fund`), and a class or vehicle wealthdb
  does not state, among them. A security never arrives short. Its legs
  pair within 7 calendar days, on the exact quantity only: 100 shares
  out and 99 in do not. A receipt late on the 7th day after the
  departure still pairs, one on the 8th does not.

Every pair then follows these rules:

- **Across keys** they are a move. The lots leave the giving key by its
  method at the departure, and open on the receiving key with their
  cost and acquisition date at the receipt. A sale on either side
  between the two relieves what that side held. A receipt recorded
  before its departure moves the lots at the receipt. The sender's
  snapshots until the departure still show them, so they are not
  reconciled.
- **Across sources** they are a move as well: the lots leave one source
  and open at the other.
- **Inside one key** (two wallets of one pooled portfolio) nothing
  moves.
- **The quantity both legs hold** moves. A pair the ledger links can
  differ in quantity; one the quantities pair cannot, beyond the coin
  rule.
- **For a coin within the coin rule,** what the receipt falls short by
  leaves as a fee: a disposal of that quantity at its market value. What
  the receipt exceeds the send by opens a lot of unknown cost and unknown
  date.
- **For a security, and a coin beyond it,** the rest on the larger side
  is a transfer nothing pairs, a finding (`unpaired_transfer`), never a
  fee: 100 shares linked to 99 move 99, and the 100th leaves with no
  proceeds.

A transfer in nothing pairs opens a lot of unknown cost and unknown
date. A row of the equity-transfer ledger (DESIGN.md §13.9) that
states a cost basis opens at that cost instead, and a basis config
states for the instrument (§7) costs what neither does. A transfer out nothing
pairs relieves lots with no proceeds.

A source often books the shares a ledger row brings in as a transfer in
of its own, at no value. That is one arrival recorded twice, and the
ledger row stands for both, before anything pairs:

- **The twin** is a transfer in of the same source, account and
  instrument, on the exact quantity. It states no amount or a zero one,
  and no link names it.
- **The window** is the 7 calendar days a security's two legs pair
  within, in either order: the two records of one arrival lie no
  further apart than the two legs of one move.
- **The nearest** such receipt is the twin, the earlier on a tie. One
  twin stands for one ledger row.
- **The ledger row** opens the lot, on its own day and at its cost.
  The twin opens none and pairs with nothing.

A receipt that states a value of its own, or another quantity, is a
receipt of its own. A transfer out the source books beside a ledger
out-row is not a twin: it stays, and pairs or relieves as any other.

### 3.5 Corporate actions

A merger, a split or a spin-off changes what is held without a trade.
Each such corporate action follows the rule its action names. A row
that states none is a reorganization:

| action | the engine does |
|---|---|
| `reorganization` | pairs the account's outgoing and incoming legs of the day (below) |
| `return_of_capital` | lowers the cost of the open lots, pro rata by quantity |
| `cash_in_lieu` | sells the shares for the amount |
| `expiry` | disposes at zero proceeds: the premium is the loss |
| `cash_only` | nothing: a cash-only action |

The reorg legs of one account and day:

- The same leg stated twice (a source with two feeds) counts once.
- One leg out and several in: every lot is shared among the incoming
  instruments by the legs' stated values, else equally, and keeps its
  date. Several out and one in share the new quantity the same way.
  Several on each side pair by the closest stated value.
- Legs out and in of the same instrument (a reverse split stated as
  two legs) scale its lots in place.
- A leg out alone with an amount is a cash merger: a sale for the
  amount. Without an amount its lots leave.
- A leg in alone splits an instrument already held, else opens a
  spin-off: a lot of unknown cost.

### 3.6 Income in kind and fees

Income received in kind, as an asset instead of cash (staking, interest,
rewards), opens a lot at its market value on the day, from `fx_daily`. A
day with no rate within seven days leaves the lot without a cost.

A trade whose action is `third_currency_fee` has its fee valued the
same way.
It is added to the cost of a buy and taken off the proceeds of a sale.
A fee without a rate is a finding (`fee_unvalued`).

## 4. Anchors and splicing

Some banks list the lots an account holds on a day. Those lists correct
the engine's own book. A source that states lots at a snapshot anchors
the book:

- **The check.** The book's lots are matched to the stated lots by
  acquisition date and quantity. The matched quantity and both costs go
  to `lot_anchors`.
- **Kept.** A book that equals the stated lots is left as it is.
- **Adopted.** Otherwise the book becomes the stated lots, and the
  replay continues from them.
- **Waiting.** A sending key's snapshot between a receipt recorded
  first and its departure still states what left. Its anchor waits for
  the next snapshot.

A seed that survives into an anchor is resolved from it. The stated
lots dated on or before the seed's opening, that no costed lot of the
book accounts for, are what the seed was made of. The seed takes their
cost and dates. So does every snapshot back to the seed's opening, or
to the last split, return of capital, move or reorg that reopened it:
a seed stays a seed through those.

A seed a sale relieves is resolved from the sale's stated realized
lots the same way (§5.3). A stated lot without a date resolves no seed.

What stays unresolved stays unknown. Nothing is guessed.

## 5. Output

The engine writes its results to tables of its own. It also fills in
the holdings and the sales a source leaves without a cost.

### 5.1 The ledger

The engine's ledger is six tables. Every pass rewrites the first five
whole and adds its rows to
`lot_runs`:

| table | one row per |
|---|---|
| `lots` | lot the engine opened: its key, opening, acquisition date, origin, quantity, cost and cost origin, method, and closing |
| `lot_disposals` | lot a disposal relieved: when, how much, its kind, proceeds and cost, and the realized lot it made |
| `lot_realized` | realized lot (§5.3), in the shape of `realized_lots`; the view `realized_lots_all` reads both |
| `lot_findings` | seed, implied disposal, blip, resolved seed, skipped snapshot, unpaired transfer, unvalued fee, and a loss sold within 30 days of a purchase of the same key |
| `lot_anchors` | anchor: the book against the stated lots |
| `lot_runs` | pass and source: mode, grain, methods, counts, whether trades are dated by settlement, and the input fingerprint |

A pooled source's lots belong to its portfolio. `lots_at(instants)`
gives the lots open at each instant with what is left of them.

### 5.2 Positions

On a source the engine fills, each holding the source lists without a
cost takes the engine's figures. On a fill source, every observation
writes its book onto the position rows of its snapshot that state no
basis:

- `book_value` the complete cost basis, stamped `rebuilt/<method>/<fees>`;
  both stay NULL while any part is unknown;
- `book_value_known` the cost of the lots that have one;
- `quantity_without_basis` the quantity in lots that have none;
- `open_lots` the lot count.

The rows of a pooled key share its book pro rata by quantity, a wallet
the snapshot leaves out keeping its share (§3.3). The row holding most carries
the lot count, so the counts add up. A sending key's snapshot taken
between a receipt recorded first and its departure gets what the book
holds: the quantity that already left has no basis there.

### 5.3 Realized lots

A sale with known proceeds gets one realized lot for each lot it took
shares from. On a stated source, each sale gets one realized lot
instead, against the cost basis its position states (below). In detail,
a disposal that realizes (a sell, a fee or spend at market value, a cash
merger, cash in lieu, an expiry) with known proceeds writes one
`lot_realized` row per lot it relieved:

- `document_kind` `engine`, `realized_lot_external_id` the sale's id,
  `#`, and the lot's id; `transaction_external_id` the sale's;
- the quantity, proceeds, cost, acquisition date and term; the gain is
  proceeds less cost;
- `disposal` what it realized, NULL for a sale.

It is primary unless the source documents its transaction: a stated
primary lot of its tax year sits on its account, or on another account
of its portfolio (`documented_txns`). That is the test the gains
reports count a sale documented by (GAINS.md §6), so a sale is never
both. It does not ask for the instrument, because a document can name
a security by its CUSIP where the trades use its ticker. The engine's
row stays beside the stated one, for the check (§9).

On a stated source the engine replays nothing and writes one row per
sale instead, against the cost basis the position states as of the last
snapshot before the sale: the proceeds, less any fee whose row names
the sale (`fee_for`), against that basis pro rata by quantity where the
sale and the position both state one. A sale that states no quantity
takes what of the basis the earlier such sales of the holding left: an
SPV's payout takes the whole stake's basis, a later tranche of the same
exit none. Its id is the sale's and `#stated`; it carries the
position's stamp and acquisition date. A sale of a holding no snapshot shows before it
writes nothing, and the gains reports count it as undocumented.

The stated lots of the sale itself resolve a seed it relieves (§4):
those naming its instrument within two days of it, on its own account
first, then on the other accounts of its portfolio. A CUSIP counts as
the ticker where the source's instruments link the two and no key uses
the CUSIP itself.

Wash sales are not applied. A loss the engine realizes within 30 days
of a purchase of the same key is a `wash_sale_window` finding.

## 6. Per-source policies

Each kind of source reports its trades its own way. Its policy holds
what the engine knows of its feed: its mode and grain, what its fees
mean, whether its trades are dated by settlement, and the instruments
that are never keys (`lots.Policy`). The code that reads the kind (its
adapter) states the actions of its rows (§3.1).

- **cointracking.** Pooled per portfolio: coins sweep between wallets on
  arrival, so a wallet holds no lots of its own. Fees included: the
  amounts are net of a trade's fee in either of its own currencies, so
  the cost holds it and nothing is added. A fee in a third currency is
  valued and added (`third_currency_fee`). A fiat ticker is never a
  key. The action is CoinTracking's type, which tells a deposit from an
  airdrop:

  | CoinTracking type | action | the engine reads |
  |---|---|---|
  | Deposit, Income (non taxable) | `in` | a transfer in |
  | Withdrawal, Expense (non taxable) | `out` | a transfer out |
  | Staking, Reward / Bonus, Income, Airdrop, Airdrop (non taxable), Gift / Tip | `income` | income in kind |
  | Other Fee | `fee` | a fee disposal |
  | Spend, Other Expense | `spend` | a spend at market value |
  | Lost, Stolen | `lost` | lots that leave with no proceeds |
  | Gift, Donation | `gift` | lots that leave with no proceeds |
  | `Income (non taxable)`, `Other Expense` with the comment "Dust Sweeping" | `acquired`, `converted` | a dust sweep: the dust sells and the coin is bought at market value |

- **fidelity**, which also reads the svb collector's sources. Fees
  unknown: the statements do not say whether commission is in an
  amount. Dated by settlement: a row's date is its settlement or
  effective date, so a term near the one-year line can be off. A
  corporate action reads by the action its description opens with. An
  option leg ("PUT (XYZ)", "CALL (XYZ)"), which the statements book
  on the underlying's key, moves no lot of the stock (`ignore`). The
  core money market fund is cash, and no key.
- **schwab.** A corporate action reads by its stated action, else its
  description; rights redemptions, litigation proceeds and option
  exchanges move no lot (`cash_only`). A trade that moves no cash (a
  "System transfer") moves no lot either (`ignore`).
- **ubs, swissquote, viac, trumpaccount, practice.** Shadow, at the
  average method. They state an average cost and no lots, and a gap in
  a history would fill with seeds of unknown cost. `gains check`
  compares the ledger with the stated cost (§9).
- **carta, equityzen, angellist, manual.** Stated. Their basis is
  capital paid in, which no lot book describes: an exercise, a buy-in,
  a capital call. A sale realizes against it (§5.3). An SPV's payout is
  its sale; a fund's distribution is not. A manual holding's exit is the
  `exits.csv` row of its collector.

## 7. Config

The `lots` block of wealthdb.cfg picks the method, changes how the
engine treats a source, and states a cost no trade shows (DESIGN.md
§5.1):

```json
"lots": {
  "method": "fifo",
  "missing_basis": "ignore",
  "sources":    { "<source>":       { "method": "hifo", "mode": "fill", "grain": "portfolio" },
                  "<other-source>": { "mode": "stated" } },
  "basis":      [ { "source": "<source>", "account": "<account-id>", "instrument": "<instrument-id>",
                    "per_unit": 0.25, "acquired": "2020-01-15", "note": "…" } ],
  "portfolios": { "<source>": { "<portfolio-id>": { "method": "lifo" } } },
  "accounts":   { "<source>": { "<account-id>": { "method": "lifo" } } }
}
```

`basis` states the cost basis of an instrument's lots the engine opens
without one in a source: a seed, a receipt nothing pairs, a transfer in
with no ledger cost. Shares that reach a custodian from a transfer
agent arrive with no cost. The lots the custodian states later often
give it. Each lot costs quantity × `per_unit`, in
the instrument's currency, and takes `acquired` as its acquisition
date when it has none, so its term is right. `account` scopes a rule
to one key account; absent, it covers the source. A lot so costed
carries the cost origin `config`. A trade's cost, a ledger cost and a
stated lot are never replaced.

The method in force for a key is its account's, else its portfolio's,
else its source's, else the source kind's own (`average` for the shadow
kinds), else the global one. A pooled key has no account. A method
change replays on the next pass. The replay is deterministic: the same
data and config give the same ledger, lot ids included.

`missing_basis` is the readers' default (§8). Every source id must name
a configured source.

## 8. A missing cost basis

Where a cost is unknown, the ledger holds no value (NULL). [GAINS.md §8](GAINS.md#8-a-missing-cost-basis)
says how the readers count it.

## 9. The check

`wealthdb gains check [FROM [TO]]` compares the engine's figures with
what the sources state, per account, in the output currency:

- **realized**, per account and tax year: the sales both the engine
  and a stated primary lot cover, on the instruments both name, where
  the two cover the same quantity and the engine knows every cost.
- **positions**: at each account's active snapshot at the window's
  end, where that falls in the window, the positions that state a cost
  basis where the engine's open lots hold the same quantity, each with
  a cost. A shadow source is checked here.
- **anchors**: the anchors the engine adopted, with the quantity its
  lots matched and both costs.
- **handover**: lots that moved in from another source, with the cost
  they carried against the receiving source's first stated cost basis,
  pro rata by quantity.

A delta is a finding, not a failure. Custodians relieve FIFO unless a
specific lot was chosen, so a realized delta says which lots the
custodian sold. A positions delta says where the source's own cost
and the trades disagree: a fee the amounts leave out, a corporate
action read differently, a seed the history cannot explain.

## 10. Cost

A replay is linear in its events for `fifo`, `lifo` and `average`, and
grows with the log of a key's open lots for `hifo` and `lofo`:

- Each lot is used up once, and each disposal leaves at most one lot
  partly used, so relief work over a run is bounded by lots plus
  disposals.
- Undated lots keep a queue of their own, so a seed or a receipt joins
  the book in O(1).
- Lots that arrive together (a move, a reorg, a restored blip) merge
  with the book in one pass. A restored blip reopens the lots that
  left, so it adds no rows.
- A split, a return of capital or an anchor closes and reopens the
  book in one sweep.
- A snapshot reads the book's running totals; one that holds less takes
  the latest seeds off a stack.
- The feed finds a sale's stated lots and a transfer's partner by
  searches bounded by their windows.

The ledger is the size of the history, not of the snapshots.

The test suite holds the engine to a million events, with a hundred
thousand lots open at the end, in under ten seconds and a gigabyte
(`TestMillionEventsBudget`). Every table goes into the database column
by column in one statement per hundred thousand rows, and no ledger
table carries an index to slow the rewrite.

## 11. What the engine does not do

- Short positions and written options: an instrument the source ever
  holds short is no key.
- Wash sale adjustments (§5.3).
- A spin-off's allocation of cost: the new shares open at unknown cost.
- Cash in lieu that states no quantity: the fraction leaves at the next
  snapshot as an implied disposal.
