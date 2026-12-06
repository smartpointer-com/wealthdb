package practice

import (
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/silvertest"
)

// TestCanonicalGolden holds every record the adapter yields to
// testdata/canonical.jsonl, over the rows of the adapter tests: the two
// accounts, two funds, two days of balances and positions, one
// transaction of each type the bank writes, and one of a type it does
// not.
func TestCanonicalGolden(t *testing.T) {
	silvertest.Golden(t, seeded(t), "testdata/canonical.jsonl")
}
