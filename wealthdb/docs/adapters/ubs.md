# UBS adapter

The adapter projects two UBS silver SQLite databases into the
canonical gold schema:

- `ubs-psn`: the daily SDFI and SWIFT MT report feed, delivered over
  SFTP.
- `ubs-web`: the netbanking scrape. It holds live snapshots, the
  account-statement export, statements reconstructed from the PDF
  archive, cards, mortgages and the portfolio transaction list.

It implements the `silver.Connection` interface of
[../DESIGN.md](../DESIGN.md) §6. With both subsources configured, the
orchestrator (`merge.go`) splices them:

- Statements reconstructed from PDFs fill the dates before PSN starts
  (§9).
- The live web feed emits dimensions before PSN starts.
- PSN emits dimensions and facts from its start on.
- Cards, mortgages and the portfolio transaction list come from the web
  feed on every day. PSN carries none of them.
- The transaction stream emits each booking once across the feeds
  (§7).

## 1. Silver sources

- Upstream feeds:
  - PSN: [`ubs-psn`](../../../collectors/ubs-psn/).
    Silver schema: the collector's [migrations](../../../collectors/ubs-psn/migrations).
  - Web: [`ubs-web`](../../../collectors/ubs-web/).
    Silver schema: the collector's [migrations](../../../collectors/ubs-web/migrations).

## 2. Identifier conventions

| Field | Source | Notes |
| --- | --- | --- |
| `relationship_id` | UBS server id (`SFTPCHxx`, `SFTPCHyy`, ...) | One per banking relationship under the SFTP login. Stored on the gold `accounts` row. The config's `relationships` pairs it with the web feed's `banking_relationship_id` ([../DESIGN.md](../DESIGN.md) §5.1). |
| `account_external_id` | IBAN for a cash account; PSN's safekeeping id for a safekeeping account | A portfolio's overlay account is `<portfolio>:overlay` (§3, §9). |
| `instrument_external_id` | ISIN | SDFI states one for every instrument. |
| `transaction_external_id` | the silver row's id | PSN: `mt515:<SEME>` for a trade confirmation, `mt940:<account>:…` for a statement line. Web: `<Transaction no.>@<account>` for an export row, `stmt:<hash>` for a statement reconstruction, `ptx:<ref>` for the portfolio transaction list. Rows the adapter derives: `mirror:<event id>`, `<event id>:cash`, `<id>:tax` beside a dividend booked at its gross, and `<event id>:cash:tax` beside a cash leg (§7). |

## 3. Coverage matrix

PSN silver:

| Silver table | Gold target | Notes |
| --- | --- | --- |
| `schema_meta` / `dump_runs` | meta only | Read by `Status` and `ChangeWindow` (§8). |
| `account_holders` | — | Not an account. The holders' names tell a conversion between own accounts from a payment abroad (§7). |
| `cash_accounts` | `accounts` (kind `cash`) | IBAN as `account_external_id`. |
| `cash_accounts.payload.BookBalAmt` | `cash_balances` (kind `closing`) | See below. |
| `safekeeping_accounts` | `accounts` (kind `safekeeping`) | PSN's safekeeping id as `account_external_id`. `AcctSubTypeDesc` gives `management_style`. A named mandate is a portfolio whose safekeeping account states an `AcctDesc`. Its cash and overlay accounts take its style as it stands on each day. |
| `portfolios` | `portfolios` | `PrtflId` as `portfolio_external_id`. |
| `instruments` | `instruments` | §4 derives the `(asset_class, vehicle)` pair. |
| `holdings` | `positions` | One securities holding per row. The book value is the MT535 BOOK amount (§12). |
| `cash_balances` | `cash_balances` | One to one; UBS `balance_kind` carries over. From the MT940 statement feed. |
| `fx_rates` | `fx_rates` | Base and quote currency as silver states them. The mid rate is the first period's `MiddleRate`. |
| `forward_contracts` | `positions` `(foreign_exchange, forward)`; `instruments`, `fund_compositions`, `fund_lines` | On the portfolio's overlay account. `contract_external_id` is the `position_key`. An open forward is an instrument, and its legs are its composition (§14). |
| `events` | `transactions` | §5 maps the kinds. §7 adds the derived rows. |
| `option_contracts`, `money_market_contracts`, `otc_contracts` | — | Not projected. |
| `pending_securities` | — | Mostly "no activity" markers (`ACTI//N`). Not projected. |
| `portfolio_performance` | — | Monthly TDPOPF analytics. Not projected. |
| `cash_account_pricing` | — | Service-charge and interest bookings (TDCAPI). Not projected. |

Web silver:

| Silver table | Gold target | Notes |
| --- | --- | --- |
| `accounts`, `portfolios`, `positions` | `accounts`, `portfolios`, `instruments` | Accounts and portfolios before PSN starts. The web feed's instrument descriptions read better than PSN's names; the latest snapshot's wins. Live positions reach gold as `payload.web` on PSN's position rows, and their `Rating` as `rating_sp` there. |
| `transactions` | `transactions` | §5, §7. |
| `mortgages`, `historical_mortgages` | `accounts` (kind `mortgage`) + a negative `mortgage` position | No PSN cut: PSN carries no mortgages (§9, *Mortgages*). |
| `historical_position_snapshots`, `historical_cash_balances` | `positions`, `cash_balances` | §9. The positions also feed the valor index and road 3 of a dividend's security (§7). |
| `statement_overview_totals` | `positions` | The USD copy's precious-metals total, one position per date and portfolio (§9). |
| `card_accounts`, `card_invoices`, `card_transactions` | `accounts`, `cash_balances`, `transactions` | §10. |
| `portfolio_transactions` | `transactions`; `realized_lots` | A managed portfolio's securities settlements, booked on the cash account that paid (§11). Its sales with a realized P/L are also realized lots (§12). |
| `statement_trades` | `realized_lots` | The trade list a Statement of Assets prints (ubs-web DESIGN.md §3.10). Each sale is a realized lot with the cost it drew on (§12). |
| `advices` | `positions.book_value` | The capital calls are the paid-in basis of a private-markets fund's units (§12). Contract notes are not read. |
| `account_rates` | `cash_balances.payload` | The netbanking's credit interest (ubs-web DESIGN.md §3.11). A capture's conditions go on the account's balances at the newest instant at or before it, as `interest_rate` (one tier) or `interest_tiers` (several), with `interest_valid_from` and `interest_side`. The rows of one `valid_from` day are one schedule; a capture of several days states one `interest_conditions` entry per day. No balance is added. The debit side is not read. An account with no row states no rate. The load window starts at the new dump, so a `--only rates` dump's conditions reach gold on the next `wealthdb reload ubs`. |
| `private_market_reports`, `private_market_report_lines` | `exposure_reports`; `fund_compositions`, `fund_lines` | A private-markets fund's split by region and sector, and its composition, from its quarterly reports (§13). |

**The MT940 feed is delivered per account.** An account is in scope
for statements or it is not, and one that is not receives none on any
day. §7 describes what follows for transactions.

**The book balance fills the rest.** The account master data states a
daily book balance for every cash account (`appendBookBalances`).

- It is the closing balance. Wherever the two feeds overlap it equals
  the MT940 closing figure to the cent. It matches neither the opening
  nor the available one.
- It is signed at the source, so no credit/debit indicator applies.
- An (account, currency, day) the statement feed already emitted is
  skipped, so the pass only adds.
- Its payload is the account's record, with the record's interest
  conditions added under the stated-rate keys (YIELD.md §3):
  - up to four tiers per side, each numbered by its column. A tier past
    the first counts only when the column before it has a limit between
    0.005 and 1e14.
  - the day each side holds from.
  - the term's end, unless the account is open-ended (year 9000 or
    later).
  - the day count.
- The netbanking's conditions do not land on a balance whose record
  states tiers.

## 4. `(asset_class, vehicle)` derivation for `holdings`

`silver.holdings` has no taxonomy column. The adapter looks up the
holding's ISIN in `silver.instruments` and reads the ISO 10962 CFI code
(`InstrCtgyCFI` in the SDFI payload). Where the CFI is empty, it falls
back to UBS's internal `UacAsstClsCd` bucket: the non-listed custody
items (metal-deposit receipts, private-market fund interests) carry no
CFI but do carry a UAC code. `taxonomyPairForInstrument` derives the
pair ([../TAXONOMY.md](../TAXONOMY.md)):

- the CFI's first character picks the vehicle;
- the exposure comes from the CFI, the `UacAsstClsCd` bucket and the
  instrument name together.

| CFI category (first char) | Gold `(asset_class, vehicle)` |
| --- | --- |
| `E` Equities | `(public_equity, stock)`. Group `EY` (tracker and actively managed certificates) is `(public_equity, structured_product)`, or `(foreign_exchange, structured_product)` when the name reads currency-linked (`currencyLinkedRe`: "currency", "FX", "forex", "dual currency"). |
| `C` Collective investment | Vehicle `etf` for group `CE` (ISO 10962:2015 ETFs), else `fund`. The exposure is read from the name: crypto → `crypto`, bullion → `metal`, bond keywords → `fixed_income`, else `public_equity` (`silver.RefineETFExposure`). A `fund` whose name reads money market is `cash` first (`silver.FundExposure`). A fund's `UacAsstClsCd` overrides the name read: `0100` (Liquidity) → `(cash, fund)`; `0400` (Hedge funds & private markets) → `privateMarketsPair` ("infrastructure" → `(infrastructure, fund)`, "hedge" → `(hedge_fund, fund)`, else `(private_equity, fund)`). |
| `D` Debt | `(fixed_income, bond)` |
| `R` Entitlements (rights) | `(public_equity, right)` |
| `O` Listed / `H` non-listed and complex options | `(public_equity, option)` |
| `F` Futures | `(public_equity, future)` |
| `J` Forwards | `(foreign_exchange, forward)`. The forward wrapper pairs only with FX in the taxonomy. |
| `S` swaps · `I` spot · `K` strategies · `L` financing · `T` referential · `M` others · unrecognized | `(other, other)`. These are not custody holdings. `T` is reference data (UBS's per-currency reference rows carry `TC…` codes). |
| empty CFI | The `UacAsstClsCd` fallback (`taxonomyPairForUAC`): `0100` → `(cash, fund)`, `0300` (Equities) → `(public_equity, stock)`, `0400` → `privateMarketsPair`, `0600` (Precious metals & commodities) → `(metal, physical)`, anything else → `(other, other)`. |

### Latest-known-instruments lookup

The UBS silver loader writes an instruments row only when the SDFI
payload changes. So most snapshots carry no instruments row for a given
ISIN, and a same-snapshot lookup would miss. The adapter builds one
`map[isin]meta` from the most recent instrument row in the whole silver
and uses it for every holding. Instrument metadata (name, CFI category)
does not change in practice, so one snapshot of staleness is harmless.

### MT535 SWIFT-tag parsing

Each `holdings.payload` carries the raw MT535 fields under
`payload.fields.{"19A","93B","35B",...}`. Each tag is an array of raw
SWIFT subfield strings. `mt535.go` decodes two of them:

- **`93B`**, the quantity: `:<qualifier>//<format>/<value>`.
  - The qualifier is `AGGR` (aggregate), `AVAI` (available), `NAVL`
    (not available), `AWAS` (awaiting settlement) and others.
  - The format is `UNIT` (shares, contracts) or `FAMT` (face amount,
    for bonds).
  - The adapter takes `AGGR`, else `AVAI`.
- **`19A`**, a money amount: `:<qualifier>//<CCY><value>`.
  - The qualifier is `HOLD` (market value), `BOOK` (book cost), `ACRU`
    (accrued interest) and others.
  - A holding usually states `HOLD` twice: in the position's currency
    and in the relationship's reference currency (CHF).
  - The adapter takes the `HOLD` entry in the instrument's currency,
    else the first `HOLD` entry.

A SWIFT amount uses a comma as the decimal separator. A trailing comma
ends the amount: `1500000,` is `1500000` and `150,123456` is
`150.123456` (`parseSwiftDecimal`).

A holding whose fields are empty or malformed leaves those gold columns
NULL. One bad payload does not fail the load.

## 5. `events.kind` mapping

The collector writes three kinds to `silver.events`. They map to gold's
`kind` as below. Any other kind books as `other`.

| UBS | Gold | Adapter notes |
| --- | --- | --- |
| `cash_movement` | `deposit` / `withdrawal` / `fee` / `interest` / `tax` / `dividend` / `buy` / `sell` / `fx` | From the MT940 `:86:` narrative, with the `:61:` type code as a floor (§6). A deposit or withdrawal whose same-day mirror books on another own account carries the conduit verdict in its payload (same-day offset veto, `buildSameDayOffsetVeto`). A converted movement (`/OCMT/`) whose other account the feed does not speak for gets a counter-leg, `mirror:<event id>` (§7). A dividend line whose confirmation states its gross reads the gross, with the tax withheld beside it as `<event id>:tax`. A reversal of a dividend credit is a dividend reversal (§7, *Dividends: the security and the gross*). |
| `trade_confirmation` | `buy` or `sell` | MT515 payload `side`, which the collector reads off the order's business function (`:22H::BUSE//`). A market trade names the holder's role (`BUYI` / `SELL`, folded to `BUY` / `SELL` at load). A fund order names the operation (`SUBS` subscribes, `REDM` redeems, kept verbatim). Dated to the trade day, not the settlement day. Booked against the settlement's cash account, resolved to its IBAN (`cashAccountIBANs`). The MT940 line for the same settlement drops (§7, *A trade on two PSN rails*). A cancellation books nothing and withdraws the confirmation it names (§7, *A trade's message function*). |
| `corporate_action_confirmation` | `corporate_action` | MT566. A cash dividend (`DVCA`) or interest (`INTR`) paid into a cash account the MT940 feed does not speak for is also booked on that account as `<event id>:cash` (§7). A dividend's confirmation also names the security and the gross of the MT940 line it pairs with (§7, *Dividends: the security and the gross*). A cancellation or a reversal books no money and withdraws the confirmation it names (§7, *The message function*). Every confirmation keeps its marker row. |

