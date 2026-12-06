// Package practice projects the practice silver SQLite (the practice
// bank, a stand-in for a real bank whose data is all invented) into
// canonical change records. collectors/practice/ holds the generator, the
// bronze and the silver schema.
//
// Single-source, in the one currency its accounts state. Notable shapes:
//
//   - The checking account is a cash account and the investment account
//     a brokerage account, both in the taxable personal wrapper and
//     self-directed. A type the bank adds later is `other`.
//
//   - Silver states each day's close: an account's cash, and each fund's
//     units, value and cost. A day is one snapshot at its last second
//     (silver.DayEndOffset), after every transaction of the day.
//
//   - The book value is the cost the bank states for the units held,
//     their average cost, stamped stated / average / none.
//
//   - A transaction is booked at noon UTC of its day plus its sequence,
//     so a day's rows keep the bank's order. The bank's type gives the
//     kind, and a transfer's sign its direction (classmap.go). The payee
//     is the counterparty and the bank's category the provider category,
//     which the spending and income reports file by with no model
//     (spending/vocab_practice.go).
package practice

import (
	"context"
	"database/sql"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/lots"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/returns"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

const kindName = "practice"

// collectors are the collectors whose silver the kind reads
// (silver.Collector).
var collectors = []silver.Collector{
	{
		Name:    kindName,
		Display: "Practice Bank",
		Group:   silver.GroupTesting,
		Covers:  "invented data, to try wealthdb without a real bank",
		Files:   []string{"practice.db"},
	},
}

// init registers the kind (silver.Source).
//
// Returns: the bank policy, every transfer a flow, forward knobs
// defaulted.
// Lots: shadow at the average method. The bank states an average cost
// for its positions and no lots, so the replay fills nothing; `gains
// check` compares its ledger with the stated cost (docs/LOTS.md §6, §9).
func init() {
	rp, lp := returns.DefaultReturnsPolicy(returns.BankFlowPolicy()), lots.ShadowPolicy()
	silver.Register(silver.Source{
		Kind:       kindName,
		Open:       (&Adapter{}).Open,
		Collectors: collectors,
		Returns:    &rp,
		Lots:       &lp,
	})
}

type Adapter struct{}

func (*Adapter) Open(_ context.Context, spec silver.OpenSpec) (silver.Connection, error) {
	db, err := silver.OpenReadOnlySQLite(spec.Path, "practice silver")
	if err != nil {
		return nil, err
	}
	return &Connection{db: db}, nil
}

type Connection struct {
	db *sql.DB
}

func (c *Connection) Close() error { return silver.CloseDB(&c.db) }
