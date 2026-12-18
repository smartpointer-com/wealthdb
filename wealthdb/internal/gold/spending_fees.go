package gold

import (
	"context"
	"database/sql"
	"fmt"
	"slices"
	"strings"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/returns"
)

// feeDaysPerYear annualizes a fee rate.
const feeDaysPerYear = 365

// FeeRow is one entity of `wealthdb spending fees` over one bucket: what it
// paid and what it held. The entity is a portfolio, else an account outside
// any portfolio (docs/SPENDING.md §7). Money columns are decimal strings in
// the output currency, a rate a ratio, nil where the row has none.
type FeeRow struct {
	Period           string // "2025-03", "2025-Q1", "2025" or "total"
	StartDay, EndDay int64  // the bucket's first and last day, epoch days

	SilverSourceID string
	EntityKind     string // portfolio | account
	EntityID       string
	EntityLabel    string

	Fees           *string // net of refunds
	FeesInvestment *string
	FeesBank       *string
	FeesATM        *string
	FeesOther      *string

	MeanValue *string  // mean over the days the entity held a value
	FeeRate   *float64 // Fees over MeanValue, annualized
	TWR       *float64 // the months that end in the bucket, chained

	Quality []string
}

// feeBucket is a window's calendar bucket, first and last day inclusive.
type feeBucket struct {
	label      string
	start, end int64
}

// feeBuckets cuts [from, to] into calendar buckets. A bucket keeps its
// calendar label where the window clips it.
func feeBuckets(from, to int64, period string) []feeBucket {
	if period == "total" {
		return []feeBucket{{"total", from, to}}
	}
	var out []feeBucket
	for start := from; start <= to; {
		t := time.Unix(start*SecondsPerDay, 0).UTC()
		var next time.Time
		switch period {
		case "monthly":
			next = time.Date(t.Year(), t.Month()+1, 1, 0, 0, 0, 0, time.UTC)
		case "annual":
			next = time.Date(t.Year()+1, time.January, 1, 0, 0, 0, 0, time.UTC)
		default: // quarterly
			next = time.Date(t.Year(), time.Month((int(t.Month())-1)/3*3+4), 1, 0, 0, 0, 0, time.UTC)
		}
		end := min(EpochDay(next.Unix())-1, to)
		out = append(out, feeBucket{PeriodLabel(t, period), start, end})
		start = end + 1
	}
	return out
}

// feeEntity accumulates one entity over one bucket, in the output currency.
type feeEntity struct {
	src, kind, id, label string
	fees                 map[string]*returns.Sum // by group; a refund counts against it
	unpriced             int
	spans                []*accountData
}

// feeLine is one spending line of primary BANK_FEES.
type feeLine struct {
	src, acct, portfolio, label string
	day                         int64
	group                       string
	cost                        *float64 // positive for a fee, negative for a refund; nil with no rate
}

// loadFeeLines reads the window's spending lines of primary BANK_FEES, each
// with its account's portfolio and its detailed group, turned to a cost.
func loadFeeLines(ctx context.Context, db *sql.DB, fromEpoch, toEpoch int64, outCcy string) ([]feeLine, error) {
	rows, err := db.QueryContext(ctx, `
		SELECT t.silver_source_id, t.account_external_id, COALESCE(a.portfolio_external_id, ''),
		       account_display_name(a.display_name, t.account_external_id),
		       t.occurred_at, fee_group(t.spend_detailed), -CAST(t.value_outccy AS DOUBLE)
		  FROM report_spending_transactions(?, ?, ?) t
		  LEFT JOIN accounts a ON a.silver_source_id = t.silver_source_id
		       AND a.account_external_id = t.account_external_id
		 WHERE t.spend_primary = ?`, fromEpoch, toEpoch, outCcy, canonical.BankFeesPrimary)
	if err != nil {
		return nil, fmt.Errorf("fee lines: %w", err)
	}
	defer rows.Close()
	var out []feeLine
	for rows.Next() {
		var (
			l  feeLine
			at int64
			c  sql.NullFloat64
		)
		if err := rows.Scan(&l.src, &l.acct, &l.portfolio, &l.label, &at, &l.group, &c); err != nil {
			return nil, fmt.Errorf("fee lines scan: %w", err)
		}
		l.day = EpochDay(at)
		if c.Valid {
			l.cost = &c.Float64
		}
		out = append(out, l)
	}
	return out, rows.Err()
}

