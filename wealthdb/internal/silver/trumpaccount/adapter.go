// Package trumpaccount projects the trumpaccount silver SQLite (the Trump
// accounts, US savings accounts for a minor under IRC §530A, read from
// trumpaccount.com over Robinhood's API) into canonical change records.
// collectors/trumpaccount/ holds the bronze and silver schema.
//
// Single-source, USD-only. Notable shapes:
//
//   - Every account is a brokerage account in the 530a tax wrapper. Its
//     contributions are invested in one fund by automatic market buys, so
//     its management style is automated.
//
//   - A position states its quantity and its cost, but no value. The
//     account's value does: the position's value is that value less the
//     account's cash (marks.go). The value is the series' last bar before
//     the run, a regular-session price as other sources mark a fund
//     at, unless the account moved since; else the headline.
//
//   - Holdings: a run's positions of an account and its portfolio cash
//     are emitted together or not at all (snapshots.go).
//
//   - The book value is the clearing cost basis the position states for
//     the quantity held, stamped stated / average / none, or else its
//     quantity at the average buy price, derived / average / none
//     (classmap.go).
//
//   - Transactions: each filled order is a buy or a sell, each completed
//     transfer a deposit or a withdrawal, each paid or reinvested
//     dividend a dividend (transactions.go).
package trumpaccount

import (
	"context"
	"database/sql"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/lots"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/returns"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

const kindName = "trumpaccount"

// collectors are the collectors whose silver the kind reads
// (silver.Collector).
var collectors = []silver.Collector{
	{
		Name:    kindName,
		Display: "Trump Account",
		Group:   silver.GroupUnitedStates,
		Covers:  "530A accounts",
		Files:   []string{"trumpaccount.db"},
	},
}

// init registers the kind (silver.Source).
//
// Returns: the bank policy, every transfer a flow, forward knobs
// defaulted. Whether gifts and employer or pilot contributions reach the
// transfers is open (collectors/trumpaccount/DESIGN.md §D).
// Lots: shadow at the average method. The source states an average cost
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
	db, err := silver.OpenReadOnlySQLite(spec.Path, "trumpaccount silver")
	if err != nil {
		return nil, err
	}
	return &Connection{db: db}, nil
}

type Connection struct {
	db *sql.DB
}

func (c *Connection) Close() error { return silver.CloseDB(&c.db) }
