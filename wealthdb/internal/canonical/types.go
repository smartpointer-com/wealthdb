package canonical

import (
	"encoding/json"
	"math"
	"slices"
	"time"
)

// DeclaredSourceID is the silver_source_id of the accounts a
// deployment DECLARES rather than collects (config `declared_accounts`):
// the holder's own accounts at institutions the product does not
// track, written so that a rule can name one as the far side of a
// movement. Reserved: no collected source may take the id, so a
// declaration can never collide with a collected account, and a report
// that groups by source sees the declarations as their own bucket
// rather than blanking a real source's.
const DeclaredSourceID = "declared"

// AccountChange is one upsert into gold's `accounts` table.
// Nullable columns are *T; non-nullable columns are T.
type AccountChange struct {
	SilverSourceID    string
	AccountExternalID string
	AccountKind       AccountKind
	DisplayName       *string
	BaseCurrency      *string
	RelationshipID    *string
	// Nickname is a free-text label the source supplies; a config
	// override fills it where the source has none.
	Nickname *string
	// AccountCategory is a free-text bank-supplied descriptor —
	// UBS's "Custody / Cash-Custody", Schwab's "Personal" /
	// "Custodial", anything the source provides verbatim. Useful
	// as supplementary metadata; for the structured taxonomy use
	// TaxWrapper and ManagementStyle below.
	AccountCategory *string
	// TaxWrapper is the account's tax / regulatory registration
	// — taxable_personal (default), traditional_ira, 529,
	// pillar_3a, trust_non_grantor, etc. Orthogonal to
	// AccountKind (the technical container) and ManagementStyle
	// (who places trades). Adapters populate from silver where
	// possible; config overrides win on overlap.
	TaxWrapper *TaxWrapper
	// ManagementStyle is who places trades — self_directed
	// (default), advisory, discretionary, automated. Orthogonal
	// to AccountKind and TaxWrapper.
	ManagementStyle *ManagementStyle
	// PortfolioExternalID names the parent portfolio in the
	// `portfolios` table that this account belongs to; a source
	// with no portfolio grouping leaves it nil. Accounts whose
	// PortfolioExternalID is nil aggregate into the sentinel
	// NULL portfolio per silver_source in
	// `wealthdb holdings portfolios`.
	PortfolioExternalID *string
	// FirstSeenAt is the earliest snapshot_at where this account
	// has been observed in the current batch. Gold takes the min
	// with whatever's already stored.
	FirstSeenAt int64
	// LastSeenAt is the latest snapshot_at observed in this batch.
	// Gold takes the max with what's stored.
	LastSeenAt int64
	Payload    json.RawMessage
}

// PortfolioChange is one upsert into gold's `portfolios` table.
// Portfolios are wealth-management wrappers that group component
// accounts; only some sources emit them. They do not hold positions
// or cash directly; their value is the sum of their component
// accounts'. See docs/DESIGN.md §13.8 and §7.2.
type PortfolioChange struct {
	SilverSourceID      string
	PortfolioExternalID string
	DisplayName         *string
	BaseCurrency        *string
	RelationshipID      *string
	Nickname            *string
	FirstSeenAt         int64
	LastSeenAt          int64
	Payload             json.RawMessage
}

// InstrumentChange is one upsert into gold's `instruments` table.
type InstrumentChange struct {
	SilverSourceID       string
	InstrumentExternalID string
	// AssetClass is the exposure and Vehicle the wrapper — the 2-D
	// instrument taxonomy (TAXONOMY.md). Both required.
	AssetClass  AssetClass
	Vehicle     Vehicle
	ISIN        *string
	CUSIP       *string
	Symbol      *string
	Name        *string
	Currency    *string
	FirstSeenAt int64
	LastSeenAt  int64
	Payload     json.RawMessage
}