### `ubs-web` booking types

`webKind` (`web_kind.go`) classifies the web silver's
`description_kind`. That is the statement PDF's printed booking type,
or the export's `Description2` label.

- It matches the whole type, case-insensitive, so the two eras'
  spellings (`CREDIT` / `credit`) land together.
- A `<base>;Reversal` suffix is stripped, and the row takes the kind of
  the booking it reverses.
- On an export row whose booking-type column is empty or holds a
  reference, the first segment of the promoted counterparty stands in
  (`webKindHint`). Such rows carry the product there. A `;Reversal`
  suffix on the reference stays on the stand-in, so the row still reads
  as a reversal. A statement row, an advice, and an export row whose
  type is a known one keep their own type.

| Booking type (any case) | Gold `kind` |
| --- | --- |
| Income and cost types (`DIVIDEND`, `COUPON`, `INTEREST CALCULATION BALANCE`, `CUSTODY PRICE`, `UBS ADVICE`, …) | `dividend` / `coupon` / `interest` / `fee` |
| `UBS MANAGE`, `CAN UBS MANAGE`, `REC UBS MANAGE` | `fee` |
| FX types (`FOREX SALE`, `PURCHASE FX SPOT`, `SALE FX FORWARD`, `SALE FROM FX SWAP`, …) | `fx` / `fx_forward` / `fx_swap` |
| `BUY`, `SECURITIES PURCHASE` / `SELL`, `SECURITIES SALE` | `buy` / `sell` |
| Securities settlements (`SHARE`, `MUTUAL FUNDS`, `STRUCTURED PRODUCTS`, `CAPITAL CALL`, `CASH DISTRIBUTION`, …) | `buy` / `sell` by cash direction |
| `PAYMENT UBS TWINT`, `DEBIT UBS TWINT` | `withdrawal` |
| `CREDIT UBS TWINT`, `REVERSAL UBS TWINT` | `deposit` |
| (other, `ORDER` among them) | `deposit` / `withdrawal` by the column the figure sits in; `other` when neither or both are set |

Two types need a note:

- **`UBS MANAGE`** is the discretionary mandate's periodic management
  charge. The bank bills it to the mandate's cash account at each period
  end. Like the other charges it names the product, with no instrument,
  quantity or price. `CAN UBS MANAGE` cancels a charge and `REC UBS
  MANAGE` re-bills the corrected figure. The cancellation's inflow
  survives because the statement era prints it as a negative in the
  debit column, which `webReversal` reads.
- **`ORDER`** is a payment order, not a securities order. Its rows have
  no quantity, no price and no instrument, and the narrative names the
  party paid. It often pays another account of the same relationship,
  possibly in another currency, whose side books a plain `CREDIT`. It
  is the statement era's form of the export's `payment order` /
  `e-banking payment order` / `special payment order`, and it takes the
  direction as those do.

The kind follows the type, not the column. The silver row carries an
unsigned figure in a debit or a credit column. A trailing-minus figure
on a statement stays negative. `ApplyCanonicalSign` orients the net
amount by the kind, so a reversal keeps its inflow whichever column
printed it.

A deposit or withdrawal read from the PDF archive then passes the
external-flow test (`pdfCashIsExternal`). Such a row is a statement row
or a payment advice (`source` `payment_advice_pdf`; an older silver
marks the advice in `document`).

First, a move between the relationship's own accounts and mandates is
internal (`pdfInternalTransfer`). It is a statement row under a booking
type that moves cash, or a payment advice, whose narrative lines carry
one of the transfer or mandate words (`UEBERTRAG`, `UMBUCHUNG`,
`MANDAT`, `MANAGE`, `PORTFOLIO`, `REDUK`, `REDUCTION`, `INCREAS`). No
later rule can make it external.

The rail promotion is era-gated:

- In the MT940 era, the TWINT credit and reversal count as arrivals,
  beside `CREDIT`, `E-BANKING CREDIT` and `SALARY PAYMENT`. The TWINT
  payment and debit count as outbound rail payments.
- In the deep era, both directions stay internal, as every rail booking
  does there.

## 6. MT940 `:86:` narrative parsing

A `cash_movement` event (an MT940 `:61:` line) carries a free-text
narrative in the `:86:` continuation. The adapter reads three things,
in order:

1. **The narrative.** It decides wherever it says something a reader
   can place. It is the only witness that tells a transaction tax from a
   custody price.
2. **The `:61:` type code**, a floor read only where the narrative says
   nothing placeable. An entry the bank wrote no narrative for arrives
   as a bare booking code. Without the floor, the cash leg of a trade
   settling that way would read as a plain withdrawal: spending would
   count it as money leaving, and returns as external capital.
3. **The direction**: `deposit` or `withdrawal`. The raw narrative stays
   in the payload.

| Narrative | Gold `kind` |
| --- | --- |
| names the stamp duty anywhere, as a whole phrase (`DROIT DE TIMBRE`, `DROITS DE TIMBRE`, `TIMBRE DE NEGOCIATION`, `STAMP DUTY`, `STEMPELSTEUER`, `STEMPELABGABE`, `UMSATZABGABE`), or is the bare word `TIMBRE` | `tax` |
| first word `INT` / `INTERESTS` / `INTERETS` / `ZINSEN` | `interest` |
| first word `COMM` / `COMMISSION` / `FRAIS` / `GEBUEHREN` / `FEE` / `FEES` | `fee` |
| first word `IMP` / `IMPOT` / `STEUER` / `TAX` | `tax` |
| first word `DIV` / `DIVIDEND` / `DIVIDENDE` | `dividend` |

| `:61:` type code | Gold `kind` |
| --- | --- |
| `NSEC` | `buy` (debit) or `sell` (credit) |
| `NFEX` | `fx` |
| `NDIV` | `dividend` |
| `NINT` | `interest` |
| `NCHG`, `NCOM` | `fee` |
| `NTAX` | `tax` |

- `NRTI` is a returned item, not interest, and is not mapped.
- A reversal, marked `RC` or `RD` in the credit/debit field, skips the
  floor. Its type code names the booking it reverses, not the reversal.
  Read as that kind, a reversed trade (`NSEC`) or conversion (`NFEX`)
  would count as a second one to every pass that reads trades or
  conversions. So the narrative decides, else the direction.
- The one exception is `NDIV` on an `RC`: the bank taking back a
  dividend. It reads as a dividend reversal (§7, *Dividends: the
  security and the gross*).
- The mark gives every line's sign, whatever kind it reads as
  (`markSigned`). A `C` and an `RD` (a returned payment) bring money in.
  A `D` and an `RC` (a credit taken back) take money out. A line with no
  mark is signed by its kind. So the stream, the reconcile table and the
  offset veto read one sign.
- An `NSEC` line whose trade the MT515 rail also confirms never reaches
  the floor. The reconcile table (§7) drops it in favor of the
  confirmation, which names the security.

## 7. Transactions across the feeds

Four kinds of record state the cash ledger:

| Era | Silver rows | Ids |
| --- | --- | --- |
| Statement reconstruction | `ubs-web.transactions`, `payload.source = "account_statement_pdf"` | `stmt:`, a content hash of the printed row |
| Account-statement export | `ubs-web.transactions`, no `payload.source` | UBS's "Transaction no." |
| Payment advice | `ubs-web.transactions`, `payment_advice_pdf` marker | UBS's "Transaction no." |
| PSN | `ubs-psn.events` | `mt940:`, `mt515:`, … |

Their time ranges overlap and their id spaces are disjoint. The adapter
adds records of its own: a conversion's other leg and a corporate
action's cash leg (*The accounts the feed does not speak for*). The
portfolio transaction list states a managed portfolio's trades once
more (§11).

### The reconcile table

One ordered table of rules decides which record of a booking gold keeps
(`reconcile.go`). Each record is read once and is a candidate. Each
rule names the records that lose and the records that win, a key the
two share, and how many losers one winner takes. A rule reads only the
candidates the rules before it left standing.

| # | Rule | Loses | Wins | Key | Match |
| --- | --- | --- | --- | --- | --- |
| 1 | split legs over their movement | statement | — | a leg `<id>#1` stands | authority |
| 2 | web over advice | advice | statement, export | account, currency, column, magnitude, the same value or booking date | first free |
| 3 | the cut | statement, export, advice | — | PSN start, account covered | authority |
| 4 | leg over export | export, advice | cash leg | booking | 1:1 |
| 5 | export over statement | statement | export | booking | 1:1 |
| 6 | feed over statement | statement | feed, mirror, cash leg | booking | 1:1 |
| 7 | feed over web by number | statement, export, advice | feed | account, bank number | any |
| 8 | web over mirror | mirror | statement, export, advice | booking (deposits and withdrawals) | any |
| 9 | confirmation over settlement line | feed `NSEC` or `NMSC` | MT515 | settlement | 1:1 |
| 10 | settlement over list | list row | statement, export, advice, MT515, feed | cash account, currency, day | 1:1 |

- **The keys differ** because the rails state one booking differently.
  The booking key is signed cents (*Statement copies*). The settlement
  key is a figure and a direction on the day the cash lands (*A trade
  on two PSN rails*). The list states a value no cash record shares,
  so its key has no amount (§11).
- **1:1 counts.** N winners take at most N losers, so a second equal
  booking survives. Pairs go in id order. Rules 9 and 10 take their
  losers in the order the silver lists them.
- **Any** drops every loser while one winner holds the key.
- **First free** takes the advices in id order. Each goes to the first
  ledger row by id that states its movement on the same value date or
  on the same booking date, and that no earlier advice took.
- **No rule pairs two records of one kind.** Two identical payments on
  one day are two bookings.
- **The whole silver**, unwindowed. Whether a booking is recorded twice
  depends on silver's contents, never on the slice a load covers.
- Rule 4 has an exception: where the leg reads no gross and its export
  copy states one, the leg goes and the copy stays.
