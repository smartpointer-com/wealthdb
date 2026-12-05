package trumpaccount

import (
	"context"
	"fmt"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// clock: every run re-reads the accounts' whole history, so a run past
// the watermark re-emits all of it (silver.FullSpan). An idle reload is a
// no-op: the change number is the latest run, and the source is observed
// through it.
func (c *Connection) clock() silver.Clock {
	return silver.Clock{
		Kind: kindName,
		Runs: silver.LatestDump,
		Snapshot: []string{
			silver.Range("dump_runs", "snapshot_at"),
			silver.Range("accounts", "snapshot_at"),
			silver.Range("positions", "snapshot_at"),
		},
		Ledger: []string{
			bookedRange("orders", orderAt, orderBooked),
			bookedRange("transfers", transferAt, transferBooked),
			bookedRange("dividends", dividendAt, dividendBooked),
		},
		Pin:  true,
		Mode: silver.FullSpan{},
	}
}

// Status and ChangeWindow are the clock's (silver.Clock).
func (c *Connection) Status(ctx context.Context) (canonical.Status, error) {
	return c.clock().Status(ctx, c.db)
}

func (c *Connection) ChangeWindow(ctx context.Context, since int64) (canonical.Window, error) {
	return c.clock().ChangeWindow(ctx, c.db, since)
}

// bookedRange is silver.Range of column over the rows that book a
// transaction (Transactions), so a declared dividend or an order that
// never filled moves no end of the ledger.
func bookedRange(table, column, booked string) string {
	return fmt.Sprintf(`SELECT (SELECT MIN(%[2]s) FROM %[1]s WHERE %[3]s), `+
		`(SELECT MAX(%[2]s) FROM %[1]s WHERE %[3]s)`, table, column, booked)
}