// PositionChange is one insert into gold's `positions` table.
type PositionChange struct {
	SilverSourceID string
	SnapshotAt     int64
	// ValuedAt is the instant the mark is from, where it is not the
	// snapshot's own. A portal that marks a holding on event dates and
	// is read later states, at the read, a roster whose marks are
	// older than the roster: the snapshot is dated at the read and each
	// position at its mark. 0 means the mark is as of SnapshotAt.
	ValuedAt             int64
	AccountExternalID    string
	PositionKey          string
	InstrumentExternalID *string
	// AssetClass (exposure) + Vehicle (wrapper): the 2-D taxonomy.
	AssetClass AssetClass
	Vehicle    Vehicle
	Currency   string
	Quantity   *Decimal
	// MarketValue is the holding's full value in Currency: accrued
	// interest and a dividend declared but not yet paid are in it.
	// AccruedInterest says how much of it they are.
	MarketValue *Decimal
	// BookValue is the holding's cost basis in Currency, nil where the
	// source states none. Basis stamps it: set both with SetBookValue
	// (basis.go), and never one without the other.
	BookValue *Decimal
	Basis     Basis
	// AccruedInterest is the part of MarketValue that has accrued
	// (interest since the last coupon, a declared dividend not yet
	// paid), nil where the source states none.
	AccruedInterest *Decimal
	// AcquisitionDate is a calendar date (no time component). Stored
	// as DATE in DuckDB. Use time.Time at UTC midnight. It is the
	// earliest acquisition where the source states one; a position
	// with lots takes its earliest lot's.
	AcquisitionDate *time.Time
	Payload         json.RawMessage
}

// CashBalanceChange is one insert into gold's `cash_balances` table.
type CashBalanceChange struct {
	SilverSourceID    string
	SnapshotAt        int64
	AccountExternalID string
	Currency          string
	BalanceKind       BalanceKind
	Amount            Decimal
	Payload           json.RawMessage
}

// CoverageChange is one insert into gold's `snapshot_coverage` table: the
// source reports the account whole at SnapshotAt. The batch's positions
// and cash balances of the account stamped at that instant are all the
// account held then, and an account with none held nothing. Gold ends a
// key at the first such instant after its last observation that omits
// it, or sooner where an inferred ending comes first (DESIGN.md §10.7).
// A source states it only for an account it read in full at that
// instant; a run that skipped the account, or read only its holdings or
// only its cash, states nothing for it.
type CoverageChange struct {
	SilverSourceID    string
	SnapshotAt        int64
	AccountExternalID string
}

// FxRateChange is one insert into gold's `fx_rates` table.
type FxRateChange struct {
	SilverSourceID string
	SnapshotAt     int64
	BaseCurrency   string
	QuoteCurrency  string
	MidRate        Decimal
	BidRate        *Decimal
	AskRate        *Decimal
	Payload        json.RawMessage
}

