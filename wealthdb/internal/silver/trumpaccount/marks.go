package trumpaccount

import (
	"context"
	"database/sql"
	"sort"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// accountMark is the account's value as one run read it, and its cash.
type accountMark struct {
	snapshotAt int64
	account    string
	// total is the value series' headline at valuedAt, the instant of the
	// read; nil where the run read no value series.
	total    *canonical.Decimal
	valuedAt int64
	// barValue is the series' last point before the run opened, at barAt;
	// nil where none precedes it.
	barValue *canonical.Decimal
	barAt    int64
	// cash is nil where the run read none.
	cash *canonical.Decimal
}

// atLastBar is the mark at the series' last bar before the run. The
// headline is priced by the latest trade in any session, so outside the
// regular session it carries an extended-hours price. The series leaves
// those hours out, so its bars are regular-session values: the last one
// is the last close, or the latest bar of a session still open
// (collectors/trumpaccount/DESIGN.md §F). The bar holds while the
// account stood still. A transfer, a fill or a dividend after it changed
// the cash or the shares the bar was worth, and the headline stays.
func (m accountMark) atLastBar(moves accountMoves) accountMark {
	if m.barValue == nil || moves.between(m.account, m.barAt, m.valuedAt) {
		return m
	}
	m.total, m.valuedAt = m.barValue, m.barAt
	return m
}

// value values one run's positions of one account, and reports whether
// it could. The app states no value per position, only the account's
// whole value with its cash in it (DESIGN.md §F). A position held at zero
// is worth zero. The one position held above zero is worth the account's
// value less its cash, marked at the value's own instant where that is
// older than the run.
//
// It cannot value a run that read no value or no cash, holds more than
// one position, or whose value is below its cash.
func (m accountMark) value(positions []canonical.PositionChange) ([]canonical.PositionChange, bool) {
	if m.cash == nil {
		return nil, false
	}
	open := -1
	for i := range positions {
		q := positions[i].Quantity
		if q != nil && q.IsZero() {
			zero := canonical.NewDecimalFromInt(0)
			positions[i].MarketValue = &zero
			continue
		}
		if open >= 0 {
			return nil, false
		}
		open = i
	}
	if open < 0 {
		return positions, true
	}
	if m.total == nil {
		return nil, false
	}
	v := m.total.Sub(*m.cash)
	if v.IsNegative() {
		return nil, false
	}
	positions[open].MarketValue = &v
	if m.valuedAt > 0 && m.valuedAt < m.snapshotAt {
		positions[open].ValuedAt = m.valuedAt
	}
	return positions, true
}

// accountMoves is, per account, the instants its cash or its shares
// moved, ascending: each transfer's completion, each fill and each paid
// dividend.
type accountMoves map[string][]int64

func (c *Connection) accountMoves(ctx context.Context) (accountMoves, error) {
	const q = `
SELECT account_external_id, completed_at FROM transfers WHERE completed_at IS NOT NULL
UNION ALL
SELECT account_external_id, executed_at FROM executions WHERE executed_at IS NOT NULL
UNION ALL
SELECT account_external_id, paid_at FROM dividends WHERE paid_at IS NOT NULL
ORDER BY 1, 2`
	moves := accountMoves{}
	err := silver.ScanRows(ctx, c.db, "trumpaccount moves", q, func(rows *sql.Rows) error {
		var (
			acct string
			at   int64
		)
		if err := rows.Scan(&acct, &at); err != nil {
			return err
		}
		moves[acct] = append(moves[acct], at)
		return nil
	})
	return moves, err
}

// between reports whether the account moved after from and at or before
// to.
func (m accountMoves) between(account string, from, to int64) bool {
	at := m[account]
	i := sort.Search(len(at), func(k int) bool { return at[k] > from })
	return i < len(at) && at[i] <= to
}
