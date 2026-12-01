package erstebankat

import (
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/silvertest"
)

// TestCanonicalGolden holds every record the adapter yields over the
// shared seed fixture to testdata/canonical.jsonl, with a run before the
// load that lists a second card and a run after it that leaves that card
// out.
func TestCanonicalGolden(t *testing.T) {
	path, db := newFixture(t)
	seed(t, db)
	seedRunsLeavingACard(t, db)
	silvertest.Golden(t, openConn(t, path), "testdata/canonical.jsonl")
}