- A statement can print a batch of payments whole where another lists
  them, and the parser splits the listed batch into legs under the
  movement's id. Rule 1 keeps the legs.
- An advice states one movement and nothing else. Rule 2 keeps the
  ledger's row where it holds that movement: the figure in the same
  column, the magnitude equal to the cent. The export signs its cells
  and the printed eras do not, so the column gives the direction.

A rule removes records. It never changes an amount, a date, a kind or
an id. Text moves only downward: the survivor takes each column it left
empty or bare from the copies it replaced.

### Transaction text columns

Gold's `transactions.description`, `counterparty` and
`provider_category` (gold migration 0038) are a projection of text
only. Each emitter settles ids, dates, accounts, instruments, kinds,
signs and amounts first, and never reads the text it then attaches. So
the text cannot move a row's kind or amount (`text_columns_test.go`
pins the other columns byte for byte).

**Export rows** (`Description1/2/3` in the payload):

- `counterparty`: silver's `counterparty` column, the first
  `;`-segment of `Description1`. That is the payee, or the security
  caption on a securities row. A payee the bank cut at its line width
  is joined to the name's remainder (below). Two exceptions:
  - A booking type the bank filed without a payee is refused.
  - On a charge the bank bills for itself, the counterparty is the
    bank. These are custody, advice, safe box, the service-price close,
    an interest calculation, and the mandate management charge with the
    pair that corrects it. The booking type names the charge. Where that
    column is empty or holds a reference, the narrative's first segment
    does. A depositary's pass-through and a third-party charge keep the
    promoted text.
- `provider_category`: the booking type, `description_kind`
  (`Description2`: `Dividend`, `e-banking payment order`, …). A
  `;Reversal` suffix stays.
  - A message typed on the order comes before the type
    (`THANKS; e-banking payment order`). So the column splits at its
    last `; `, and the trailing part is the type.
  - A card-booked entry puts the card's number and expiry in that slot
    (`<number>-<check> MM/YY; ATM Withdrawal`). It is recognized whole
    and dropped (§10.7).
- `description`: the `Description1` caption without its ISIN tail.
  Gold's name lookups key on it. Without a caption: the booking type,
  then `Description3`.

**Statement rows** (`payload.source = "account_statement_pdf"`):

- `counterparty`: silver's `counterparty` column, the first
  continuation line, joined to a name's remainder like an export
  payee (below). None when that line is the turnover-total line
  (below). The bank on the booking types it bills for itself.
- `provider_category`: `description_kind` verbatim, the printed booking
  type (`E-BANKING PAYMENT ORDER`, `FEES`, …).
- `description`: the booking type, then every `payload.continuation`
  line in order, without the turnover-total line.

**PSN rows:**

- MT940 `cash_movement`:
  - `counterparty`: the bank when the `:61:` type is `NCHG` or `NCOM`
    (a charge it levies for itself), never on a reversal. Otherwise
    none: the `:86:` narrative has no structured payee, and none is
    parsed from the free text.
  - `provider_category`: `payload.txn_type` verbatim, the `:61:` type
    code (`NTRF`, `NMSC`, …).
  - `description`: the `:86:` narrative (`payload.narrative`), line by
    line.
- MT515 `trade_confirmation`: `description` is
  `payload.security_name`.
- MT564/566/568 `corporate_action_*`: `description` is `payload.caev`,
  the ISO 15022 event code.

**Composition.** `silver.JoinText` joins the parts in the order listed.
Each part is trimmed, empty parts drop, and the rest join with `"; "`,
the separator UBS puts between the lines of a `Description1`. A row
whose only text is a bare booking code reaches gold as that code. A row
with no text stays NULL. Nothing is inferred or paraphrased.

**The memo.** A payer's message is not a part. The adapter emits it as
the change's `Memo`. The gold writer stores it after the composed
narrative, behind `canonical.DescriptionMemoSeparator` (a spaced em
dash). So the payee leads, and the merchant signature stops at the
separator ([../SPENDING.md](../SPENDING.md) §4): a payment keys the
same with or without a message. A reference-led order
(`<reference>; order`) splits the same way: the reference is the memo
and `order` the type. Such rows without a caption all share the key
`ORDER`, which candidacy refuses as the bank's own filing
([../SPENDING.md](../SPENDING.md) §5).

**The statement's period summary.** Before its closing balance an
Account Statement prints `Turnover total <debits> <credits>`. The line
has no date, so the collector's parser attaches it to the booking
before it. At a period close that is the service-price or interest
line (`BALANCE CLOSING OF SERVICE PRICES`, `INTEREST CALCULATION
BALANCE`), which reaches silver with a figure of `0.00` and the totals
as its only narrative.

- The adapter drops every statement row with an amount of exactly
  zero: it moves no money, whatever its booking type says (a period
  close, a low booking amount). Silver keeps it as printed.
- It drops an advice row of amount zero whose only narrative is the
  turnover-total line (`isStatementSummary`).
- The export prints the same marker as a zero-amount `Balance closing
  of service prices` row without a booking type. It is dropped the same
  way (`isServicePriceClose`).
- The adapter logs one count of every zero-amount row it drops. The
  adapter interface carries no per-source diagnostics.
- With a non-zero figure the same booking types are a real fee or
  interest booking, and the row stays. Its description is the booking
  type alone and its counterparty is the bank. The provider tier places
  it from the type (`BANK_FEES_*`).
- The line is stripped from every statement narrative it attaches to
  (`bookingLines`). Behind a payment order it trails the payee, and the
  payee stays.
- `isTurnoverTotalLine` matches the two words, any case, followed by
  figures and nothing else.

**A payee cut at its line width.** The bank holds a party's name and
address as lines of 35 characters, the SWIFT `35x` line. A longer name
fills its line exactly, and its remainder opens the next line. The
adapter then joins the payee and the remainder, with one space between
them. It joins only when all of these hold:

- the payee is exactly 35 characters long;
- the next line (the next `Description1` segment, or the next
  continuation line) holds no digit, so an address line with a
  number, an IBAN, a phone number or a numbered reference never joins;
- the payee does not end in a legal form (`AG`, `GMBH`, `SA`, `LTD`,
  `INC` and the like, with or without a dot). Such a name is complete,
  and the next line is its branch or its town;
- the next line is not a booking type (`<payee>; ATM Withdrawal`);
- the next line does not open with a two-letter upper-case word, the
  country prefix of an address line (`AT <TOWN>`);
- the next line opens with a name token: letters, with a hyphen or an
  apostrophe between two letters, and not a narrative label such as
  `Reason`, `Reference`, `IBAN` or `TWINT`.

The join takes the leading name tokens and stops at the first other
word. Only the counterparty changes. The description keeps both lines
as the bank wrote them.

**TWINT rows** compose like any statement booking: `PAYMENT UBS TWINT;
<payee>; <street>; <town>` and `DEBIT UBS TWINT; <person>; <phone
number>; <reference>`. The counterparty is the payee, and the
description leads with the booking type. So the merchant signature
never reaches the phone-number segment.

**Why these sources.** The counterparty is silver's promoted column,
not a fresh read of the payload. It is the collector's stated
extraction and fills nearly every row; a second extraction here would
be a second source of truth. The join above reads only the line after
the promoted payee and only extends it. It never swaps it for another
text. The column feeds
gold's merchant signature as promoted, with three exceptions:

- a booking type is refused (`SignatureVersion` 9);
- the bank's own charge names the bank (`SignatureVersion` 11);
- a payee cut at its line width is joined to its remainder
  (`SignatureVersion` 13).

So its format is part of this contract: a change to what the collector
promotes re-keys merchants.

The booking type is the provider category because it is the bank's own
filing of the entry. That is the nearest thing a bank statement has to
a card issuer's category. It stays verbatim: the export and the
statements differ in case, and PSN's is a code. The spending provider
tier translates the types whose meaning is clear in every spelling:
fees and charges, ATM cash, FX between own currency accounts, and card
bills. It treats every other type as a payment rail that says nothing
about what was bought ([../SPENDING.md](../SPENDING.md) §3,
`internal/spending/vocab_ubs.go`). The web eras' FX types are `fx`
kinds, which the spending population excludes by kind. Of the FX codes,
only an MT940 `NFEX` reversal, which the type-code floor does not read
(§6), reaches that tier.

### The bank reference, across both feeds

UBS states its own number for a booking in both feeds:

- The MT940 feed writes it as the `:61:` account-servicing-institution
  reference. The collector keeps it as `payload.bank_ref`.
- The export uses it as the row's silver `transaction_external_id`: the
  "Transaction no." the statement prints. UBS stamps the same number on
  both legs of a move between two accounts of one relationship. So the
  web silver keys a transaction by (number, account).

Gold's id for an export row is `<number>@<account>`. The adapter also
writes the number into `payload.bank_ref`, the key the MT940 feed uses,
by the same rule as the counter account below: one key for both feeds,
and a derived value never displaces a parsed one. Statement rows stay
unstamped. Their `stmt:` ids are the collector's content hash, not a
number the bank wrote.

Three passes read the reference:

- The era text fold and rule 7 of the reconcile table match an export
  row to its MT940 copy on (account, number). The account is part of
  the key because the two legs of a transfer share the number.
- The internal-transfer matcher pairs on it ahead of amounts
  ([../SPENDING.md](../SPENDING.md) §3, *The reference road*). That
  reaches a conversion between two own accounts, whose legs carry
  different figures in different currencies. UBS books a transfer's
  charge under the transfer's own reference, so a third row under one
  number is common, and the matcher refuses it.

### The era text fold

The cut gives an overlapping booking to the MT940 row, and that row
often says less than the export's:

- the `:86:` narrative can reduce to the bank's own code;
- the `:61:` type code is the whole provider filing;
- MT940 has no structured payee.

The export's row for the same entry names the payee, the printed
booking type and the detail line. So the PSN transaction stream is
wrapped in a fold (`psnWebTextFold`). It fills such a column from
the export's record of the same entry, matched on (account, bank
reference).

- A transfer's charge shares the transfer's reference, so one number can
  name several export rows. Then the signed amount decides as well: the
  MT940 row takes the text of the first export row, by id, of the same
  signed cents. With no such row it takes none.
- It works per column and only downward. A column that is empty or a
  bare code takes the export's value, unless that is a bare code too.
  A bare code has no separator and at most a few alphanumerics, a
  trailing MT940 subfield marker discounted (`isCodeOnly`). A column
  that already says something keeps it.
- Nothing else moves. Amount, value date, kind and id stay the MT940
  row's, and no row is added or dropped. A false match costs one wrong
  narrative, never a duplicated or lost booking.
- The payer's message does not travel. It is the payer's words, not the
  bank's record of whom it paid.

The fold changes what `Normalize` sees, so the rows it reaches are
re-keyed (`SignatureVersion` 7, [../SPENDING.md](../SPENDING.md) §4).

### Statement copies

A statement row and its export or MT940 copy share no id. Nothing in
silver pairs them: the statement loader dedups only within the archive,
and the hard cut arbitrates web against PSN, not one web era against
another.

Rules 4 to 6 of the reconcile table are that match. Their key, the
booking key, is four facts of the booking. Each comes from the
adapter's own projection of the row, never from the raw silver columns:

| Key component | Web eras (`webProjectedNet`) | Feed era (`feedRow.transaction`) |
| --- | --- | --- |
| Account | `transactions.account_external_id` | `payload.account`, else `events.account_external_id` |
| Value day | `value_date`, floored to UTC midnight | `events.timestamp`, floored to UTC midnight |
| Signed amount | the projected `net_amount`, rounded to the minor unit | the projected `net_amount`, rounded the same way |
| Currency | `currency_iso`, trimmed and upper-cased | `events.currency_iso`, with the builder's `XXX` fallback |

**Why the projection.** The two web eras write the amount columns to
different conventions. A statement prints a debit as a positive figure
in its debit column. The export carries the sheet's own cell, whose
sign already states the direction. So `amount_credit − amount_debit`
has opposite signs for one booking in the two eras. Both eras agree on
which column holds the figure, and `webKind` reads the direction from
that. The projection takes the direction from the kind and the
magnitude from the figure (`canonical.ApplyCanonicalSign`), so both
eras land on one signed number.

