# Instrument taxonomy: asset class × vehicle

wealthdb sorts every holding into kinds in two ways at once:

- `asset_class` says what the money is invested in: listed shares,
  bonds, property, cash, and so on. It is what moves the value.
- `vehicle` says how it is held: as a share itself, through an ETF or
  a fund, as an option, and so on. It is the wrapper.

An S&P 500 ETF and an S&P 500 mutual fund have one asset class in two
vehicles. Every holding has both columns, and only the pairs of §3 are
allowed.

## Reading the classification

The two columns answer two questions:

- How is the money split between shares, bonds, property, cash and the
  rest? `asset_class` says.
- How much of it sits in funds, and how much is held directly?
  `vehicle` says.

```sh
wealthdb holdings positions                            # every holding, with its asset_class and vehicle
wealthdb holdings positions -F "asset_class = other"   # the holdings no rule could place
wealthdb exposure classes                              # the split by asset class, each fund counted by what it holds
```

A holding in the wrong class, or in `other`, takes its pair from
`instrument_overrides` in wealthdb.cfg. An entry names the source and
the instrument, and sets both columns (DESIGN.md §5.1). The next load
applies it. Decision 10 of §5 gives one use: a note that is equity in
all but its legal form.

The numbered sections below are the reference: every value, the pairs
allowed, and the rules that decide them.

**For developers.** Gold carries the classification in two columns:
`asset_class` (exposure) and `vehicle` (wrapper). The canonical enums
live in `internal/canonical/taxonomy.go` and `enums.go`. Every adapter
emits an (`asset_class`, `vehicle`) pair, and the gold writer accepts
only the admitted pairs (§3). Section 4 maps the adapters' intermediate
1-D labels onto the pair.

## 1. Design principles

Two ideas decide most cases. The asset class follows what moves the
value, and the vehicle follows how the holding is held.

1. **`asset_class` is exposure** — *what moves the value*. The
   allocation dimension: what the holder is invested in, independent
   of packaging. Allocation dashboards, risk views, and target
   weights group by this.
2. **`vehicle` is the wrapper** — *how the exposure is held*. Drives
   liquidity, custody, fee and tax mechanics. An S&P 500 ETF and an
   S&P 500 mutual fund are the same exposure in different wrappers.
3. This mirrors industry practice: ISO 10962 CFI separates the
   instrument *category* (≈ vehicle) from its *attributes*
   (≈ underlying); family-office reporting platforms separate
   "asset class" from "investment structure". Bank feeds disagree on
   which dimension they report (UBS UAC codes are exposure, CFI codes
   are wrapper). A single dimension cannot hold both.
4. **Derivatives classify by underlying**: an option on a listed
   stock is `public_equity × option`; an FX forward is
   `foreign_exchange × forward`.
5. **Liabilities classify by what they finance**: a mortgage is
   negative `real_estate` exposure held via the `mortgage` vehicle,
   so allocation views show net property equity.
6. **Look-through stops at one level**: a private-equity fund is
   `private_equity × fund`; the companies inside the fund are not
   modeled. The private-market adapters follow the same rule.

## 2. `asset_class` values (13)

The thirteen asset classes, with examples of what falls in each:

| Value | Definition | Example holdings |
| --- | --- | --- |
| `public_equity` | Listed company shares and products whose return is listed-equity performance | common/preferred stock, ADRs, equity ETFs and index funds, equity options' underlying exposure, equity-linked structured products, subscription rights |
| `private_equity` | Unlisted company ownership | direct stakes in private companies, employee equity comp (options/RSUs/warrants), venture SPVs, PE/VC funds and feeders, listed private-equity ETFs, equity-like pre-seed convertible notes (via override, see §5.10) |
| `fixed_income` | Public / rated debt | government, municipal and corporate bonds, MTNs, bond ETFs and bond index funds |
| `private_debt` | Non-public credit claims | convertible notes and SAFEs, bilateral private loans, sale-proceeds escrow receivables |
| `real_estate` | Property exposure, direct or securitized; includes property-secured liabilities as negative exposure | directly-held property, real-estate index funds and ETFs, mortgages |
| `infrastructure` | Infrastructure assets | infrastructure funds and feeders, listed-infrastructure funds |
| `metal` | Precious metals | vaulted bullion, physical-metal ETFs/ETPs (e.g. GLD), physical-gold index funds |
| `crypto` | Digital assets | coins and tokens held in wallets, spot crypto ETFs/ETPs (e.g. IBIT) |
| `cash` | Currency and cash equivalents | account balances, money-market funds, time deposits; negative = margin debit |
| `foreign_exchange` | Currency derivative exposure | FX forwards, FX options, currency-linked structured products |
| `hedge_fund` | Absolute-return / manager-strategy exposure, where the strategy — not a single class — is the exposure | hedge funds, long-short liquid-alternative funds |
| `multi_asset` | Blended-allocation products | target-date and 529 plan sleeves, balanced / "real return" funds, robo strategy sleeves |
| `other` | Fallback; adapters must set explicitly | unclassifiable placeholders, a statement's $0 no-positions row, a whole-account value mark |

