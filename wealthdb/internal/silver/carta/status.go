package carta

import (
	"context"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// contentSpan is the MIN/MAX snapshot_at across the position-bearing content
// tables. carta reconstructs one download into event-dated deltas (an
// exercise, a later acquisition, a quarterly NAV), which sit years
// before the download. The observable snapshot range tracks THIS span, not
// dump_runs (the download time).
const contentSpan = `
SELECT MIN(snapshot_at), MAX(snapshot_at) FROM (
    SELECT snapshot_at FROM entities
    UNION ALL SELECT snapshot_at FROM securities
    UNION ALL SELECT snapshot_at FROM fund_metrics
)`

// clock: a new download, any dump past the watermark, re-emits the whole
// history (silver.FullSpan), so every reconstructed delta and every
// ledger row reaches gold. The snapshot range spans the
// event-dated content, the days a fund's carried value changes
// (fundcarry.go), and the removals and K-1 period ends (snapshots.go);
// the transaction range is the cash-flow days (flow_at) of the ledger
// (transactions.go). A fund's calls can precede its first statement, so
// those days can fall outside the content span. A silver without flow_at
// states no ledger. The change number is the newest dump, one row per
// ingested bronze run, so an idle reload is a no-op.
func (c *Connection) clock() silver.Clock {
	var ledger []string
	if c.schema.flowAt {
		ledger = []string{silver.Range("cash_flows", "flow_at")}
	}
	return silver.Clock{
		Kind:     "carta",
		Runs:     silver.LatestDump,
		Snapshot: []string{contentSpan},
		Extra:    c.snapshotDates,
		Ledger:   ledger,
		Observed: silver.Observed{Runs: `SELECT MAX(snapshot_at) FROM dump_runs WHERE dry_run = 0`},
		Pin:      true,
		Mode:     silver.FullSpan{},
	}
}

// reach is the latest removal and K-1 period end, -1 where there is none.
func (c *Connection) reach(ctx context.Context) (int64, error) {
	removals, err := c.removals(ctx)
	if err != nil {
		return -1, err
	}
	inKind, err := c.inKind(ctx)
	if err != nil {
		return -1, err
	}
	return inKind.Reach(removals.Reach(-1)), nil
}

// snapshotDates are the carry dates, the removals and the K-1 period ends.
func (c *Connection) snapshotDates(ctx context.Context) (lo, hi int64, err error) {
	ledger, err := c.ledger(ctx)
	if err != nil {
		return -1, -1, err
	}
	lo, hi = -1, -1
	for _, t := range ledger.carryDates() {
		if lo == -1 || t < lo {
			lo = t
		}
		hi = max(hi, t)
	}
	r, err := c.reach(ctx)
	return lo, max(hi, r), err
}

// removals, inKind and ledger are the reads that Status, ChangeWindow and
// Snapshots each need, read once per connection (silver.Lazy): the
// removals, the K-1 distributions and the fund ledger. The connection
// opens one silver read-only for one load.
func (c *Connection) removals(ctx context.Context) (silver.Removals, error) {
	return c.removed.Get(func() (silver.Removals, error) { return c.readRemovals(ctx) })
}

func (c *Connection) inKind(ctx context.Context) (*silver.InKind, error) {
	return c.k1.Get(func() (*silver.InKind, error) { return c.readInKind(ctx) })
}

func (c *Connection) ledger(ctx context.Context) (fundLedger, error) {
	return c.funds.Get(func() (fundLedger, error) { return c.loadFundLedger(ctx) })
}

// Status and ChangeWindow are the clock's (silver.Clock).
func (c *Connection) Status(ctx context.Context) (canonical.Status, error) {
	return c.clock().Status(ctx, c.db)
}

func (c *Connection) ChangeWindow(ctx context.Context, since int64) (canonical.Window, error) {
	return c.clock().ChangeWindow(ctx, c.db, since)
}
