package trumpaccount

import (
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/silvertest"
)

// TestCanonicalGolden holds every record the adapter yields to
// testdata/canonical.jsonl, over one silver: two runs of an account whose
// position is valued at the account's value less its cash, the second at
// its last bar, and a ledger of trades, transfers and dividends.
func TestCanonicalGolden(t *testing.T) {
	path, db := newFixtureSilver(t)
	seedRun(t, db, 1000, "5.0000", "205.00", 990)
	seedPosition(t, db, 1000, inst, "2.00000000", "190.00")
	seedRun(t, db, 2000, "0.0000", "310.00", 2003)
	seedBar(t, db, 2000, 1950, "305.00")
	seedPosition(t, db, 2000, inst, "3.00000000", "290.00")
	seedLedger(t, db)
	silvertest.Golden(t, openAdapter(t, path), "testdata/canonical.jsonl")
}