- The key is signed. A booking and the bank's correction of it are
  equal and opposite on one day, and pairing them would delete a real
  entry. A reversal row (`<base>;Reversal`) keeps its own sign for the
  same reason.
- A kind with no pinned direction (interest, `fx`, `other`) keeps the
  sign the row states. The statement's debit column is a printed figure
  and is subtracted. The export's debit cell is signed and is added. So
  both eras land on one signed number for these kinds too.
- No narrative enters the key: each era words the entry differently.
- A zero amount never pairs. It names no sum, and a day can carry
  several unrelated zero-amount period-close lines.
- All three eras store a UTC-midnight value date. The flooring is a
  safety net.

**The rules:**

- **The statement copy is the one dropped.** The export and the feed
  are the bank's machine-readable record. A statement row comes from a
  layout parser, one step further from the bank. The rule is per era,
  not per row. The only export row these rules drop is a copy of a
  confirmation's cash leg (below). The survivor's id, account, amount,
  value date and kind stay as they are.
- **Two rows of one era never pair.** Two identical payments on one day
  are ordinary, and within one era they carry distinct ids. Pairing is
  1:1 and deterministic: ids sorted, export rows offered before feed
  rows. A day with two statement copies and one export row drops exactly
  one of them.
- **An export copy of a confirmation's cash leg goes into the leg.** On
  an account the feed does not speak for, the export is the record of
  every day, and a confirmation books its own cash leg (*The accounts
  the feed does not speak for*). The leg is keyed on the amount it
  posted (`:19B::PSTA//`), which is what the export row moved. The
  export copy pairs with the leg first (rule 4), 1:1, and only on the
  leg's own day. A statement copy then pairs with the leg as with any
  feed row. The leg keeps its security, its gross and its tax row.
- **Where the leg reads no gross and its export copy states one**, the
  copy is the record instead. The export row stays, at the gross it
  states, and the leg is withheld, as a conversion mirror is. A
  statement copy then pairs with the export row.
- **The dropped copy's text carries over**, by the same `richerText`
  rule as the era text fold. An export survivor takes it as it is
  emitted. A feed survivor takes it in `psnStatementCarry`,
  applied outside `psnWebTextFold`, so the export's text fills a
  bare column first. A cash leg takes its export copy's text first and
  its statement copy's after.

**What follows:**

- A dropped row is out of the same-day offset veto's universe
  (`buildSameDayOffsetVeto`). Otherwise one booking could consume two
  mirrors.
- Where a dropped row carried an external deposit or withdrawal, returns
  count that flow once. The table adds no flow and changes no amount.
- Survivors that gain a payee are re-keyed (`SignatureVersion` 8,
  [../SPENDING.md](../SPENDING.md) §4).
- The adapter logs how many web rows the table dropped on each load,
  beside the dropped zero-amount rows.

### A trade on two PSN rails

Two PSN rails record one securities trade: the MT515 confirmation and
the MT940 `:61:` line for its cash leg, typed `NSEC` with a bare
booking code. They share no id. Left alone, one trade would be two
rows, and every count, turnover and per-instrument total would double.

Rule 9 of the reconcile table matches them on the settlement both
rails state (`settlementKey`):

- the cash account;
- the currency;
- the figure, unsigned;
- the direction: the confirmation states it in its side, the line in
  its debit/credit mark;
- the settlement day: `:98A::SETT//` on the confirmation, the value
  date on the line.

- **The confirmation survives.** It carries the ISIN, the quantity, the
  price and the side. The line names no security.
- Only a line the bank typed `NSEC` is eligible, or `NMSC`, under which
  the bank books a fund redemption's cash. An ordinary payment that
  matches a trade's account, day and figure stays.
- Only a line marked `C` or `D` is eligible. A reversal (`RC`, `RD`)
  undoes a settlement and is not one.
- A canceled confirmation and the one it withdraws take no part
  (*A trade's message function*).
- A trade settling on a cash account outside the MT940 delivery keeps
  its confirmation alone.

The confirmation names its cash account in the bank's internal form
(`:97A::CASH//`), not the IBAN every other rail keys by.
`cashAccountIBANs` resolves it from the master-data feed, which states
both. Unresolved, the trade would attach to an account nothing else
records.

### The seam

The hard cut sits at the first PSN dump. That is the day PSN's coverage
becomes complete: before it, the MT940 feed holds only part of the
ledger. But the first dump's statements reach back over the days before
it. For a short window both feeds hold an entry and neither side's
window excludes it.

Rule 7 of the reconcile table closes that window on (account, bank
reference). That is an exact identity, not a signature over amounts.
The web copy is dropped, as the cut does on every later day: the MT940
row reaches gold and the export's text folds onto it.

### The accounts the feed does not speak for

The MT940 feed is delivered per account. A relationship's delivery need
not reach every account. An account outside it receives no statements.
`psnCashCoverage` records, per account, the first value day the feed
carried a movement. Three decisions read it.

**The hard cut is per account** (`psnCut`). The cut gives a web row to
the feed only where the feed holds that account's bookings by that day.

- On an account the feed never reaches, the export is the record on
  every day. Otherwise a transfer from a covered account into such an
  account would reach gold with one leg: an unpaired outflow in the cash
  flow statement, and owner capital leaving in the returns.
- Where the feed reaches an account later than the relationship's PSN
  start, the account's first statement is its cut. The export keeps the
  days before, the feed the days from it on, and the seam drops what the
  first statement reaches back over.

**A conversion the feed describes gets its counter-leg**
(`conversionMirrors`). A currency conversion between two own accounts
is one booking on each. Where the feed speaks for one side only, that
side's `:86:` narrative still states the whole movement:

- the beneficiary is the holder (`account_holders`);
- the `/OCMT/` subfield names the currency and the figure the other
  account booked.

The other account follows from that currency. A managed portfolio holds
one cash account per currency, and the paying account names the
portfolio (`portfolioCashAccounts`, the index §11 also uses). The
adapter books the other leg on that account: the stated figure and
currency, the same value day, the opposite direction, id
`mirror:<event id>`.

- The paying row gets the counter account and the stated leg, under the
  keys the export era writes for the same facts. The mirror gets the
  paying account as its counter account, and the bank's reference. So
  the two pair by every road the cash flow statement has
  ([../CASHFLOW.md](../CASHFLOW.md) §4). `vetoConversions` pairs them on
  the stated leg, as it pairs a statement's `CCY amount Rate` line, and
  demotes both for returns.
- Where the feed speaks for the other account that day, nothing is
  booked: its own statement carries the leg.
- Where the export carries the booking, the export's row is the record
  and the mirror is withheld (rule 8 of *The reconcile table*). The feed
  row still names the account.
- A statement copy from a later annual statement pairs with the mirror
  as with any feed row (*Statement copies*).
- A payment abroad in a foreign currency carries the same subfield but
  names a payee other than the holder. It books nothing.
- Two accounts of one currency in one portfolio are refused, not
  guessed at.

**The cash a corporate action paid is booked from its confirmation**
(`corporateActionCashLegs`). A dividend reaches PSN twice: the MT566
confirmation on the custody account, and the MT940 line crediting the
cash account. Where the feed speaks for the cash account, the line is
the row. The confirmation stands beside it as a `corporate_action`
marker with no amount. Where the feed does not, the confirmation is the
only record. Its `CASHMOVE` block states:

- the cash account (`:97A::CASH//`, internal form, resolved through
  `cashAccountIBANs`);
- the amount posted (`:19B::PSTA//`), the gross and the tax withheld;
- the payment day (`:98A::PAYD//`).

The adapter books that leg as `<event id>:cash`: a `dividend` for
`DVCA`, `interest` for `INTR`, with the confirmation's figures in its
payload. Interest reads the posted amount. A dividend reads its gross,
with the tax withheld as its own row (*Dividends: the security and the
gross*).

- It books only a cash option credited (`CAOP CASH`, `CRDB CRED`).
- It books only a confirmation that stands (*The message function*,
  below). A confirmation the bank sent again, with the same posting,
  security and gross, books no second leg.
- It books on the payment day, and loads with the window that holds
  that day.
- An export or statement copy of the payment goes into the leg
  (*Statement copies*).
- A capital call confirmed as `OTHR`, a dividend taken in shares, an
  exchange or any other event is left to the rails that carry it.
- Without this leg, a mandate's foreign-currency income would show only
  in its balances, or as "other income" when later converted into a
  covered account.

A conversion between two accounts the feed does speak for is a known
limit (§15).

### The counter account, across both eras

Two readers ask whether a row's other side belongs to the relationship.
Both web eras state the counter account, in the payload key
`counter_account`:

- **Statement era.** The collector's PDF parser writes it, from the
  booking's continuation lines: a full CH IBAN, or a UBS mortgage
  account stamp.
- **Export era.** The CSV writes a three-part narrative into
  `Description3`:

  ```
  Reason for payment: <purpose>; Account no. IBAN: <iban>; Transaction no. <n>
  ```

  `counterAccountFromNarrative` lifts the IBAN alone, never the purpose
  or the payee. Those name a person, and this value is compared against
  account ids.

The readers:

- **Returns.** In either era, a counter account the relationship owns
  makes the row internal (`buildOwnIBANSet`; also rule 2 of
  `pdfCashIsExternal`'s decision order, after the internal-transfer
  rule of §5). This only demotes, as the conduit model requires: a
  known own counter can take a row out of the flow series, never put
  one in.
- **The far account.** Gold keeps the payload verbatim. The enrichment
  pass resolves the stated counter account against gold's accounts and
  records where an own-account move went, even where the far side has
  no transactions to pair with ([../CASHFLOW.md](../CASHFLOW.md) §4). It
  sets the destination, never a verdict.

### The other leg, where the statement describes it

On one leg of a conversion, a statement writes what the other leg
holds:

```
CCY 1 234.56 Rate 1.234567
```

`counterLegFromNarrative` lifts the currency and the figure. The match
is anchored on the whole line and on the closing rate, because the
amount separates thousands with a space and running text must not read
as one. Both values go into the payload (`counter_currency`,
`counter_amount`), or neither does.

A description is weaker than a reference. It must be matched, and two
conversions of one size on one day answer it equally. So both readers
demand exactly one row that answers the description and exactly one
that makes it, and refuse otherwise:

- the matcher's stated-counter phase ([../SPENDING.md](../SPENDING.md)
  §3);
- the offset veto's conversion phase (`vetoConversions`).

It reaches the one shape nothing else does: a conversion between two
accounts of one relationship, whose legs carry different figures in
different currencies and, in the statement era, share no reference.

**The veto's conversion phase.** The veto's other phases bucket by
(day, currency) and match equal, opposite amounts, so they cannot see
such a pair. `pdfCashIsExternal` reads a statement-era arrival credit
as external on its booking type alone, because the veto peels the
intra-relationship shapes off first. A conversion between own accounts
is such a shape. Without this phase, the paying leg would be internal
by the gate's default and the receiving leg external. That one-sided
demotion would fabricate an arrival of owner capital in the returns.
`vetoConversions` demotes both legs or neither.

### The instrument, across both eras

The export era states an ISIN in `Description1`, and
`projectWebTxText` puts it on `instrument_external_id`.

The statement era names the security in free text, which closes with
the Swiss valor. A valor identifies one security line, so the match is
an identity, not a name guess. The collector's PDF parser promotes it
beside `counter_account` (`security_valor`). The adapter resolves it
against the valor index (`buildValorIndex`), built from four roads:

- `payload.InstrIdtfr.Valor`, where PSN's instrument carries the
  identifier object;
- the ISIN itself for a Swiss line: a `CH` ISIN is `CH`, the valor
  zero-padded to nine digits, and a check digit;
- the portfolio transaction list, which prints the valor and the ISIN
  of a security on the same row. This reaches securities PSN never
  described.
- the statements of assets, which print each position's
  `Valor … - ISIN …` line. This reaches securities held but never
  traded through the list.