// RunFees computes the fee view. p carries the window, the output currency,
// the config's returns settings and the bucket size in Period.
func RunFees(ctx context.Context, db *sql.DB, p ReturnParams) ([]FeeRow, error) {
	ds, err := loadRunDataset(ctx, db, p)
	if err != nil {
		return nil, err
	}
	lines, err := loadFeeLines(ctx, db, p.FromEpoch, p.ToEpoch, p.OutCcy)
	if err != nil {
		return nil, err
	}
	names, err := loadPortfolioNames(ctx, db)
	if err != nil {
		return nil, err
	}
	return computeFees(ds, lines, names, p), nil
}

// computeFees is the fee rows: per bucket, the entities with a fee line, the
// largest cost first.
func computeFees(ds *returnsDataset, lines []feeLine, portfolioNames map[string]string, p ReturnParams) []FeeRow {
	if len(lines) == 0 {
		return nil
	}
	from, to := feeSpan(ds, lines, p)
	months := feeMonths(ds, p)
	var out []FeeRow
	for _, b := range feeBuckets(from, to, p.Period) {
		entities := map[string]*feeEntity{}
		for _, l := range lines {
			if l.day < b.start || l.day > b.end {
				continue
			}
			key := l.entityKey()
			e := entities[key]
			if e == nil {
				e = l.newEntity(portfolioNames, ds)
				entities[key] = e
			}
			if l.cost == nil {
				e.unpriced++
			} else {
				e.paid(l.group, *l.cost)
			}
		}
		if len(entities) == 0 {
			continue
		}
		rows := make([]FeeRow, 0, len(entities))
		for _, e := range entities {
			rows = append(rows, e.row(b, months[feeKey(e.src, e.kind, e.id)]))
		}
		slices.SortFunc(rows, func(x, y FeeRow) int {
			if c := compareCost(y, x); c != 0 {
				return c
			}
			return strings.Compare(x.SilverSourceID+"\x00"+x.EntityID+"\x00"+x.EntityKind,
				y.SilverSourceID+"\x00"+y.EntityID+"\x00"+y.EntityKind)
		})
		out = append(out, rows...)
	}
	return out
}

// feeSpan is the window's first and last day, inside the data: an open
// start reads as the first day anything was held or paid.
func feeSpan(ds *returnsDataset, lines []feeLine, p ReturnParams) (from, to int64) {
	first, last := lines[0].day, ds.globalMax
	for _, l := range lines {
		first, last = min(first, l.day), max(last, l.day)
	}
	for day := range ds.holdings.netWorth {
		first = min(first, day)
	}
	return max(EpochDay(p.FromEpoch), first), min(EpochDay(p.ToEpoch), last)
}

func compareCost(x, y FeeRow) int {
	a, _ := parseFloatPtr(x.Fees)
	b, _ := parseFloatPtr(y.Fees)
	switch {
	case a < b:
		return -1
	case a > b:
		return 1
	}
	return 0
}

// feeKey keys a fee entity by its source, its kind (a grain's entity
// word) and its id. A line, an entity and a monthly return row must key
// alike, or the entity gets no monthly rows.
func feeKey(src, kind, id string) string { return acctKey(src, acctKey(kind, id)) }

func (l feeLine) entityKey() string {
	if l.portfolio != "" {
		return feeKey(l.src, grainPortfolios.entity, l.portfolio)
	}
	return feeKey(l.src, grainAccounts.entity, l.acct)
}

// newEntity is the line's entity, with the accounts whose value it holds: every
// asset account of the portfolio, or the account. A portfolio's mortgages and
// cards are left out, as its return leaves them out; an account that is a card
// or a mortgage holds its own balance.
func (l feeLine) newEntity(portfolioNames map[string]string, ds *returnsDataset) *feeEntity {
	e := &feeEntity{src: l.src, kind: grainAccounts.entity, id: l.acct, label: l.label, fees: map[string]*returns.Sum{}}
	if l.portfolio != "" {
		e.kind, e.id, e.label = grainPortfolios.entity, l.portfolio, l.portfolio
		if n, ok := portfolioNames[acctKey(l.src, l.portfolio)]; ok {
			e.label = n
		}
	}
	for _, set := range []map[string]*accountData{ds.accts, ds.holdings.cards} {
		for _, a := range set {
			switch {
			case a.src != l.src:
			case l.portfolio == "" && a.acct == l.acct:
				e.spans = append(e.spans, a)
			case l.portfolio != "" && a.portfolio == l.portfolio && !debtKind(a.kind):
				e.spans = append(e.spans, a)
			}
		}
	}
	return e
}