## 3. `vehicle` values (18)

The eighteen vehicles, the ways a holding can be held:

| Value | Definition | Notes |
| --- | --- | --- |
| `stock` | Direct shares, listed or private | includes ADRs, preferred shares, restricted/RSU-settled shares |
| `etf` | Exchange-traded fund / product | ETFs, ETPs/ETCs, exchange-traded grantor trusts (GLD, IBIT) |
| `fund` | Pooled vehicle, not exchange-traded | mutual/index/institutional funds, SICAVs, LP funds and feeders, hedge funds, plan and robo sleeves, money-market funds |
| `spv` | Single-deal special-purpose vehicle | one underlying company per vehicle |
| `bond` | Direct debt security | government / municipal / corporate issues, MTNs |
| `convertible_note` | Convertible note or SAFE | pre-conversion; converts to `stock` or writes to zero |
| `loan` | Bilateral private loan | |
| `option` | Option-shaped claim | listed options, employee options, warrants, FX options |
| `future` | Listed future | from UBS's CFI `F` and Schwab's `FUTURE` asset type |
| `forward` | OTC forward | FX forwards |
| `time_deposit` | Term-locked cash placement | time / fiduciary deposits, money-market contracts |
| `demand_deposit` | On-demand account cash | plain cash balances, used where views union cash into allocation |
| `physical` | Outright holding of the asset itself | bullion bars, coins in wallets, directly-held property |
| `structured_product` | Structured note / certificate | capital-protected and currency-linked structures |
| `right` | Subscription / entitlement right | |
| `mortgage` | Property-secured liability | negative market value by convention |
| `escrow` | Sale-proceeds holdback | contingent receivable |
| `other` | Fallback; adapters must set explicitly | |

### Admitted pairs

Not every combination makes sense. wealthdb accepts only these pairs
(`canonical.ValidTaxonomyPair`). Writing a holding into wealthdb's main
database and checking the config both refuse the rest:

| `asset_class` | admitted vehicles |
| --- | --- |
| `public_equity` | stock, etf, fund, option, future, right, structured_product |
| `private_equity` | stock, spv, fund, option, etf, convertible_note |
| `fixed_income` | bond, etf, fund, structured_product |
| `private_debt` | convertible_note, loan, escrow |
| `real_estate` | physical, fund, etf, mortgage |
| `infrastructure` | fund, etf |
| `metal` | physical, etf, fund |
| `crypto` | physical, etf, fund |
| `cash` | demand_deposit, time_deposit, fund |
| `foreign_exchange` | forward, option, structured_product |
| `hedge_fund` | fund |
| `multi_asset` | fund, etf |
| `other` | other, structured_product |

A new pair is added in `taxonomy.go` and in this table together.

## 4. How the intermediate 1-D labels map to the pair

