package main

import (
	"bytes"
	"context"
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/loader"
)

// The load is the last command a setup names. A `load -a` that brings a
// source's first holdings ends by naming the first report and the help;
// a later one, a reload, and the load of one source do not.
func TestAFirstLoadNamesTheFirstReport(t *testing.T) {
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	pointer := "The data is loaded. To see each account and what it is worth, run:\n\n      wealthdb -c " +
		shellWord(cfg) + " holdings accounts\n\nwealthdb -c " + shellWord(cfg) + " help lists the other reports.\n"

	so, se, code := run(t, "-c", cfg, "load", "-a")
	if code != 0 {
		t.Fatalf("load: code=%d stderr=%s", code, se)
	}
	if !strings.HasSuffix(so, "\n"+pointer) {
		t.Errorf("the first load does not end with the first report:\n%s", so)
	}

	so, se, code = run(t, "-c", cfg, "load", "-a")
	if code != 0 {
		t.Fatalf("second load: code=%d stderr=%s", code, se)
	}
	if strings.Contains(so, "holdings accounts") {
		t.Errorf("a later load names the first report again:\n%s", so)
	}

	// The rebuild loads every source into an empty file, each from its
	// first row, and the in-place reload resets each first.
	for _, args := range [][]string{{"reload", "-a"}, {"reload", "-a", "--in-place"}} {
		so, se, code = run(t, append([]string{"-c", cfg}, args...)...)
		if code != 0 {
			t.Fatalf("%v: code=%d stderr=%s", args, code, se)
		}
		if !strings.Contains(so, "reload: schwab-test: ") || strings.Contains(so, "holdings accounts") {
			t.Errorf("%v reloads nothing, or names the first report:\n%s", args, so)
		}
	}
}

func TestTheLoadOfOneSourceNamesNoReport(t *testing.T) {
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	so, se, code := run(t, "-c", cfg, "load", "schwab-test")
	if code != 0 {
		t.Fatalf("load: code=%d stderr=%s", code, se)
	}
	if !strings.Contains(so, "(watermark -1 → ") || strings.Contains(so, "holdings accounts") {
		t.Errorf("no first load, or it names the first report:\n%s", so)
	}
}

// A source of market data holds no account: a household that adds one
// loads its first rates and names no report.
func TestAFirstLoadOfMarketDataNamesNoReport(t *testing.T) {
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if so, se, code := run(t, "-c", cfg, "load", "-a"); code != 0 || !strings.Contains(so, "holdings accounts") {
		t.Fatalf("load: code=%d, no first report:\n%s%s", code, so, se)
	}

	dir := filepath.Dir(cfg)
	fred := filepath.Join(dir, "fred.db")
	schema, err := os.ReadFile("../../internal/silver/fred/testdata/silver_schema.sql")
	if err != nil {
		t.Fatal(err)
	}
	db, err := sql.Open("sqlite", "file:"+fred)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if _, err := db.Exec(string(schema) + `
	    INSERT INTO dump_runs VALUES (1790000000, 2, '/x/1');
	    INSERT INTO fx_rates VALUES (1767312000, 'CHF', 'USD', '0.8', '{}');
	    INSERT INTO rates (as_of, series_id, value) VALUES (1767312000, 'DGS10', '4.18');`); err != nil {
		t.Fatal(err)
	}
	body := fmt.Sprintf(`{"gold_db": %q, "default_currency": "USD", "silver_sources": [
	    {"id":"schwab-test","kind":"schwab","path":%q},
	    {"id":"fred","kind":"fred","path":%q}]}`,
		goldPathFromCfg(cfg), filepath.Join(dir, "schwab.db"), fred)
	if err := os.WriteFile(cfg, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}

	so, se, code := run(t, "-c", cfg, "load", "-a")
	if code != 0 {
		t.Fatalf("load with fred: code=%d stderr=%s", code, se)
	}
	if !strings.Contains(so, "load: fred: ") || !strings.Contains(so, "(watermark -1 → ") || strings.Contains(so, "holdings accounts") {
		t.Errorf("fred's first load is missing, or names the first report:\n%s", so)
	}
}

// The practice bank's accounts, and the demo's, whose kind no collector
// writes, are accounts; rates and fund data are not.
func TestHoldsAccounts(t *testing.T) {
	for kind, want := range map[string]bool{
		"schwab": true, "practice": true, "synthetic": true,
		"fred": false, "ecb": false, "curves": false, "refdata": false,
	} {
		if got := holdsAccounts(loader.SourceSpec{Kind: kind, Path: "/data/" + kind + ".db"}); got != want {
			t.Errorf("holdsAccounts(%s) = %v, want %v", kind, got, want)
		}
	}
}

// The setup's own first report is the one a first `load -a` names.
func TestTheSetupShowsTheFirstReport(t *testing.T) {
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, se, code := run(t, "-c", cfg, "load", "-a"); code != 0 {
		t.Fatalf("load: code=%d stderr=%s", code, se)
	}
	want := mustRun(t, "-c", cfg, "holdings", "accounts")
	var got bytes.Buffer
	g := globalFlags{ConfigPath: cfg, now: func() time.Time { return fixtureToday }}
	if err := setupReport(context.Background(), g, nil, &got); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(want, "schwab-test") || got.String() != want {
		t.Errorf("the setup's report:\n%s\nwant holdings accounts:\n%s", got.String(), want)
	}
}