// TransactionChange is one insert into gold's `transactions` table.
//
// Sign convention for GrossAmount / NetAmount (see sign.go for
// the per-kind table and ApplyCanonicalSign helper that adapters
// use to enforce it):
//
//	Single-entry, from the account's perspective.
//	Positive  → balance increase (deposit, dividend, coupon,
//	            sell proceeds, transfer_in).
//	Negative  → balance decrease (withdrawal, fee, tax, buy
//	            cost, transfer_out).
//
// Summing NetAmount across an account's transactions for a
// period equals that account's net cash flow over the period.
// Sources differ in their raw conventions (Schwab API returns
// signed amounts; UBS MT940 returns absolute amounts plus a
// debit/credit flag); the per-source adapter normalizes to this
// convention before assigning to NetAmount / GrossAmount.
type TransactionChange struct {
	SilverSourceID        string
	TransactionExternalID string
	OccurredAt            int64
	AccountExternalID     string
	InstrumentExternalID  *string
	// AssetClass and Vehicle are what was TRADED, in the same 2-D
	// taxonomy `positions` and `instruments` carry (TAXONOMY.md):
	// exposure and wrapper. An option on a share is
	// (`public_equity`, `option`) — the exposure is the underlying's
	// and the option is how it was held, which is why a wrapper value
	// never appears in AssetClass.
	//
	// They are columns rather than a lookup through the instrument for
	// the reason `positions` carries them: one instrument is traded in
	// more than one wrapper, so the trio with the instrument is the
	// grain. Both empty where the adapter has nothing to add, which is
	// every row that is not a securities trade and most that are — the
	// instrument's own pair answers for those.
	//
	// Best-effort and denormalized by decision: a transaction points at
	// no position and no lot, because most feeds cannot state which.
	AssetClass AssetClass
	Vehicle    Vehicle
	// InstrumentHint is the token the adapter looked the instrument up
	// by and FAILED on — a valor, a fund name, a ticker, whatever the
	// feed states. Set only where InstrumentExternalID is nil.
	//
	// It exists so the config override that closes the tail has one key
	// for every source. The alternative was for the loader to reach
	// into each feed's payload for a differently-named field, which
	// would put three source-shaped parsers in the one layer that is
	// supposed to be source-blind.
	//
	// Stored (gold migration 0098) rather than consumed and dropped:
	// the token is what a person authoring that link needs to see, and
	// `instrument_external_id IS NULL AND instrument_hint IS NOT NULL`
	// is exactly the set still to close.
	InstrumentHint string
	Kind           TxKind
	Currency       string
	GrossAmount    *Decimal
	NetAmount      *Decimal
	Quantity       *Decimal
	Price          *Decimal
	// Description is a free-text label provided by the adapter
	// when an instrument/account/event identifier doesn't carry
	// enough context on its own. Used as a fallback for the
	// `name` column in CLI output when the instruments-table
	// join misses (typical for Schwab dividends where the
	// payload only has a cash leg plus a top-level description
	// like "VANGUARD TOTAL STOCK MKT ETF"). See gold migration
	// 0005 and docs/adapters/*.md. It is the narrative alone — what
	// the bank wrote; the payer's own message goes in Memo.
	Description *string
	// Memo is the payer's own free text about the row, where the
	// source carries one (the message typed on a UBS e-banking
	// order); nil everywhere else. The gold writer stores it at the
	// END of the description, after DescriptionMemoSeparator
	// (memo.go), so the narrative keeps leading: the memo never
	// enters the merchant signature and never fires a built-in rule.
	// Adapters never compose the join themselves — the writer folds a
	// separator the narrative happens to carry before joining, which
	// is what keeps the separator unambiguous in gold.
	Memo *string
	// Counterparty is the merchant / payee the event settled with.
	// An adapter sets it where its source names one, and leaves it nil
	// otherwise. It is not merely informational — it is the input to
	// the merchant signature that groups spend, so the formatting an
	// adapter emits is a stated contract: drift re-keys merchants. Gold
	// migration 0038.
	Counterparty *string
	// ProviderCategory is the provider's own filing of the row,
	// verbatim: a card issuer's spend category ("Groceries",
	// "Travel", …) or a bank's booking type ("ATM WITHDRAWAL",
	// "NTRF", …). Supplementary metadata; never normalized on the
	// way in. The spending provider tier translates it per silver
	// kind (internal/spending/providermap.go).
	ProviderCategory *string
	// CheckNumber is the number written on a paper check drawn on the
	// holder's own account, verbatim, kept so a row can be matched
	// against the holder's own paper records. Nil nearly everywhere.
	//
	// An adapter sets it only on an OUTFLOW. The field names an
	// outgoing payment, and the sign test is what keeps it meaning
	// that: a bank may put its own instrument reference in the same
	// silver column on an incoming credit, and a deposit export may
	// head that column "Check or Slip #", where a slip number rides in
	// on an inflow. Gold migration 0075.
	CheckNumber *string
	// Action is what the row does to the lots of its instrument where
	// its kind and the sign of its quantity do not say it: the deposit
	// of a coin from its airdrop, a corporate action's rule, an option
	// leg booked on its stock. Only the source's own words
	// tell such rows apart, so the adapter states the verdict here and
	// the lot engine reads it (gold's transactions.action). Empty on
	// every other row.
	Action  TxAction `json:",omitempty"`
	Payload json.RawMessage
}