Some collectors store a single label for a holding in their own
database, such as `bond` or `fund`, instead of the pair. The left column
lists these 1-D labels, and this section says which pair each becomes.
Each adapter's classmap maps the label it reads to an `(asset_class,
vehicle)` pair before it emits a row, so a 1-D label never reaches gold.
The table is the shared reading of these labels. Five labels
(`private_equity`, `real_estate`, `metal`, `crypto`, `other`) are also
exposure values, with the same meaning.

| 1-D label | 2-D `(asset_class, vehicle)` |
| --- | --- |
| `equity` | `public_equity × stock` |
| `etf` | `public_equity × etf` (the residual default after exposure refinement) |
| `bond_etf` | `fixed_income × etf` |
| `fund` | vehicle `fund`; asset_class re-derived per fund (public_equity / fixed_income / real_estate / multi_asset / cash / …) |
| `bond` | `fixed_income × bond` |
| `option` | underlying `× option` (equity options → `public_equity`) |
| `future` | `public_equity × future` |
| `fx_forward` | `foreign_exchange × forward` |
| `fx_option` | `foreign_exchange × option` |
| `money_market` | `cash × fund` (money-market funds) or `cash × time_deposit` (contracts) |
| `otc_derivative` | `foreign_exchange × forward`, else `other × other` |
| `metal` | `metal × physical / etf / fund` |
| `crypto` | `crypto × physical / etf / fund` |
| `private_equity` | `private_equity × stock / option`, or `× etf` when listed |
| `spv` | `private_equity × spv` |
| `private_fund` | `private_equity / infrastructure / hedge_fund × fund` |
| `real_estate` | `real_estate × physical` |
| `convertible_note` | `private_debt × convertible_note` |
| `mortgage` | `real_estate × mortgage` |
| `other` | `other × other`, minus the recoverable cases above |

`fund` and `private_fund` are the only labels whose mapping needs real
classification logic. Every other mapping is mechanical.

## 5. Decisions of record

The calls made on the borderline cases, and why:

1. **Mortgages sit under `real_estate`** (netting), not a dedicated
   liability class.
2. **`hedge_fund` is an asset class, not a vehicle** — the manager's
   strategy is the exposure; matches private-banking allocation
   practice.
3. **Listed private-equity / listed infrastructure classify by
   exposure** (`private_equity × etf`, `infrastructure × fund`); the
   vehicle column preserves the liquidity fact.
4. **Escrow is `private_debt`**: a contingent receivable from a
   sale. It is the weakest call here, and the one to revisit if it
   distorts the private-debt bucket.
5. **Warrants → `option`, RSUs → `stock`** — no dedicated vehicles
   until a use case demands the split.
6. **`metal`, not `commodity`** — the metal holdings the sources
   surface are precious metals, and `metal` names the class without
   implying broad commodity exposure. A broad-commodities product
   would prompt either a rename or a sibling `commodity` class.
7. **Blends/target-date → `multi_asset`; absolute-return/long-short
   → `hedge_fund`.**
8. **Money-market funds are `cash`**, not fixed income.
9. **`demand_deposit` / `time_deposit`** name the two cash wrappers:
   at-sight account cash vs term-locked placements.
10. **Convertible notes default to `private_debt`, but the pair
    `private_equity × convertible_note` is admitted** for notes that
    are economically equity. One example is a 0%-interest pre-seed
    note with no repayment expectation, which either converts in the
    next round or writes to zero. Adapters emit `private_debt` (the
    legal form). An `instrument_overrides` entry pins the exposure to
    `private_equity` per holding.

## 6. Source signals per dimension (implementation guide)

Where each source's classification comes from, signal by signal. This
section is for developers.

| Source signal | Feeds | Notes |
| --- | --- | --- |
| CFI category + group (UBS, ISO 10962) | both | `E`→(public_equity, stock), group `EY` participation certs→structured_product; `CE`→etf, other `C`→fund; `D`→bond; `R`→right; `O`/`H`→option; `F`→future; `J`→forward (FX); `S`/`I`/`K`/`L`/`T`/`M`/unknown→other |
| UAC asset-class code (UBS) | asset_class | 0100→cash, 0300→public_equity, 0400→private-markets family, 0600→metal |
| OpenFIGI security type, through gold's class pass (every source) | both | outranks the adapter's own type; a type under the ISIN or CUSIP outranks one under the ticker; the reading of each type is in [DESIGN.md](DESIGN.md) §13.8 |
| `instrument.assetType` + `.type` (Schwab) | both | EQUITY→(public_equity, stock); COLLECTIVE_INVESTMENT+EXCHANGE_TRADED_FUND→(…, etf) |
| Statement section headers (Swissquote) | vehicle-leaning | "ETFs"/"Funds"/"Bonds"/"Shares"/"Options"/"Structured Products" |
| Description templates (ubs-web / historical PDFs) | both | "Reg.shs"/"Shs"/DRs/participation certs→stock, ETF umbrellas→etf, SICAV/fund→fund, "Actively Managed Certificate"→structured_product, precious-metals lines→(metal, physical) |
| Ticker/description shapes (fidelity family + schwab statements) | both | CUSIP-9→bond, `…X`→fund, `…XX`→money fund (cash), OCC→option, word-ETF or ETF-only issuer→etf |
| Security-name keywords (shared refiner) | asset_class | bullion / crypto / bond keywords refine exposure inside etf/fund vehicles |
| Collector kind (private-market + manual) | both | carta/angellist/equityzen/manual kinds map directly to pairs |
| `instrument_overrides` (config) | both | escape hatch; pins both `asset_class` and `vehicle` for a named instrument |
| Booking type / narrative on a trade (UBS statements) | both | last resort, on the TRADE row rather than the instrument: `SHARE`→(public_equity, stock), `SUBSCRIPTION RIGHT` and a narrative `ANR`→(…, right), `PRECIOUS METAL …` and the metal currency codes→(metal, physical), `CAPITAL CALL`→(private_equity, fund) |

Where a source pins only one dimension, the other defaults from the
pair tables above. A vehicle-only "Funds" section header, for example,
takes the exposure the fund's name states, and `public_equity` where
the name says nothing.

The last row is the only signal that lands on a fact row rather than
on the instrument. `transactions` carries its own pair, set only for
what the instrument cannot answer. An unstated half means "ask the
instrument", not `other`. [DESIGN.md §10.8](DESIGN.md) has the column
rules.