// feeMonths is each entity's monthly rows of the since-inception runs of
// `returns portfolios` and `returns accounts`, keyed as a feeLine's entity:
// the rows report_returns holds, which the fee tiles chain. The account rows
// of accounts inside a portfolio are never read.
func feeMonths(ds *returnsDataset, p ReturnParams) map[string][]ReturnRow {
	out := map[string][]ReturnRow{}
	for _, g := range []*grain{grainPortfolios, grainAccounts} {
		w := p.defaultRun(g.name, "monthly", p.OutCcy, 0, ds.globalMax*SecondsPerDay)
		w.Method = "twr"
		for _, r := range computeReturns(ds, w) {
			if !r.IsSummary {
				key := feeKey(r.SilverSourceID, g.entity, r.EntityID)
				out[key] = append(out[key], r)
			}
		}
	}
	return out
}

// chainMonths compounds the returns of the months that end in the bucket. A
// month with no return, or one that lost everything, is left out, as the
// fee tiles' chain_returns leaves it out. It returns nil with nothing to chain,
// and the months' quality tags.
func chainMonths(months []ReturnRow, b feeBucket) (*float64, []string) {
	growth, chained := 1.0, false
	var tags []string
	for _, m := range months {
		if m.EndDay < b.start || m.EndDay > b.end {
			continue
		}
		tags = append(tags, m.Quality...)
		if m.TWR != nil && *m.TWR > -1 {
			growth *= 1 + *m.TWR
			chained = true
		}
	}
	if !chained {
		return nil, dedupeStrings(tags)
	}
	return f64(growth - 1), dedupeStrings(tags)
}

// paid adds a line's cost to its group. The sums are exact, so no figure
// follows the order of the lines.
func (e *feeEntity) paid(group string, cost float64) {
	s := e.fees[group]
	if s == nil {
		s = &returns.Sum{}
		e.fees[group] = s
	}
	s.Add(cost)
}

// group is what the entity paid in a fee group, net of refunds.
func (e *feeEntity) group(g string) float64 {
	if s := e.fees[g]; s != nil {
		return s.Total()
	}
	return 0
}

// meanValue is the entity's mean value over the bucket's days on which it
// held one, and how many days those were. The sum is exact, so the mean
// does not follow the order of the entity's accounts.
func (e *feeEntity) meanValue(b feeBucket) (float64, int64) {
	var sum returns.Sum
	var days int64
	for day := b.start; day <= b.end; day++ {
		alive := false
		for _, a := range e.spans {
			if v, ok := a.valueAt(day); ok {
				sum.Add(v)
				alive = true
			}
		}
		if alive {
			days++
		}
	}
	if days == 0 {
		return 0, 0
	}
	return sum.Total() / float64(days), days
}

// feeRate is the yearly fee rate, a ratio, of total paid over days on
// which the entity held mean on average; nil where it held no value. The
// fee tiles read it as fee_rate_pct.
func feeRate(total, mean float64, days int64) *float64 {
	if !(mean > valueTol) {
		return nil
	}
	return f64(total / mean * feeDaysPerYear / float64(days))
}

func (e *feeEntity) row(b feeBucket, months []ReturnRow) FeeRow {
	r := FeeRow{Period: b.label, StartDay: b.start, EndDay: b.end,
		SilverSourceID: e.src, EntityKind: e.kind, EntityID: e.id, EntityLabel: e.label}
	// Every group, a label fee_group may add included.
	var sum returns.Sum
	for g := range e.fees {
		sum.Add(e.group(g))
	}
	total := sum.Total()
	r.Fees = decStr(total)
	r.FeesInvestment = decStr(e.group(canonical.FeeGroupInvestment))
	r.FeesBank = decStr(e.group(canonical.FeeGroupBank))
	r.FeesATM = decStr(e.group(canonical.FeeGroupATM))
	r.FeesOther = decStr(e.group(canonical.FeeGroupOther))
	mean, days := e.meanValue(b)
	if days > 0 {
		r.MeanValue = decStr(mean)
	}
	if r.FeeRate = feeRate(total, mean, days); r.FeeRate == nil {
		r.Quality = append(r.Quality, "no_mean_value")
	}
	if days > 0 && days < b.end-b.start+1 {
		r.Quality = append(r.Quality, "part_window_value")
	}
	if e.unpriced > 0 {
		r.Quality = append(r.Quality, fmt.Sprintf("unpriced_fees=%d", e.unpriced))
	}
	twr, tags := chainMonths(months, b)
	r.TWR = twr
	if r.TWR == nil {
		r.Quality = append(r.Quality, "no_return")
	}
	r.Quality = append(r.Quality, tags...)
	return r
}

// debtKind reports an account kind that is a debt
// (canonical.AccountKindRow.Liability).
func debtKind(kind string) bool {
	return canonical.AccountKind(kind).Liability()
}