A valor naming two instruments is dropped, not resolved. A stated
identifier outranks a looked-up one, so the export era never consults
the index.

Where the lookup finds nothing, two weaker claims follow, in order:

- The valor goes on `instrument_hint` ([../DESIGN.md](../DESIGN.md)
  §10.8), which a `transaction_instruments` config entry is keyed by.
- `unlinkedSecurityTaxonomy` reads what kind of thing the row traded
  from the booking type, else the narrative
  ([../TAXONOMY.md](../TAXONOMY.md) §6). Only on buys and sells: a cash
  movement whose narrative happens to carry such a token traded no
  security. Nothing is stamped beside a resolved instrument; the
  instrument's own row answers.

A dividend names its security in other ways (below).

### The private-equity fund a cash row names

A capital call settles under the bank's own booking type, as a buy of
the fund's units. Other rows that move a fund's cash state no
instrument:

- a distribution or a return of capital, credited as a plain credit;
- a call paid by payment order;
- a statement line whose valor the index does not know.

Such a row takes the fund by one of two roads (`private_funds.go`).

First, the fund's corporate action. A confirmation on a fund whose cash
option moves cash names the line that books it. The pair is the cash
account, the payment day, the amount posted, signed by the `CRDB` mark,
and its currency, as for a dividend (*Dividends: the security and the
gross*). A confirmation that stands counts. The pair holds only where
one line answers, and the confirmations that answer name one fund. The
line is a feed line, or a web row the reconcile table leaves standing.
A credit then books as `distribution`, a debit as `buy`. The
confirmation keeps its marker and books no cash leg.

Else the text names the fund. Such a row takes it where all of these
hold:

- No other road links it to an instrument.
- Its kind is a buy, a sell, a deposit or a withdrawal. The first road
  asks this of its line too, and the last condition below.
- Its text names exactly one private-equity fund of its account's
  portfolios. It names a fund by the fund's ISIN, by its valor, or by
  one of its names whole. A valor is a whole number of five digits or
  more; leading zeros do not count. A name has two words or more.
  Case, spacing and punctuation do not count. A name the text holds
  only inside another fund's longer name does not count: "X Partners
  II" names that fund, not "X Partners".
- It is no move between the relationship's own accounts. The same-day
  offset veto found no mirror for it, its counter account is no own
  one, and its narrative names no internal transfer.

An MT940 line states no counter account. On the feed, the offset veto
and the narrative tell such a move.

The fund is an instrument the adapter classifies `(private_equity,
fund)`, as it emits it (§4). Its names are the feed's long and short
names and every description the statements of assets print for it. Its
valors are the feed's, a Swiss ISIN's own, and those the statements of
assets print. The text is the row's narrative, its promoted valor, and
an MT940 line's customer reference.

The valor index above answers for the whole relationship and reads only
a promoted valor, so it drops a valor two securities share, and it sees
none in free text. This search runs only over the funds of the row's own
portfolios. So it reads a valor in free text, and a valor two
securities share. A portfolio holds the funds the feed's holdings and
the statements of assets place in it. A cash account belongs to the
portfolios the feed's master data and the printed cash positions place
it in, as for a dividend's ticker (below).

The row then books as its kind says:

| Kind | Books as |
| --- | --- |
| `buy`, `sell` | the same kind |
| `withdrawal` | `buy`: a call paid in |
| `deposit` | `distribution`: cash the fund paid out |

On an MT940 line the mark says which side a reversal undoes. `RC`
takes back a credit: a distribution, negative. `RD` takes back a
debit: a buy, positive. The amount, the day and the id stay the row's.
A row that names no fund, or several, stays as it is.

### Dividends: the security and the gross

UBS books a dividend to the cash account it credits, beside the custody
account that holds the security. Each rail credits the net and names
the security in its own way:

- **MT940** (`:61:` type `NDIV`): the narrative is the security's name
  and ticker, `Reg.shs <Name> (<TKR>)`. The `:61:` customer reference
  states the valor, `VN <valor>`.
- **Statement**: `DIVIDEND; VN <valor> <portfolio>; <NAME>`. A reversal
  reads `REVERSAL DIVIDEND`.
- **Export**: `Description1` states the ISIN, which is the instrument.

A line that states no ISIN takes the first of three roads that answers
(`dividends.go`). A reversal takes roads 2 and 3.

1. **The confirmation**, for an MT940 line. The custody account's MT566
   states the ISIN and the cash it posted: the cash account, the
   payment day, the amount and its currency. A credit line equal on all
   four is its cash leg. The pair holds only where one line and one
   confirmation answer. Two confirmations that name the same security
   and read the same gross (below) count as one, whatever else they
   print. A confirmation that stands outranks one withdrawn, and one
   withdrawn names the security alone (*The message function*).
2. **The valor** the line states, through the valor index (above). Its
   collision rule stands.
3. **The ticker** that closes the line's narrative. It is matched to
   the ticker that closes the description of each custody position the
   account's portfolio prints on its statements of assets. It holds
   only where one ISIN answers. A token that is a currency the
   statements print, or shorter than three characters, is no ticker: a
   share-class or domicile marker such as `(CHF)` or `(IE)` looks like
   one.

A line no road answers keeps no instrument. A valor it states goes on
`instrument_hint`. Each road reads the line's own silver fields, never
the text the row attaches (*Transaction text columns*). A confirmation
pair also yields to the line's own valor. Where that valor names
another security, the four facts agree by chance. The line then takes
roads 2 and 3 and keeps the amount credited.

**The message function.** Each MT566 states its function in `:23G:`.
`NEWM` is a new confirmation. `CANC` cancels one the bank sent before.
`REVR` reverses one whose payment the bank took back. A subfunction
does not change it: `NEWM/DUPL` is a new confirmation. Only a
confirmation that stands books a cash leg or states a gross. That is a
new one, or one with no `:23G:`, that nothing withdraws. A cancellation
or a reversal books no money itself. One that repeats its original's
figures would otherwise book that cash a second time.

- A cancellation or a reversal withdraws the confirmation it names. It
  names it by that confirmation's own reference, `:20C::PREV//<SEME>`
  in its linkage block. A reference silver does not hold withdraws
  nothing.
- One that names none withdraws one new confirmation of the same event
  reference (`:20C::CORP//`), custody account, ISIN and amount posted,
  that nothing withdrew yet. That is the newest one dated at or before
  the withdrawal, else the first by id. Such withdrawals go in time
  order.
- A cancellation or a reversal that names another cancellation or
  reversal withdraws nothing and restores nothing.
- A withdrawn confirmation books no cash leg and states no gross.
- A canceled confirmation is no credit a reversal can take back. A
  reversed one still is: the bank paid it, then took the payment back,
  and its MT940 `RC` line is that take-back.

Two things stay, because they are not money:

- **The marker rows.** Every confirmation keeps its `corporate_action`
  row, the cancellation included. It has no amount, and it records what
  the bank sent.
- **The security.** A line that pairs only with withdrawn
  confirmations still takes their ISIN, where they name one. The line
  did credit that cash, and a withdrawal takes back money, not which
  security paid. A cancellation need not repeat every figure, so only
  the ISIN is compared. The line keeps the amount credited and books no
  tax row. Its payload names no confirmation. Where a corrected
  confirmation states the same posting, the line pairs with that one,
  at its gross.

**A trade's message function.** An MT515 states its function in `:23G:`
as well, and the same rule withdraws one (`voidTrades`).

- A cancellation or a reversal books nothing.
- It withdraws the confirmation its linkage block names
  (`:20C::PREV//<SEME>`).
- One that names none withdraws a new confirmation of the same account,
  ISIN, side, quantity, net amount and trade day.
- A withdrawn confirmation books no trade.
- Neither row enters the reconcile table, so neither excuses an MT940
  line or a portfolio-list row (*A trade on two PSN rails*).
- A trade keeps no marker row.

**A correction.** The bank corrects a dividend by reversing its credit
and booking the corrected amount. The reversal is an MT940 line marked
`RC` (a reversal of a credit) whose narrative names the same security.
The kind map reads it by its narrative, else as a dividend where its
type code is `NDIV`, else by its direction, as a withdrawal (§6). Its
amount is negative whatever the kind. It is that security's dividend
reversal where both of these hold:

- road 2 or 3 names its security;
- something says the credit it reverses was a dividend: its own
  narrative (`DIV…`) or type code (`NDIV`), or a dividend credit of
  that security on its account, in its currency and for its amount, on
  or before its day, that no earlier reversal took back. That credit
  may stand on any rail: a confirmation, an MT940 line, an export or a
  statement row. A type code that names another kind (such as `NINT`
  or `NSEC`) leaves the credit no say, unless the narrative says
  dividend.

A dividend reversal reads kind `dividend` on the linked instrument, at
the gross of the credit it reverses where that credit was booked at one
(below). So income nets the reversed credit, and spending does not
count it. Any other `RC` stays as the kind map reads it, negative:

- One no road answers is a dividend on no instrument where its
  narrative or `NDIV` says dividend, which income nets, else a
  withdrawal.
- One whose narrative places another kind keeps it, such as an
  interest or a fee. Of the type codes, only `NDIV` places a kind: a
  reversed trade's `NSEC` reads by its narrative, else as a withdrawal
  (§6).
- A reversed redemption, coupon or capital repayment, which nothing
  calls a dividend, stays a withdrawal.

A reversal takes back what the credit it reverses was booked at:

- Each reversal takes back its own credit (`matchReversals`). The
  reversals go in time order, and on one day in id order. Each takes
  the newest credit of its amount, security and account on or before
  its day that no earlier reversal took back. So two reversals never
  take back one credit. Once the newest credit is taken back, the next
  reversal takes the one before it.
- A credit that several rails record is one credit. On each day, as
  many credits stand as the rail that records the most of them. A
  confirmation the bank sent again is one credit on its rail.
- A second reversal of one credit finds none left. It is a dividend
  reversal only where its own line says dividend, and then it takes
  back the amount it moves.
- Where gold booked that credit at a gross, the reversal reads the gross
  negative. That is an MT940 line paired with its confirmation, a
  confirmation's own cash leg, or an export row (below). A tax row beside
  it holds the tax taken back, positive.
- Else it takes back the amount credited. It does so too where two
  credits of that day were booked at two grosses, since which one it
  reverses is not known. A credit with no booked row of its own gives no
  gross either. Examples are a confirmation whose feed line stays
  unpaired, and an export copy the cut gives to the feed.

So income nets to the corrected dividend's gross, and spending to its
tax.

**The gross.** The confirmation states the gross (`:19B::GRSS//`) and
the tax withheld (`:19B::TAXR//`) beside the posted amount. Where it
does, the dividend is booked as a brokerage books one
([../INCOME.md](../INCOME.md) §5):

- The dividend row reads the gross, in its net and its gross amount.
- A `tax` row beside it holds the withholding: `<id>:tax`, on the same
  account, day, currency and instrument. Its description names the
  withholding and the security.
- The tax row is the credited amount less the gross. So the two rows
  sum to the cash that moved, exactly. A rounding or fee difference in
  the bank's figures moves no cash.
- The line's payload keeps the amount credited and names the
  confirmation (`corporate_action`).

The gross is the GRSS where its currency is the line's. Else it is the
credited amount plus the TAXR, where that is in the line's currency.
Where neither amount states it in the line's currency, a rate can. The
cash option's own block (`CACONF`) states the rates. Another option's
block, such as the shares of a dividend choice, says nothing about the
cash. In order:

1. The GRSS at the confirmation's exchange rate
   (`:92B::EXCH//<from>/<to>/<rate>`, either way round). That is the
   conversion the bank made. It reaches a foreign dividend credited in
   the account's currency, whose confirmation states the gross and the
   tax in the security's currency.
2. The gross rate per share (`:92F::GRSS//`) times the confirmed
   balance (`:93B::CONB//UNIT/`), in the line's currency or at the
   exchange rate. A posting quantity (`:36B::PSTA//`) is the shares a
   securities movement delivered, not the balance the event paid on.
