package main

import (
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/loader"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// Every entry names adapter kinds this binary registers and a date that
// has come: a Since still ahead would reload its sources at every load
// until that day.
func TestTheDeclaredReloadsAreWellFormed(t *testing.T) {
	kinds := silver.Kinds()
	for _, r := range loader.Reloads {
		if since, err := time.Parse(time.DateOnly, r.Since); err != nil {
			t.Errorf("%+v: Since: %v", r, err)
		} else if since.After(time.Now().UTC()) {
			t.Errorf("%+v: Since is still ahead", r)
		}
		if len(r.Kinds) == 0 || r.Why == "" {
			t.Errorf("%+v: names no kind or no reason", r)
		}
		for _, k := range r.Kinds {
			if !slices.Contains(kinds, k) {
				t.Errorf("%+v: %q is no adapter kind (known: %v)", r, k, kinds)
			}
		}
	}
}

// loadedOnceThenDue loads cfg's schwab-test source, then sets
// loader.Reloads so that it is due: registered before a declared change.
// A test that calls it is never parallel.
func loadedOnceThenDue(t *testing.T, cfg string) (goldPath string) {
	t.Helper()
	freshGoldFor(t, cfg)
	if _, se, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatalf("first load: code=%d stderr=%s", code, se)
	}
	goldPath = goldPathFromCfg(cfg)
	execGold(t, goldPath, `UPDATE silver_sources SET first_loaded_at = 0
                            WHERE silver_source_id = 'schwab-test'`)
	saved := loader.Reloads
	loader.Reloads = []loader.Reload{{Kinds: []string{"schwab"},
		Since: "2000-01-01", Why: "the adapter reads a new column"}}
	t.Cleanup(func() { loader.Reloads = saved })
	return goldPath
}

// A source registered before a declared change loads afresh at its next
// load, once, and keeps its paid symbol verdicts; the reset registers it
// again, so the load after that is an ordinary one.
func TestALoadReloadsOnceASourceAnUpgradeAsksFor(t *testing.T) {
	cfg := setupCLITest(t)
	goldPath := loadedOnceThenDue(t, cfg)
	execGold(t, goldPath, `
        INSERT INTO symbol_resolutions (silver_source_id, lookup_kind, lookup_value,
                                        symbol, resolved_at, model_name)
        VALUES ('schwab-test', 'name', 'Example Growth Fund', 'EXGF', 100, 'test-model')`)

	so, se, code := run(t, "-c", cfg, "load", "-a")
	if code != 0 {
		t.Fatalf("load: code=%d stderr=%s", code, se)
	}
	want := "load: schwab-test: loaded afresh, once, for this version of wealthdb: the adapter reads a new column"
	if !strings.Contains(so, want) || !strings.Contains(so, "(watermark -1 → ") {
		t.Errorf("no reload, or not from an empty watermark:\n%s", so)
	}
	if strings.Contains(so, "holdings accounts") {
		t.Errorf("a reload named the first report, as a first load does:\n%s", so)
	}
	if n := countGold(t, goldPath, `SELECT COUNT(*) FROM silver_sources
            WHERE silver_source_id = 'schwab-test' AND first_loaded_at > 0`); n != 1 {
		t.Errorf("the reset did not register the source again: %d", n)
	}
	if n := countGold(t, goldPath, `SELECT COUNT(*) FROM symbol_resolutions
            WHERE silver_source_id = 'schwab-test'`); n != 1 {
		t.Errorf("the reload dropped the symbol verdicts: %d left", n)
	}

	so, se, code = run(t, "-c", cfg, "load", "-a")
	if code != 0 {
		t.Fatalf("second load: code=%d stderr=%s", code, se)
	}
	if strings.Contains(so, "loaded afresh") || !strings.Contains(so, "load: schwab-test: up-to-date") {
		t.Errorf("the second load reloaded again, or loaded something:\n%s", so)
	}
}

// A reload asked for by name is no declared one: it says nothing of a
// version.
func TestAReloadByNameOfADueSourceSaysNothingOfAVersion(t *testing.T) {
	cfg := setupCLITest(t)
	loadedOnceThenDue(t, cfg)
	so, se, code := run(t, "-c", cfg, "reload", "schwab-test")
	if code != 0 {
		t.Fatalf("reload: code=%d stderr=%s", code, se)
	}
	if strings.Contains(so, "loaded afresh") || !strings.Contains(so, "reload: schwab-test: reset + ") {
		t.Errorf("want the reload's own line only:\n%s", so)
	}
}

// A declared reload that cannot be read fails its source's load, which
// leaves the source as it was.
func TestADeclaredReloadThatCannotBeReadFailsTheLoad(t *testing.T) {
	cfg := setupCLITest(t)
	goldPath := loadedOnceThenDue(t, cfg)
	before := countGold(t, goldPath, `SELECT COUNT(*) FROM transactions`)
	loader.Reloads[0].Since = "5 Dec 2000"
	_, se, code := run(t, "-c", cfg, "load", "-a")
	if code == 0 || !strings.Contains(se, "load: schwab-test: loader.Reloads") {
		t.Errorf("code=%d, stderr=%s; want the source's failure", code, se)
	}
	if after := countGold(t, goldPath, `SELECT COUNT(*) FROM transactions`); after != before {
		t.Errorf("transactions %d -> %d; want the source as it was", before, after)
	}
}
