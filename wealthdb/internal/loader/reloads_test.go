package loader_test

import (
	"context"
	"path/filepath"
	"testing"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/gold"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/loader"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/silvertest"
)

// withReloads sets loader.Reloads for one test. Such a test is never
// parallel: the list is package state.
func withReloads(t *testing.T, rs []loader.Reload) {
	t.Helper()
	saved := loader.Reloads
	loader.Reloads = rs
	t.Cleanup(func() { loader.Reloads = saved })
}

func TestReloadDueOnlyForASourceOfTheKindRegisteredBeforeTheChange(t *testing.T) {
	g, err := gold.OpenFresh(filepath.Join(t.TempDir(), "gold.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer g.Close()
	change := time.Date(2026, 12, 5, 0, 0, 0, 0, time.UTC).Unix()
	for _, row := range []struct {
		id    string
		first int64
	}{{"before", change - 1}, {"on-the-day", change}} {
		if _, err := g.Exec(`INSERT INTO silver_sources (silver_source_id,
                silver_kind, silver_path, high_watermark, first_loaded_at,
                last_loaded_at) VALUES (?, 'fred', '/silver.db', 1, ?, ?)`,
			row.id, row.first, row.first); err != nil {
			t.Fatal(err)
		}
	}
	withReloads(t, []loader.Reload{
		{Kinds: []string{"ecb"}, Since: "2026-12-04", Why: "an ecb change before both"},
		{Kinds: []string{"fred"}, Since: "2026-12-05", Why: "fred reads a new column"},
	})
	ld := loader.New(g)
	for _, c := range []struct{ id, kind, want string }{
		{"before", "fred", "fred reads a new column"},
		{"on-the-day", "fred", ""},
		{"never-loaded", "fred", ""},
		{"before", "ecb", ""},
	} {
		got, err := ld.ReloadDue(context.Background(), loader.SourceSpec{ID: c.id, Kind: c.kind})
		if err != nil || got != c.want {
			t.Errorf("ReloadDue(%s, %s) = %q, %v; want %q", c.id, c.kind, got, err, c.want)
		}
	}
	withReloads(t, []loader.Reload{{Kinds: []string{"fred"}, Since: "5 Dec 2026"}})
	if _, err := ld.ReloadDue(context.Background(), loader.SourceSpec{ID: "before", Kind: "fred"}); err == nil {
		t.Error("a Since that is no date was accepted")
	}
}

// A load afresh that fails after its reset rolls the reset back: the
// source keeps its rows, its registration and its first load, and is
// still due.
func TestAFreshLoadThatFailsLeavesTheSourceAsItWas(t *testing.T) {
	ctx := context.Background()
	silverPath, s := newSilver(t, "../silver/fred/testdata/silver_schema.sql")
	const d1 = 1_767_312_000 // 2026-01-02
	silvertest.Exec(t, s, `INSERT INTO dump_runs VALUES (1790000000, 2, '/x/1')`)
	silvertest.Exec(t, s, `INSERT INTO fx_rates VALUES (?, 'CHF', 'USD', '0.8', '{}')`, d1)
	silvertest.Exec(t, s, `INSERT INTO rates (as_of, series_id, value) VALUES (?, 'DGS10', '4.18')`, d1)

	g, err := gold.OpenFresh(filepath.Join(t.TempDir(), "gold.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer g.Close()
	ld := loader.New(g)
	spec := loader.SourceSpec{ID: "fred", Kind: "fred", Path: silverPath}
	if _, err := ld.Load(ctx, spec); err != nil {
		t.Fatalf("Load: %v", err)
	}
	const state = `SELECT (SELECT COUNT(*) FROM fx_rates) * 1000 + (SELECT COUNT(*) FROM rate_observations) * 100
	    + (SELECT COUNT(*) FROM silver_sources WHERE silver_source_id = 'fred')`
	var first int64
	if err := g.QueryRow(`SELECT first_loaded_at FROM silver_sources WHERE silver_source_id = 'fred'`).Scan(&first); err != nil {
		t.Fatal(err)
	}
	before := goldCount(t, g, state)
	if before != 1101 {
		t.Fatalf("after the first load: %d, want 1 FX rate, 1 rate and the source", before)
	}

	// A rate that is no number fails the read, after the reset.
	silvertest.Exec(t, s, `INSERT INTO rates (as_of, series_id, value) VALUES (?, 'DTB3', 'not a number')`, d1)
	withReloads(t, []loader.Reload{{Kinds: []string{"fred"},
		Since: time.Unix(first, 0).UTC().AddDate(0, 0, 1).Format(time.DateOnly), Why: "fred reads a new column"}})
	spec.Fresh = true
	if _, err := ld.Load(ctx, spec); err == nil {
		t.Fatal("a load afresh of a silver that cannot be read succeeded")
	}
	if after := goldCount(t, g, state); after != before {
		t.Errorf("after the failed load: %d, want %d", after, before)
	}
	var again int64
	if err := g.QueryRow(`SELECT first_loaded_at FROM silver_sources WHERE silver_source_id = 'fred'`).Scan(&again); err != nil || again != first {
		t.Errorf("first_loaded_at = %d, %v; want %d", again, err, first)
	}
	if why, err := ld.ReloadDue(ctx, spec); err != nil || why == "" {
		t.Errorf("ReloadDue = %q, %v; want the source still due", why, err)
	}
}

// A load with its reset (an in-place reload) resets inside the load's
// own transaction. One that fails leaves the source as it was, its
// symbol verdicts included; one that succeeds starts the source over,
// and drops the verdicts as a reset does, where a load afresh keeps
// them.
func TestALoadWithItsResetThatFailsLeavesTheSourceAsItWas(t *testing.T) {
	ctx := context.Background()
	silverPath, s := newSilver(t, "../silver/fred/testdata/silver_schema.sql")
	const d1 = 1_767_312_000 // 2026-01-02
	silvertest.Exec(t, s, `INSERT INTO dump_runs VALUES (1790000000, 2, '/x/1')`)
	silvertest.Exec(t, s, `INSERT INTO fx_rates VALUES (?, 'CHF', 'USD', '0.8', '{}')`, d1)
	silvertest.Exec(t, s, `INSERT INTO rates (as_of, series_id, value) VALUES (?, 'DGS10', '4.18')`, d1)

	g, err := gold.OpenFresh(filepath.Join(t.TempDir(), "gold.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer g.Close()
	ld := loader.New(g)
	spec := loader.SourceSpec{ID: "fred", Kind: "fred", Path: silverPath}
	if _, err := ld.Load(ctx, spec); err != nil {
		t.Fatalf("Load: %v", err)
	}
	if _, err := g.Exec(`INSERT INTO symbol_resolutions VALUES ('fred', 'name', 'Example Fund', 'EXF', 1, 'm')`); err != nil {
		t.Fatal(err)
	}
	const state = `SELECT (SELECT COUNT(*) FROM fx_rates) * 1000 + (SELECT COUNT(*) FROM rate_observations) * 100
	    + (SELECT COUNT(*) FROM silver_sources WHERE silver_source_id = 'fred') * 10
	    + (SELECT COUNT(*) FROM symbol_resolutions WHERE silver_source_id = 'fred')`
	if before := goldCount(t, g, state); before != 1111 {
		t.Fatalf("before the reload: %d, want 1 FX rate, 1 rate, the source and its verdict", before)
	}

	// A rate that is no number fails the read, after the reset.
	silvertest.Exec(t, s, `INSERT INTO rates (as_of, series_id, value) VALUES (?, 'DTB3', 'not a number')`, d1)
	spec.Reset = true
	if _, err := ld.Load(ctx, spec); err == nil {
		t.Fatal("a load of a silver that cannot be read succeeded")
	}
	if after := goldCount(t, g, state); after != 1111 {
		t.Errorf("after the failed load: %d, want 1111", after)
	}

	silvertest.Exec(t, s, `DELETE FROM rates WHERE series_id = 'DTB3'`)
	if _, err := ld.Load(ctx, spec); err != nil {
		t.Fatalf("Load with its reset: %v", err)
	}
	if after := goldCount(t, g, state); after != 1110 {
		t.Errorf("after the reload: %d, want the rows again and no verdict", after)
	}
}