3. The credited amount over one less the withholding rate
   (`:92A::TAXR//`, a percentage).

A rate read the wrong way, such as per unit where it is quoted per 100
units, lands far outside what moved. So each holds only where it fits:
at least the credited amount, and no more than twice it. The result is
rounded to two decimals.

These roads read every confirmation in silver, whatever window a load
covers.

Where no rail states a gross or a rate, the line keeps the net and
books no tax row. So does a line whose figures cannot be withholding: a
tax of zero beside a different gross, or a gross below the credit. A
tax of zero books no tax row.

An export row states its gross in `Description3`, as `Number/Amt.
<gross> <currency>`. It is booked the same way, and neither of its rows
names a confirmation. The gross is read in one of two ways:

- **In the row's currency**, it is the gross as stated, where it is no
  less than what moved.
- **In the security's currency**, the row states it beside the rate the
  bank converted at (`Exchange rate: <rate>`). The row does not say
  whether the rate is per unit or per 100 units. What moved decides:
  the first quotation, per unit then per 100, under which the
  conversion answers. At most one can, for the two lie a hundredfold
  apart.
  - Within the rate's rounding of what moved, nothing was withheld. The
    rate is printed to a few digits. So the conversion may miss the
    bank's by the gross converted at half a unit of the rate's last
    digit, plus half a cent. The row then books what moved, with no
    tax row.
  - Else the conversion, rounded to two decimals, is the gross where it
    is at least what moved and no more than twice it.
  - Where no quotation answers, or the row states no rate, the row keeps
    the net.

A reversal (`Dividend;Reversal`) reads the gross negative. Its tax row
is positive: the tax taken back with the dividend.

The reconcile table and the veto leave the pair whole:

- The booking key holds the amount each record moved. For the MT940
  line and the export row, it is the amount credited, as
  `feedRow.transaction` and `webProjectedNet` project them. For a
  reversal, it is the amount taken back. For a confirmation's cash leg, it is the
  amount posted. A statement copy prints that amount, so it still
  pairs with the row booked gross. A tax row has no statement copy and
  is no candidate.
- Rule 9 reads `NSEC` and `NMSC` lines. The offset veto reads deposits
  and withdrawals. Neither reads a dividend, a dividend reversal or a tax
  row.
- The tax row's payload carries no bank reference. So the era text fold
  leaves its text alone, and the reference road of the transfer matcher
  sees no third row under the line's number.

## 8. Change number

Each feed has its own change number. The source's is the later of the
two.

- **PSN:** `MAX(dump_runs.snapshot_at)`, or `-1` when `dump_runs` is
  empty.
- **Web:** `MAX(dump_runs.snapshot_at)`, or `-1` when `dump_runs` is
  empty.

No date a row states counts toward the change number:

- a transaction can be valued after the dump that read it, such as a
  payment order set for a later day;
- the statement reconstructions and historical mortgages widen
  `Status`'s snapshot range;
- they, the card ledger and statements, the portfolio transaction list
  and the quarterly reports widen the load window (§9, §10.3, §11, §13).

`ChangeWindow` never advances the watermark to those dates. A date past
the latest dump would otherwise hold the watermark ahead of every later
dump of both feeds, and a future-dated maturity notice would keep the
source from ever reading as up to date.

**The load window.**

- PSN: a new `dump_runs` row or event past the watermark triggers a
  load. PSN delivers a report after the business day it covers, so a
  dump's holdings, balances and events are dated before the dump, and
  before the previous dump's time as well. So the window reaches seven
  days before the previous change number for those business-dated rows
  (`psnBusinessDayLookback`). Rows in that stretch that gold already
  holds are re-emitted unchanged. A report older than seven days, such
  as an archive backfill after a long outage, needs `wealthdb reload`.
- A corporate-action message that reaches silver more than seven days
  after the day it states also needs `wealthdb reload ubs`. Such a
  message is a cancellation, a reversal, or a confirmation whose export
  copy gold already holds. Silver dates it by the day it states, not
  the day it arrived. So the rows it changes lie outside a later load's
  window.
- Web: a dump past the watermark triggers a load, and its time is the
  new change number. The window spans the dump and the value dates of
  the transactions it wrote (`transactions.snapshot_at`), which can lie
  before the watermark. It then widens to every historical, card,
  portfolio-transaction and quarterly-report date.

**Observed through.** The report feed is observed through its latest
report. The web feed is observed through its latest run for the
holdings. For the ledger it is observed through the end of the first
gapless stretch of the runs' windows (`window_since`, `window_until`).
The source as a whole is observed through the earlier of the two feeds:
the reports state the securities, the web feed the cash accounts
([../DESIGN.md](../DESIGN.md) §6.4).

## 9. Historical (PDF-reconstructed) data

`ubs-web` reconstructs these tables from the eDocuments PDF archive:

| Silver table | Source PDF | Cadence | Gold target |
| --- | --- | --- | --- |
| `historical_position_snapshots` | "Statement of Assets" | Quarterly | `positions` (securities); cash rows skipped, see below |
| `historical_cash_balances` | "Account Statement" | Monthly | `cash_balances` (opening + closing) |
| `historical_mortgages` | "Maturity Notice" | Quarterly | `accounts` (kind `mortgage`) + a negative `mortgage` position |
| `statement_overview_totals` | "Statement of Assets" (overview) | Quarterly | `positions` (one precious-metals position per portfolio) |

They cover the dates before PSN starts. A row on or after its
portfolio's or account's PSN start is dropped, so PSN owns those days
(`buildHistoricalCutoffs`). The adapter emits them as a separate stream
(`webReader.snapshotsHistorical`) ahead of the live web and PSN
streams, so gold fills oldest-first.

### Security positions

These are the `historical_position_snapshots` rows with an
`instrument_isin`, plus the precious-metals positions below. The PDFs do not state the safekeeping account
reliably, so silver leaves `account_external_id` empty. The adapter
attaches each position to the PSN safekeeping account its portfolio
maps to, where exactly one can hold it (`statementSecuritiesAccount`).
Otherwise it uses the portfolio's overlay account
(`<portfolio>:overlay`, kind `overlay`), which PSN also uses for
forward contracts. Either way every gold position has an `accounts`
row.

