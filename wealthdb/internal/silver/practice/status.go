package practice

import (
	"context"
	"fmt"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// closeAt is the instant a day's snapshot is stamped at, over a table
// whose snapshot_at is the day: its last second.
var closeAt = fmt.Sprintf("snapshot_at + %d", silver.DayEndOffset)

// bookedAt is the instant a transaction is booked at: noon UTC of its
// day plus its sequence within the account and day.
const bookedAt = "booked_at + 43200 + sequence"

// clock: every download states the days of its window again, and silver
// keeps one row per day, so a run past the watermark re-emits the whole
// history (silver.FullSpan). An idle reload is a no-op: the change number
// is the latest run, and the source is observed through it.
func (c *Connection) clock() silver.Clock {
	return silver.Clock{
		Kind: kindName,
		Runs: silver.LatestDump,
		Snapshot: []string{
			silver.Range("balances", closeAt),
			silver.Range("positions", closeAt),
		},
		Ledger: []string{silver.Range("transactions", bookedAt)},
		Pin:    true,
		Mode:   silver.FullSpan{},
	}
}

// Status and ChangeWindow are the clock's (silver.Clock).
func (c *Connection) Status(ctx context.Context) (canonical.Status, error) {
	return c.clock().Status(ctx, c.db)
}

func (c *Connection) ChangeWindow(ctx context.Context, since int64) (canonical.Window, error) {
	return c.clock().ChangeWindow(ctx, c.db, since)
}
