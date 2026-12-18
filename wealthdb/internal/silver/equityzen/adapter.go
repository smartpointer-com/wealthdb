// Package equityzen projects the equityzen silver SQLite (EquityZen
// pre-IPO secondary marketplace — a buyer's own holdings) into canonical
// change records.
//
// Single-source, USD adapter for a buyer's book of membership interests in
// single-company SPVs and multi-company funds. The collector does the
// valuation + lifecycle work and stores an event-sourced position history
// plus a purchase/distribution cash ledger; this adapter forward-fills the
// positions and maps the ledger to transactions. Notable shapes:
//
//   - One account, a constant (the silver has no buyer-id column and the
//     holder has one relationship). "equityzen" is the custody account holding
//     the positions AND the double-entry transaction pairs (see
//     transactions.go): account_kind = custody (EquityZen administers the
//     interests; the buyer places no trades — cf. carta / angellist),
//     tax_wrapper = taxable_personal, management_style = self_directed (the
//     holder chooses which interests to hold; the GP management inside each
//     vehicle is not modeled; config overrides win).
//
//   - One instrument + position per offering (silver `offerings`, keyed by
//     deal_external_id — the SPV/fund interest, never merged). The
//     taxonomy pair from offerings.kind: exposure private_equity for both,
//     vehicle spv for a single-company SPV and fund for a multi-company
//     fund (classmap.go). Instrument name = the underlying company / fund label;
//     a single-company SPV also carries EquityZen's per-company symbol (an
//     EZ-internal ticker, surfaced so positions show a symbol like public
//     equities) — funds have none. No ISIN/CUSIP (private, non-quotable).
//
//   - Positions forward-filled from the event-sourced `positions` table
//     (silver migrations 0001/0002): for each event date the adapter emits
//     each deal's latest event on/before it (by event_seq), dropping the
//     is_open=0 (exited) ones — a COMPLETE portfolio per date, which is what
//     gold's as-of query reads. market_value is the collector's mark
//     (CLOSED-deal prices for SPVs; parsed capital-account-statement NAVs
//     for funds). quantity = shares_held for SPVs, NULL for funds (units
//     are not a share count). Silver dates are source ISO TEXT; the
//     adapter converts to unix seconds (strftime).
//
//   - book_value includes the execution fee charged on the purchase
//     (basis.go, docs/DESIGN.md §7.4). An SPV's is `cost_basis_remaining`,
//     the stake still held at the price paid, plus fee × shares held ÷
//     shares bought (at most the whole fee): derived / average /
//     included. A fund's is the capital paid in, gross (`offerings.basis`),
//     plus the whole fee: derived / paid_in / included. A purchase that
//     states no fee leaves it out, fees unknown.
//
//   - Transactions from the `cash_flows` ledger, as balanced double-entry
//     pairs on the custody account: a purchase -> deposit + buy (spv) or
//     deposit + contribution (fund); a distribution -> sell + withdrawal for
//     an SPV (a tax-transparent single-stock vehicle realizes the
//     underlying), or distribution + withdrawal for a multi-company fund
//     (which reinvests, so a payout is not a sale). A $0 distribution (an
//     exit with no proceeds) omits the $0 withdrawal. See transactions.go.
package equityzen

import (
	"context"
	"database/sql"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/lots"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/returns"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

const kindName = "equityzen"

// collectors are the collectors whose silver the kind reads
// (silver.Collector).
var collectors = []silver.Collector{
	{
		Name:    "equityzen",
		Display: "EquityZen",
		Group:   silver.GroupUnitedStates,
		Covers:  "pre-IPO shares bought on EquityZen",
		Files:   []string{"equityzen.db"},
	},
}

// init registers the kind (silver.Source).
//
// Returns: see returns.PrivateMarketLedgerPolicy for the double-entry
// custody-ledger rationale (transactions.go emits the pairs on the
// custody account). Lots: the cost basis of its SPV units and fund
// interests is what the source states, capital paid in, and no lot book
// describes it (docs/LOTS.md §6). The engine builds none and realizes a
// sale against the stated basis.
func init() {
	rp, lp := returns.PrivateMarketLedgerPolicy(), lots.StatedPolicy()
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
	db, err := silver.OpenReadOnlySQLite(spec.Path, "equityzen silver")
	if err != nil {
		return nil, err
	}
	return &Connection{db: db}, nil
}

type Connection struct {
	db      *sql.DB
	removed silver.Lazy[silver.Removals]
}

// removals is the read that Status, ChangeWindow and Snapshots each need,
// read once per connection (silver.Lazy). The connection opens one silver
// read-only for one load.
func (c *Connection) removals(ctx context.Context) (silver.Removals, error) {
	return c.removed.Get(func() (silver.Removals, error) { return c.readRemovals(ctx) })
}

func (c *Connection) Close() error { return silver.CloseDB(&c.db) }