// TxAction is what a transaction does to the lots of its instrument,
// as the lot engine reads it (docs/LOTS.md §3). The empty action leaves
// the reading to the row's kind and the sign of its quantity.
type TxAction string

const (
	// TxActionIgnore moves no lot.
	TxActionIgnore TxAction = "ignore"
	// TxActionIn and TxActionOut are the legs of a move: paired, the
	// lots move with it; alone, a receipt of unknown cost or a
	// departure with no proceeds.
	TxActionIn  TxAction = "in"
	TxActionOut TxAction = "out"
	// TxActionIncome is a receipt in kind, at its market value.
	TxActionIncome TxAction = "income"
	// TxActionAcquired is a purchase at market value: the coin a dust
	// sweep converts the dust into.
	TxActionAcquired TxAction = "acquired"
	// TxActionConverted is a sale at market value: the dust a sweep
	// converts.
	TxActionConverted TxAction = "converted"
	// TxActionSpend is a spend at market value.
	TxActionSpend TxAction = "spend"
	// TxActionFee is a fee paid in kind, at market value.
	TxActionFee TxAction = "fee"
	// TxActionLost and TxActionGift relieve lots with no proceeds: lost
	// or stolen, or given away.
	TxActionLost TxAction = "lost"
	TxActionGift TxAction = "gift"
	// TxActionThirdCurrencyFee is a trade, read by its kind, whose fee
	// is in neither of its currencies, so its amounts do not hold it:
	// the engine values the fee and adds it to the cost of a buy or
	// takes it off the proceeds of a sale.
	TxActionThirdCurrencyFee TxAction = "third_currency_fee"
	// The rules of a corporate action: a reorganization pairs the day's
	// legs, a return of capital lowers the cost, cash in lieu sells the
	// fraction, an expiry disposes at zero, and a cash-only action
	// moves no lot.
	TxActionReorganization  TxAction = "reorganization"
	TxActionReturnOfCapital TxAction = "return_of_capital"
	TxActionCashInLieu      TxAction = "cash_in_lieu"
	TxActionExpiry          TxAction = "expiry"
	TxActionCashOnly        TxAction = "cash_only"
)

// TxActions are the actions an adapter may state, the empty action aside.
var TxActions = []TxAction{
	TxActionIgnore, TxActionIn, TxActionOut, TxActionIncome, TxActionAcquired,
	TxActionConverted, TxActionSpend, TxActionFee, TxActionLost, TxActionGift,
	TxActionThirdCurrencyFee, TxActionReorganization, TxActionReturnOfCapital,
	TxActionCashInLieu, TxActionExpiry, TxActionCashOnly,
}

// Valid reports whether a is the empty action or one of TxActions.
func (a TxAction) Valid() bool { return a == "" || slices.Contains(TxActions, a) }

// Status is the return value of silver.Connection.Status(). See
// docs/DESIGN.md §6.2 for semantics. All timestamps are Unix
// seconds UTC; -1 is the "no observable state" sentinel.
type Status struct {
	OldestSnapshotAt    int64
	LatestSnapshotAt    int64
	OldestTransactionAt int64
	LatestTransactionAt int64
	LatestChangeNumber  int64
	// ObservedSnapshotsThrough is the instant through which the silver's
	// holdings reflect the source: the latest run that read them, or the
	// end of the latest statement a corpus holds. A quiet source is
	// observed through its latest run, however old its latest fact is.
	ObservedSnapshotsThrough int64
	// ObservedTransactionsThrough is the instant through which the
	// silver holds the source's ledger without a gap: the end of the
	// first gapless stretch its runs' fetch windows cover, where a
	// silver records the windows, else its latest run.
	ObservedTransactionsThrough int64
}

