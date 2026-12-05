package loader_test

import (
	"context"
	"path/filepath"
	"testing"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/gold"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/loader"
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