| Silver column | Gold mapping |
| --- | --- |
| `as_of_date` | `positions.snapshot_at` |
| `portfolio_external_id` | `accounts.portfolio_external_id` (PSN's `PrtflId` form, not the live web feed's short code) |
| `instrument_isin` | `positions.instrument_external_id`, `instruments.isin` |
| `currency_iso` | `instruments.currency` |
| `units` | `positions.quantity` |
| `market_value` | `positions.market_value` (in `market_value_currency`, usually the portfolio's base), plus `accrued_interest` ([../DESIGN.md](../DESIGN.md) §7.1); the printed value stays in the payload as `printed_market_value` |
| `cost_basis` | `positions.book_value` (§12). Without it, or without `market_value_currency`, the book value is NULL and the cost figures travel in the payload |
| `accrued_interest` | `positions.accrued_interest`, where `market_value_currency` is set; a printed 0 adds nothing |
| `description` | `instruments.name` |
| `sector` | not read |

A portfolio held in precious-metals custody has no detailed positions
page. Its overview total is one position (`preciousMetalsTotals`):

- It is read from `statement_overview_totals`. The overview prints the
  total once per valuation currency, and silver keeps every copy. The
  adapter reads the USD copy only. The other copies are not read.
- Where the document walk wrote several USD copies for one date and
  portfolio, the last one is the position.
- Its instrument key is `PM-<portfolio>`. The key is not ISIN-shaped,
  so the instrument has no canonical ISIN. Its name is "Precious metals
  & commodities".
- An older silver holds the same position as a
  `historical_position_snapshots` row under that key, and the adapter
  reads it there.

A year-end Statement of Assets can print a gold-bar detail line for
such a portfolio that the quarterly statements omit. Where the overview
position exists for the same date and portfolio, the detail line is
suppressed, so the metal counts once.

The PDFs carry no CFI or UAC code, so the pair comes from the
description (`taxonomyPairForWebDescription`). UBS generates
descriptions from a fixed vocabulary per instrument type, so the
leading words are a reliable signal:

- "Reg.shs …", "Shs …", depository receipts, participation
  certificates → `(public_equity, stock)`;
- ETF umbrellas → `(RefineETFExposure, etf)`;
- SICAVs and funds → `(…, fund)`; money-market, infrastructure and
  private-equity names sharpen the exposure;
- "Actively Managed Certificate" → `structured_product`;
- precious-metals and gold-bar lines → `(metal, physical)`;
- anything else → `(other, other)`.

Where PSN describes the ISIN, its CFI-derived pair wins, on the
instrument and on every statement position of it. The description
decides only for instruments PSN never described.

### Cash balances

`historical_cash_balances` is the richer, monthly source. The cash rows
of `historical_position_snapshots` (no `instrument_isin`) are skipped.
Their quarter-end dates would land on the same `(account, currency,
balance_kind)` as the matching month-end row and collide on the
`cash_balances` key.

| Silver column | Gold mapping |
| --- | --- |
| `period_start`, `opening_balance` | `cash_balances` row, `balance_kind=opening`, `snapshot_at=period_start` |
| `period_end`, `closing_balance` | `cash_balances` row, `balance_kind=closing`, `snapshot_at=period_end` |
| `account_external_id` | `cash_balances.account_external_id`; also an `accounts` row (kind `cash`) once per period |
| `total_debits`, `total_credits` | not read: monthly sums, not balances at a point in time |

A row writes zero, one or two balances, one per non-NULL side. A NULL
side (a closed account's statement, a period not yet closed) is skipped,
not read as 0. Silver keeps NULL apart from a real zero.

### Mortgages

PSN carries no mortgages. The web feed states them twice: in the
Maturity Notices (`historical_mortgages`) and in the live dumps that
read the positions export (`mortgages`).

A Maturity Notice states a mortgage's balance "as at" a date. Silver
holds the principal as printed. The adapter gives the position its
negative sign (`liability`), whichever sign silver holds. It emits it
on the portfolio snapshot of that date, as the same account,
instrument and position triple as a live mortgage. It only
joins a snapshot that already exists. UBS issues the next quarter's
notice ahead of time. A mortgage-only snapshot at that future date
would end every account last observed beside the mortgage
([../DESIGN.md](../DESIGN.md) §10.7). With both feeds configured, a
notice dated on or after the first PSN holdings day is dropped. The
live mortgages state those days.

A live mortgage's position joins each PSN snapshot that holds positions
(`webMortgages`, in the fold stream `psnWebFold`):

- A dump is evidence about a mortgage when it holds a `mortgages` row of
  the mortgage's banking relationship. Two rows compare by
  `banking_relationship_id` where both state one, else by
  `portfolio_external_id` where both state one. A mortgage that states
  neither takes any mortgage row of the dump. Position rows are never
  evidence about a mortgage.
- For each mortgage, a PSN day takes the newest evidence dump at or
  before it. Where that dump lists the mortgage, the day has the figure
  it states.
- A PSN day before the first evidence dump takes that dump's figure.
- A mortgage an evidence dump leaves out, which an earlier one listed,
  is repaid. It takes one row of zero value on the first PSN holdings
  day at or after that dump. The row ends it in gold. It has no row
  after that.
- So a partial dump never ends a mortgage. A positions pass over one
  portfolio view writes no mortgage row, and the mortgage keeps the
  figure of the dump before it.
- When the last mortgage of a relationship is repaid, no later dump
  lists a mortgage of it. The mortgage then keeps its last figure until
  a dump does.
- The live web stream emits the mortgage's account and instrument at
  the dump's own time. The position comes from the fold alone.

### Window semantics

Once a load triggers (§8), `ChangeWindow` widens `Start` back to the
earliest historical date and `End` to the latest. The loader's
window-DELETE then covers every historical gold row before it is
re-inserted, so a reload never collides on the gold key. Historical
dates never move the change number.

## 10. Credit cards (ubs-web migration 0007)

Cards reach gold from the `ubs-web` silver's `card_*` tables. They are
**web-only and cutoff-free**: the PSN cut exists to stop the web feed
restating what PSN says better, and PSN says nothing about cards at all.
Same treatment as mortgages, for the same reason.

| Silver table | Gold target |
| --- | --- |
| `card_accounts` | `accounts` (kind=`card`) + a CURRENT `cash_balances` row |
| `card_invoices` (reconciling ones) | `cash_balances` (CLOSING) at `period_end` |
| `card_transactions` | `transactions` |
| `card_statements` | — (the document index; no figure is parsed from a PDF) |

### 10.1 The sign is NOT flipped here

This is the one place a reader of the chase adapter will guess wrong.

Chase's silver stores a card provider-verbatim as a **positive amount
owed**, and the shared bank adapter (`internal/silver/bank`) negates it. UBS reports the opposite already:
a purchase is negative, a payment positive, and a balance is negative
while the card carries debt. That is `AccountKindCard`'s own convention —
a revolving-credit liability held as negative cash — so the figures pass
through unnegated. Gold migration 0037's note about "the adapter negating
the provider's owed-positive figure" describes chase's silver, not this
one.

Each row keeps its sign. The kind is read off that sign (§10.2), so the
kind and the amount always agree.

### 10.2 `transactions.kind`

A card ledger has no booking-type column — the cash surface's
`description_kind` has no card equivalent — so the kind comes from the
sign, plus the settlement descriptors for the one distinction the sign
cannot make.

| Silver row | Gold `kind` |
| --- | --- |
| amount < 0, descriptor is `TRANSFER TO ACCOUNT` | `withdrawal` |
| amount < 0, anything else | `purchase` |
| amount > 0, descriptor is `DIRECT DEBIT` / `DIRECT DEBIT (SWIFT)` / `TRANSFER FROM ACCOUNT` | `card_payment` |
| amount > 0, anything else | `refund` |
| amount == 0 | `other` |

On a card, direction *is* the classification: money off the card is
spend, and money onto it is either the bill being settled or a merchant
giving some back. Only the descriptor tells those two apart, and it is
matched **whole** — a merchant whose name merely contains the words is
still a refund. The one debit that is not spend is the transfer rail's
mirror: a credit balance the card returns to an account. It is the
card's half of an own-account move, booked as the `withdrawal` the
matcher pairs with the account's deposit. As a purchase it would pair
with nothing and read as consumption.

`reward` has no producer: UBS books a rewards credit as an ordinary
credit with no descriptor that distinguishes it, so the kind is left
unproduced rather than guessed at.

### 10.3 Balances

Two sources, disjoint by construction:

| Source | Kind | Stamped at | `payload.basis` |
| --- | --- | --- | --- |
| the roster's live figure, as reported | `current` | the dump time | `roster` |
| a billing period's closing figure | `closing` | `period_end` | `statement_closing` |

The roster figure is emitted unchanged. It **already includes** the
account's authorized-but-unposted spend: an account's balance equals the
sum of its cards' `balanceIncludingReserved`, not of their `balance`. So
`card_accounts.reserved_amount` records how much of the balance has not
yet booked — a part of it, never an addition to it, and adding it back
would count that spend twice.

The statement series is the **only** history. Neither the ledger nor the
roster carries a running balance, so without it a card would have exactly
one balance in gold — today's. Only periods whose own figures reconcile
(`card_invoices.reconciles = 1`) are emitted: a wrong balance is worse
than a missing one, because gold's carry-forward rule fills a gap from
the neighboring observation but nothing corrects a figure that is
present and wrong.

A period end is a billing date and need not fall on any dump time, so
`ChangeWindow` is widened by `cardRange` to cover both the ledger's dates
and the period ends. That is a correctness requirement, not tidiness:
gold deletes the window before re-inserting it, so a record emitted
outside it would be inserted again each load without its predecessor
being removed.

### 10.4 Returns and allocation

A card is returns-invisible **engine-wide**, keyed on the account kind
itself rather than on any per-source policy
(`returnsInvisibleKind`, `internal/gold/returns.go`; RETURNS-NOTES.md,
"Credit cards are returns-invisible"). The UBS adapter needs no policy
change to get this. It only emits `AccountKindCard`, as the table in
§10 shows. A card emits no positions either, so nothing reaches
the instrument-taxonomy rollups; its balance surfaces through
`report_cash` exactly as chase's does, which is what keeps it in net
worth.

### 10.5 Text columns

Extending §7's text columns, for card rows:

| `counterparty` | `provider_category` | `description` |
| --- | --- | --- |
| the terminal descriptor (silver `merchant`), verbatim — the input to gold's merchant signature | the MCC description (silver `merchant_category`), verbatim | the same descriptor |

**The API's field names are the wrong way round**, and the collector's
promotion is where that is corrected: UBS's `merchantName` holds an ISO
18245 category description (`Grocery stores`, `Taxicabs`) while `details`
holds the actual merchant. Reading them as named would key every merchant
signature on a category and hand the provider tier a payee.

The card vocabulary is **categorical** — every row carries one — whereas
this source's booking types are payment rails where a miss is the normal
case. Both belong to the same `ubs` silver kind, so the spending
provider map is keyed by **product**: `ubs/card` for the MCC
descriptions, `ubs` for the booking types
(`internal/spending/vocab_ubs.go`, keyed in `providermap.go`, SPENDING.md
§3). One entry is
deliberately left untranslated — the bank's own catch-all for a card row
that moved money rather than bought something names no line of business,
and placing it would file person-to-person transfers as shopping.

### 10.6 The card bill, and where it still double-counts

Gold files a card bill paid from a cash account as `card_spend`. The
internal-transfer matcher replaces that verdict once the card's own
settlement leg is in gold ([../SPENDING.md](../SPENDING.md) §2, §3). With
UBS cards collected, the bill leaves the spending base. The card's own
purchases carry the spending instead, placed by the provider tier from
their MCC descriptions.

Both UBS bill shapes pair:

- the payment order, whose counterparty is the bank's own name, with
  `C/O UBS CARD CENTER` behind it in the description;
- the LSV direct debit, whose counterparty is the mandate notice.

The built-in rule reads the raw narrative fields as well as the
signature, which finds the creditor in either.

A card billed in one currency and settled from an account in another
does not pair, and there the spending counts twice. The card ledger
mints its own ids, so no reference joins the two legs, and the amount
pass does not cross currencies. [../SPENDING.md](../SPENDING.md) §3
(*The reference road*) explains why the rule is not narrowed and how
`wealthdb categorize` surfaces such near-pairs. A pin, a config rule or
a `match` line in the transfer-override ledger states the pair.

### 10.7 The card reference on a cash-account row

A card transaction booked on the *cash* account — a cash-machine
withdrawal, a debit-card purchase — carries the card's number and expiry
ahead of its booking type in the same slot a payer's typed message uses:

    <number>-<check> MM/YY; ATM Withdrawal

The split at the last `; ` reads the type correctly. The leading part is
not a memo, though: a memo is the payer's own words, shown as such, and
a config rule may key on it ([../SPENDING.md](../SPENDING.md) §3).
`cardReferenceRe` recognizes the reference whole and yields no memo for
it.

- The match is narrow: the check-digit suffix and the expiry together.
  A typed message that merely opens with digits is still a message.
- The booking type and the merchant signature do not change. A
  signature reads the description only up to the memo separator.
- The raw column stays whole in the row's payload. The reference is
  dropped from a projection, not from the record.

## 11. The portfolio transaction list (ubs-web migration 0012)

A managed portfolio's securities trades reach gold on three rails, and
the two older ones can leave a gap between them.

| Rail | Ids | Covers |
| --- | --- | --- |
| Annual Account Statement PDF | `stmt:` | A calendar year, published the following January — so the current year is unreadable for as long as twelve months, and a year whose statement is not published for an account is not covered. |
| PSN MT515 confirmations | `mt515:` | From wherever that feed was first ingested. Nothing earlier is recoverable from it. |
| The portfolio transaction list | `ptx:` | Back to the surface's own archive floor, which the collector records per export. |

Between the last statement and the first confirmation, a discretionary
mandate's cash account can show money arriving and leaving with nothing
to explain it. The cash flow statement can then only read that money as
cash the household kept.

**The rows are booked on the CASH ACCOUNT that paid**, not on the
custody account the securities moved in: that is the account whose
balance the trade moved, the one `report_cashflow_coverage`
reconciles, and the one the MT515 rail already books its own
confirmations against, so the two rails are continuous. The list names
the custody account and the settlement currency, never the cash
account; the pair (portfolio, currency) determines it, resolved
through PSN's account master data because the web collector's own
account rows carry the banking relationship rather than the numbered
portfolio. A pair naming more than one account — a dormant account
beside a live one — is refused rather than guessed at. Yield's
dividend quantities read these rows as trades of the one other account
of the portfolio that holds the security, its custody account
([YIELD.md](../YIELD.md) §4).

**The kind is read off the figure, not the booking type.** The export
signs its own values (positive leaves the portfolio, which on the cash
leg means money going out), so a purchase is a `buy` and a disposal a
`sell` without the classifier knowing a vocabulary of several dozen
booking types that grows without notice. The type still travels, as
the row's `provider_category`. Two things say a row settles nothing:
no value stated (corporate actions, in-kind issues, and the currency
conversions — which state a PAIR of figures in one cell and so state
no single settlement amount), and the free-of-payment custody
transfers, which are valued because the securities are worth something
and settle nothing.

**Gross, not net.** The list states a trade's value; the commission is
not in it. The difference to the confirmations is the fee, so a coverage
gap this rail closes closes to within the fees rather than exactly.

### The settled day

One booking, one row, as everywhere else in this adapter. This is the
last rule of [the reconcile table](#the-reconcile-table). Its identity
is weaker than the booking key, because the three rails state different
amounts for the same trade: the gross value here, the net debit on the
statement and on the confirmation.

- The key is (cash account, currency, settlement day), with no amount.
- It counts rather than sets. A day the other rails cover only partly
  keeps its surplus: a statement published for some of a year's trades
  and not others.
- Its winners are the records the earlier rules left standing: the web
  rows past the cut and the other rules, every confirmation, and the
  MT940 lines rule 9 kept. A trade recorded twice on the feed, as a
  confirmation and as the line for its cash leg, counts once.

No PSN cutoff applies, and none could: the cut arbitrates between two
records of one booking, and this pass emits only where no rail
recorded the booking at all.

## 12. Cost basis and realized lots

[../DESIGN.md](../DESIGN.md) §7.4 sets the rules for a book value and
its stamp. UBS keeps every holding at its average cost and
states that cost without the purchase fees. So every UBS stamp has the
method `average`, or `paid_in` for a private-markets fund, and the fees
`excluded`. The stamps live in `basis.go`.

### The book value of a position

| Source | Book value | Stamp |
| --- | --- | --- |
| PSN `holdings`, BOOK in the position's currency | `cost_basis`, the MT535 BOOK amount | stated, average, excluded |
| PSN `holdings`, BOOK in another currency | `cost_basis` × `acquisition_fx_rate` (AEXR), when AEXR runs from BOOK's currency to the position's | derived, average, excluded |
| PSN `holdings`, any other | NULL. `cost_basis`, `cost_currency` and the AEXR fields travel in the payload. | — |
| Statement holding (`historical_position_snapshots`) | `cost_basis`, the statement's cost value, in `market_value_currency` | stated, average, excluded |
| Statement holding without a cost value, or without `market_value_currency` | NULL. A cost value travels in the payload as `cost_basis`, and a cost price as `cost_price` with `cost_currency`, the instrument's currency. | — |
| A private-markets fund's units | the capital calls in `advices` up to the snapshot (below) | derived, paid_in, excluded |

- **AEXR.** One unit of the first currency is `rate` units of the
  second. A PSN position's currency is the currency of its chosen HOLD
  leg, which is usually BOOK's own, so the conversion is the exception.
- **The cost price is never multiplied out.** A bond's cost price is a
  percent of the nominal, so units × cost price would be a hundred
  times its cost. The cost value is the statement's own figure.
- **A silver older than the cost columns** states no book value. Both
  feeds still load.

**Capital calls.** Neither feed states a cost for a private-markets
fund's units. MT535 carries no BOOK, and the statement prints a NAV in
place of a cost. The capital calls are what was paid in
(`paid_in.go`). A call names the fund's ISIN and no account, so it
joins a position only when:

- every call on the fund has a date and all share one currency;
- one account holds the fund across both feeds: the PSN safekeeping
  account, or the account a statement portfolio maps to;
- the position is in the calls' currency and states no book value of
  its own.

The book value at a snapshot is the sum of the called `amount` of every
call whose value date is on or before it. A snapshot before the first
call has no book value. The placement fee and the equalization
interest are separate figures, and they stay out. A distribution paid
back does not reduce the figure.

Silver keys a notice by its document, so a notice that arrives twice
is two rows. A call is therefore read once per fund, value date,
currency and amount.

### Realized lots

Each sale is one realized lot. UBS states no tax lots.

| Source | `document_kind` | Currency | Proceeds | Book value | Gain |
| --- | --- | --- | --- | --- | --- |
| `statement_trades` | `statement` | `reporting_currency_iso` | \|`transaction_value`\| | `cost_basis` (stated, average, excluded) | NULL. The list prints only percentages, and they travel in the payload. |
| `portfolio_transactions` | `trade` | `valuation_currency_iso` | \|`trans_value`\| | proceeds − `realized_pl` (derived, average, excluded) | `realized_pl` |

- **A statement sale** has a negative quantity, a sale's price
  (`transaction_price`) and a settlement amount, and its booking text
  names no reversal. Corporate actions and write-offs print no price.
  A delivery free of payment settles nothing. A reversed purchase
  sends units out but is no sale.
- **An export sale** has a negative quantity and a realized P/L, and
  its booking type names no reversal. Its value and P/L are in the
  export's valuation currency. The book value relies on the export
  computing the P/L against the same average cost the statement
  prints, so the value less the P/L is that cost.
- **A reversal** is a booking whose text holds a reversal word, in
  any case: in front of the text of the booking it reverses, or behind
  a separator after it. The words are "Reversal" and its German, French
  and Italian counterparts ("Storno", "Stornierung", "Extourne",
  "Annulation", "Annullamento"). Its sign is not what marks it.
- **A missing currency.** A sale printed without its reporting or
  valuation currency is no lot: a figure without its currency states
  nothing.
- **Dates.** The disposal date is the trade date and the settlement
  date the value date. The tax year is the trade date's year, else
  the value date's, else the statement date's.
- **Account.** The custody account the list prints, in PSN's form: the
  branch padded to four digits and the account body to ten
  (`custodyAccountCanonical`). A custody account PSN does not report
  falls back to the account the statement era uses for the portfolio.
- **Instrument.** The ISIN, else the valor through the valor index
  (§7, *The instrument, across both eras*). An unresolved valor is the
  hint a config link closes.

**Primary rows.** Within one account and tax year, the primary rows
count each sale once:

- A booking recurs in every statement whose period covers it. The
  portfolio and the settlement number name it across statements. A
  booking without a number is named by its trade date, security,
  quantity, value and booking text. The earliest statement that prints
  it with a currency keeps it, and later copies are not primary.
- A reversed sale is not primary. The list prints the reversal as a
  booking of its own, with the sale's figures and the units coming
  back. It cancels one sale with the same portfolio, security, trade
  date, quantity and value, once however many statements print it.
  That sale's payload says `reversed`. The export's reversals cancel
  its own sales the same way, matched on the custody account.
- An export sale is primary only on a day no statement's transaction
  list covers for its account. So on one account and day only one kind
  counts, and a sale both kinds state counts once where both book it on
  the same account. A sale on a covered day that no list prints counts
  nowhere. Both kinds rank alike, so a tax year a statement covers in
  part still counts the export's sales after it.

## 13. Private-markets quarterly reports

ubs-web reads each quarterly report of a private-markets feeder fund
into `private_market_reports` and its per-investment table into
`private_market_report_lines` (ubs-web DESIGN.md §3.12). The adapter
turns a report into two things for the fund (`exposure_reports.go`).
One is a dated exposure record, which gold merges with the declarations
ledger (EXPOSURE.md §9, parsed records). The other is the fund's
composition on that day, one line per investment.

- **The holding.** The record names the fund by the ISIN the capital
  account prints. Both feeds name the fund's position by that ISIN, so
  the record describes the position on every account that holds it.
- **The date.** The record is dated the capital account's date, the
  quarter end.
- **The split.** It is computed from the investment lines at residual
  value. The region split is always stated. The sector split is stated
  where the table prints a sector. A line at or below zero adds
  nothing. Each split is in percent and sums to 100.
- **The labels.** The table's geographies map onto the regions. "Rest
  of World" reads as `other`; "Global" and an unknown label read as
  `unknown`. A sector maps by the first word stem that opens a word of
  the label, such as "software" for `technology`; no match reads as
  `unknown`. A stem inside a word does not count, so "Biotechnology"
  reads as `health_care` by "biotech", not as `technology`. Health
  comes before technology, so "Healthcare Technology" reads as
  `health_care`.
- **The composition.** Each line above zero is a line of the
  composition. Its weight is its residual value over the sum of every
  line's, negative lines included. So the lines sum above 100 where a
  line is negative, and the fund's remainder reads as cash (EXPOSURE.md
  §5). A line is keyed by its name; the table prints no identifier. It
  states its region and its sector, mapped as the record's are, where a
  map knows them. The composition holds until the fund's next report,
  reconciled or not. EXPOSURE.md §4 and §9 say which of the two
  describes a day and what fills in the rest of a line.
- **Not read.** The table's strategy column (buyout, growth) states
  neither a sector nor an asset class, so the holding keeps its own
  class. The report's pie charts are never read.
- **Only whole tables.** A report whose lines do not sum to the table's
  total gives no record and no composition. Where two documents report
  one quarter for one fund, the first by document token counts.
- **The window.** The change window reaches the reports' dates, so a
  load's windowed delete clears the records and compositions before it
  writes them again.
- **The capital account.** Every report also gives the fund's capital
  account on its date, reconciled or not (`capital.go`, gold
  `capital_accounts`): the investor's net commitment, the capital
  called and the valuation, as printed, in the report's currency. It
  names the fund by its ISIN and no account or portfolio, so a fund two
  portfolios hold can have two reports on one day. Each is kept, named
  by its document token. A report that prints no currency gives none.
  The report states no distributions and no multiple.
- **Reaching gold.** A ubs-web collector load writes no new dump. So new
  records, compositions and capital accounts reach gold on the next
  `wealthdb reload ubs`.

## 14. FX forwards

A PSN forward position states both legs at notional. `TradeAmt` is in
`TradeCcyIsoCd`, and `CounterCcyAmt` is in `CounterCcyIsoCd`. The mark
is `MrktValueAmt` in `MrktValueCcyIsoCd`. The adapter reads them in
`forwards.go`.

- **The bought leg.** The leg with the positive amount is bought, the
  other sold. Where the two amounts do not have opposite signs,
  `BuySellInd` decides: `Buy` buys the trade leg, `Sell` the counter
  leg.
- **The instrument.** Each open forward is an instrument of
  `(foreign_exchange, forward)`, keyed by its contract id. Its
  composition is keyed by the source and the contract id
  (`canonical.ContractKey`), so two sources with one id do not
  collide. Its name is the pair and the maturity, such as
  `FX forward USD/CHF 2026-12-15`. Its currency is the mark's. The
  position carries the instrument.
- **The composition.** On each position day, the forward's legs are its
  composition: origin `parsed`, provider `ubs-psn`, the mark as net
  assets. The one line is long the bought leg and short the sold one,
  at 100. Its key is the forward's name, never the forward's own key.
  Gold then counts the bought notional in its currency and the rest of
  the mark in the sold one, both held directly (EXPOSURE.md §5). The
  composition has no end date: the next day's replaces it, and the
  holding ends with the contract.
- **Open.** A contract is open while its `MtrtyDt` is after its
  position day, `PosDt` or else the snapshot's day. A contract matured
  by that day emits no position.
- **Excluded.** A spot deal, a contract with no maturity date, no mark
  currency or no legs keeps its position and gets no instrument. It
  counts at its mark, flagged `partial`.
- **Reaching gold.** A load writes the instruments and compositions of
  the days it reads. `wealthdb reload ubs` writes them for every day.
  A change of the key scheme needs that reload: a load rewrites the
  compositions of its own days only.

### Forwards before the PSN feed

The PSN feed states open forwards only from its first day. A forward
open before that day, such as an FX swap between its two legs, is in
no feed. The adapter infers such forwards from the netbanking ledger,
in `swaps.go`, where both feeds are configured.

- **The swap.** The ledger books each swap leg as
  `Purchase from FX Swap` and `Sale from FX Swap`, one row per cash
  account. `Description1` names the leg, `(near)` or `(far)`, and the
  deal reference, `FX <ref>`. `Description3` states both amounts. A
  swap's near leg and its far leg carry one reference.
- **The legs.** The far leg buys the long leg and sells the short
  one. A swap with no far leg booked yet takes the near leg's
  opposite: long what it sold, short what it bought.
- **The span.** A swap is open from its near leg's day, inclusive, to
  its far leg's day, exclusive. One with no far leg yet stays open. The
  PSN feed's first `forward_contracts` snapshot, of any relationship,
  ends every swap. So no day the feed states is inferred.
- **A near leg before the ledger.** The statement era types a swap's
  legs as plain FX. So a far leg with no near leg in the ledger looks
  there. Its near leg is the one statement deal that:
  - books on the far leg's accounts;
  - falls in the year before the far leg, and before the ledger starts;
  - sells the currency the far leg buys, at the far leg's amount;
  - buys the currency the far leg sells.

  The deal's number, printed first under each row, ties its two rows.
  Where no deal or more than one matches, the swap opens on the
  ledger's first day. Its payload then says `"opened": "before_ledger"`.
- **The holding.** Each swap is a forward on the portfolio's overlay
  account. It is keyed by an id of the adapter's own, from the deal
  reference. Its name is the pair and the far leg's day, or `open`
  where none is booked. It is held on the days the portfolio's
  statement snapshots state its securities, not on every day. So it
  carries as the portfolio's other holdings do. Its composition is the
  PSN forward's, with provider `ubs-web`, in the currency it sells,
  with net assets of zero.
- **The end.** On the first such day with no swap open, the overlay
  states the forwards of the day before at zero, with no instrument.
  No composition describes them, so the hedge ends there.
- **Worth zero.** The bank states no mark for these days, so the
  forward is worth zero. Its legs count in exposure and cancel there
  (EXPOSURE.md §5). Net worth, returns, gains, income, spending and
  the cash flow do not move. The payload of the position and of the
  composition says `"inferred": "fx_swap"`.
- **Not inferred.** A `Purchase FX Forward` or `Sale FX Forward` row
  states no deal day, and most settle within days. No forward is
  inferred from one.

## 15. Known limits

- **A conversion between two covered accounts.** Both legs are feed
  rows. The `/OCMT/` subfield on the paying one states the other. The
  veto's conversion phase pairs them for returns. But neither row
  names the other's account. So the cash flow statement's far account
  for the pair rests on the matcher. Its amount pass cannot cross
  currencies. Its converted phase pairs them only where a narrative
  names the other account. Otherwise an override-ledger `match` line
  pairs them ([../SPENDING.md](../SPENDING.md) §3).
- **MT568 and MT566.** Both carry corporate-action info. MT568 is
  narrative that supplements MT566. The adapter emits both as separate
  `corporate_action` events, so one action can show as two events.
- **`pending_securities`.** Not projected. Gold reports no pending
  settlement.
- **Historical taxonomy pair.** Historical security positions are
  classified by the description-template read (see the mapping
  section above). A description outside UBS's known templates stays
  `(other, other)`.