// UnknownStatus is a Status with every field at the -1 sentinel, the
// start of every adapter's Status.
func UnknownStatus() Status {
	return Status{
		OldestSnapshotAt: -1, LatestSnapshotAt: -1,
		OldestTransactionAt: -1, LatestTransactionAt: -1,
		LatestChangeNumber:       -1,
		ObservedSnapshotsThrough: -1, ObservedTransactionsThrough: -1,
	}
}

// Window is the return value of silver.Connection.ChangeWindow().
// See docs/DESIGN.md §6.2.
type Window struct {
	// Start is the earliest changed timestamp in this window
	// (inclusive). Unix seconds UTC.
	Start int64
	// End is the latest changed timestamp in this window (inclusive).
	End int64
	// NewChangeNumber is the value the gold-side high_watermark
	// should advance to after the changes for this window have
	// been committed.
	NewChangeNumber int64
	// HasChanges is false when there's nothing to apply — the
	// caller skips Snapshots/Transactions and may still advance
	// the watermark.
	HasChanges bool
	// Spans narrow the window for the reference records of a source
	// whose kinds of record change over spans of their own (a filing's
	// period facts reach back years where its compositions do not), by
	// kind (RefFundDays and the others). Where Spans is set, a kind it
	// does not name has no changes; where it is nil, every kind spans
	// Start..End. SpanOf reads it.
	Spans map[string]Span
	// Full says the window is the source's whole history: the adapter
	// re-emits everything it holds, and the load deletes the source's
	// rows whole rather than over a span. Start and End are then the
	// integer limits (FullWindow), so a reader that binds them reads
	// every row. A window that is not full encodes without it.
	Full bool `json:",omitempty"`
}

// FullWindow is the window with changes of a source that re-emits its
// whole history, advancing to newChangeNumber.
func FullWindow(newChangeNumber int64) Window {
	return Window{Start: math.MinInt64, End: math.MaxInt64, NewChangeNumber: newChangeNumber,
		HasChanges: true, Full: true}
}

// Span is an inclusive range of instants, Unix seconds UTC.
type Span struct{ Start, End int64 }

// The kinds of reference record a window bounds on spans of their own:
// the fund-days (a fund's compositions and their lines, attributes,
// counterparties, risk rows, returns and characteristics of one day),
// the security identities, the security facts, the period facts and the
// dividend events.
const (
	RefFundDays       = "fund_days"
	RefSecurities     = "securities"
	RefSecurityFacts  = "security_facts"
	RefPeriodFacts    = "period_facts"
	RefDividendEvents = "dividend_events"
)

// RefKinds are the five kinds of reference record.
var RefKinds = []string{RefFundDays, RefSecurities, RefSecurityFacts, RefPeriodFacts, RefDividendEvents}

// SpanOf is the span kind's records change over in w, false where they
// do not change.
func (w Window) SpanOf(kind string) (Span, bool) {
	if w.Spans == nil {
		return Span{w.Start, w.End}, w.HasChanges
	}
	s, ok := w.Spans[kind]
	return s, ok
}

// Changes says kind's records change in w (SpanOf).
func (w Window) Changes(kind string) bool {
	_, ok := w.SpanOf(kind)
	return ok
}

// SnapshotBatch is one batch yielded by a SnapshotStream.Next call.
// Adapters multiplex change records of different types into one
// batch. The loader writes each batch's facts (positions,
// position_lots, cash_balances, fx_rates, the coverage and the
// reference records) as it arrives and folds the dimensions
// (portfolios, accounts, instruments) to upsert once the stream drains
// (docs/DESIGN.md §8.4);
// gold declares no foreign keys, so the order within the load's
// transaction does not matter.
//
// The reference records (refdata.go) are dated by as_of, which plays
// SnapshotAt's part: the load's windowed delete clears them by it.
type SnapshotBatch struct {
	Portfolios   []PortfolioChange
	Accounts     []AccountChange
	Instruments  []InstrumentChange
	Positions    []PositionChange
	PositionLots []PositionLotChange
	CashBalances []CashBalanceChange
	FxRates      []FxRateChange
	// Covers are the accounts the batch reports whole, each at an
	// instant (CoverageChange).
	Covers []CoverageChange

	FundCompositions []FundCompositionChange
	FundLines        []FundLineChange
	// Reference holds the rows of the tables RefTables declares, at most
	// one entry per table as AppendRef builds them.
	Reference []RefRows

	RateObservations []RateObservationChange
	StatedPeriods    []StatedPeriodChange
	ExposureReports  []ExposureReportChange
	CapitalAccounts  []CapitalAccountChange
}

// ReferenceRows is the number of reference records in b.
func (b *SnapshotBatch) ReferenceRows() int {
	n := len(b.FundCompositions) + len(b.FundLines) +
		len(b.RateObservations) + len(b.StatedPeriods) + len(b.ExposureReports) + len(b.CapitalAccounts)
	for _, r := range b.Reference {
		n += len(r.Rows)
	}
	return n
}

// AppendRef adds row, a value per column of t, to b's rows of t.
func (b *SnapshotBatch) AppendRef(t *RefTable, row []any) {
	for i := range b.Reference {
		if b.Reference[i].Table == t {
			b.Reference[i].Rows = append(b.Reference[i].Rows, row)
			return
		}
	}
	b.Reference = append(b.Reference, RefRows{Table: t, Rows: [][]any{row}})
}

// RefRowsOf is every row of t in b, in the order the batch holds them.
func (b *SnapshotBatch) RefRowsOf(t *RefTable) [][]any {
	var out [][]any
	for _, r := range b.Reference {
		if r.Table == t {
			out = append(out, r.Rows...)
		}
	}
	return out
}

// SetSource sets SilverSourceID on every record of b. Adapters leave
// it empty so they need not know their own registered name; the loader
// is authoritative.
func (b *SnapshotBatch) SetSource(id string) {
	setSource(b.Portfolios, id, func(r *PortfolioChange) *string { return &r.SilverSourceID })
	setSource(b.Accounts, id, func(r *AccountChange) *string { return &r.SilverSourceID })
	setSource(b.Instruments, id, func(r *InstrumentChange) *string { return &r.SilverSourceID })
	setSource(b.Positions, id, func(r *PositionChange) *string { return &r.SilverSourceID })
	setSource(b.PositionLots, id, func(r *PositionLotChange) *string { return &r.SilverSourceID })
	setSource(b.CashBalances, id, func(r *CashBalanceChange) *string { return &r.SilverSourceID })
	setSource(b.FxRates, id, func(r *FxRateChange) *string { return &r.SilverSourceID })
	setSource(b.Covers, id, func(r *CoverageChange) *string { return &r.SilverSourceID })
	setSource(b.FundCompositions, id, func(r *FundCompositionChange) *string { return &r.SilverSourceID })
	setSource(b.FundLines, id, func(r *FundLineChange) *string { return &r.SilverSourceID })
	setSource(b.Reference, id, func(r *RefRows) *string { return &r.SilverSourceID })
	setSource(b.RateObservations, id, func(r *RateObservationChange) *string { return &r.SilverSourceID })
	setSource(b.StatedPeriods, id, func(r *StatedPeriodChange) *string { return &r.SilverSourceID })
	setSource(b.ExposureReports, id, func(r *ExposureReportChange) *string { return &r.SilverSourceID })
	setSource(b.CapitalAccounts, id, func(r *CapitalAccountChange) *string { return &r.SilverSourceID })
}

// TransactionBatch is one batch yielded by a TransactionStream.Next call.
type TransactionBatch struct {
	Transactions []TransactionChange
}

// SetSource sets SilverSourceID on every record of b, as
// SnapshotBatch.SetSource does.
func (b *TransactionBatch) SetSource(id string) {
	setSource(b.Transactions, id, func(r *TransactionChange) *string { return &r.SilverSourceID })
}

// setSource sets the source id field of every row to id.
func setSource[T any](rows []T, id string, field func(*T) *string) {
	for i := range rows {
		*field(&rows[i]) = id
	}
}
