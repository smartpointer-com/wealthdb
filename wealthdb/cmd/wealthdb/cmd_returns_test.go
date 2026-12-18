package main

import (
	"context"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/config"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/gold"
)

// setupReturnsGold seeds a synthetic gold DB file (a flow-complete brokerage, a
// mortgage liability, a NAV-only holding, plus a USD→CHF rate) and returns a
// config path pointing at it. Drives the returns command end-to-end via Run().
func setupReturnsGold(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	goldPath := filepath.Join(dir, "wealthdb.db")

	db, err := gold.OpenFresh(goldPath)
	if err != nil {
		t.Fatalf("open gold: %v", err)
	}
	ctx := context.Background()

	for _, s := range [][2]string{{"schwab", "schwab"}, {"manualre", "manual"}} {
		if _, err := db.ExecContext(ctx, `
			INSERT INTO silver_sources(silver_source_id, silver_kind, silver_path,
				high_watermark, first_loaded_at, last_loaded_at)
			VALUES (?, ?, ?, -1, 0, 0)`, s[0], s[1], "/tmp/"+s[0]+".db"); err != nil {
			t.Fatalf("seed source %s: %v", s[0], err)
		}
	}

	day := func(y int, m time.Month, dd int) int64 {
		return time.Date(y, m, dd, 12, 0, 0, 0, time.UTC).Unix()
	}
	t0, tMid, t1 := day(2024, time.January, 2), day(2024, time.April, 1), day(2024, time.July, 2)

	if _, err := db.ExecContext(ctx, `
		INSERT INTO fx_rates(silver_source_id, snapshot_at, base_currency, quote_currency, mid_rate)
		VALUES ('schwab', ?, 'USD', 'CHF', CAST('1.1' AS DECIMAL(20,10)))`, day(2024, time.January, 1)); err != nil {
		t.Fatalf("seed fx: %v", err)
	}

	usd := "USD"
	d := func(n int64) *canonical.Decimal { v := canonical.NewDecimalFromInt(n); return &v }
	seed := func(fn func(*gold.Writer) error) {
		tx, err := db.BeginTx(ctx, nil)
		if err != nil {
			t.Fatalf("begin: %v", err)
		}
		if err := fn(gold.NewWriter(tx)); err != nil {
			_ = tx.Rollback()
			t.Fatalf("seed: %v", err)
		}
		if err := tx.Commit(); err != nil {
			t.Fatalf("commit: %v", err)
		}
	}

	seed(func(w *gold.Writer) error {
		return w.UpsertAccounts(ctx, []canonical.AccountChange{
			{SilverSourceID: "schwab", AccountExternalID: "BROK1", AccountKind: canonical.AccountKindBrokerage,
				DisplayName: strp("Brokerage"), BaseCurrency: &usd, FirstSeenAt: t0, LastSeenAt: t1},
			{SilverSourceID: "schwab", AccountExternalID: "MORT1", AccountKind: canonical.AccountKindMortgage,
				DisplayName: strp("Mortgage"), BaseCurrency: &usd, FirstSeenAt: t0, LastSeenAt: t1},
			{SilverSourceID: "manualre", AccountExternalID: "RE1", AccountKind: canonical.AccountKindOther,
				DisplayName: strp("Real estate"), BaseCurrency: &usd, FirstSeenAt: t0, LastSeenAt: t1},
		})
	})
	seed(func(w *gold.Writer) error {
		if err := w.InsertPositions(ctx, []canonical.PositionChange{
			{SilverSourceID: "schwab", SnapshotAt: t0, AccountExternalID: "BROK1", PositionKey: "AAA",
				AssetClass: canonical.AssetClassPublicEquity, Vehicle: canonical.VehicleStock, Currency: "USD", MarketValue: d(1000)},
			{SilverSourceID: "schwab", SnapshotAt: t1, AccountExternalID: "BROK1", PositionKey: "AAA",
				AssetClass: canonical.AssetClassPublicEquity, Vehicle: canonical.VehicleStock, Currency: "USD", MarketValue: d(1200)},
			{SilverSourceID: "schwab", SnapshotAt: t0, AccountExternalID: "MORT1", PositionKey: "M",
				AssetClass: canonical.AssetClassPublicEquity, Vehicle: canonical.VehicleStock, Currency: "USD", MarketValue: d(-500)},
			{SilverSourceID: "schwab", SnapshotAt: t1, AccountExternalID: "MORT1", PositionKey: "M",
				AssetClass: canonical.AssetClassPublicEquity, Vehicle: canonical.VehicleStock, Currency: "USD", MarketValue: d(-480)},
			{SilverSourceID: "manualre", SnapshotAt: t0, AccountExternalID: "RE1", PositionKey: "RE",
				AssetClass: canonical.AssetClassPublicEquity, Vehicle: canonical.VehicleStock, Currency: "USD", MarketValue: d(2000)},
			{SilverSourceID: "manualre", SnapshotAt: t1, AccountExternalID: "RE1", PositionKey: "RE",
				AssetClass: canonical.AssetClassPublicEquity, Vehicle: canonical.VehicleStock, Currency: "USD", MarketValue: d(2100)},
		}); err != nil {
			return err
		}
		return w.InsertTransactions(ctx, []canonical.TransactionChange{{
			SilverSourceID: "schwab", TransactionExternalID: "TX1", OccurredAt: tMid,
			AccountExternalID: "BROK1", Kind: canonical.TxKindDeposit, Currency: "USD", NetAmount: d(100),
		}})
	})
	seed(func(w *gold.Writer) error {
		return w.InsertReference(ctx, &canonical.SnapshotBatch{StatedPeriods: []canonical.StatedPeriodChange{{
			SilverSourceID: "schwab", AccountExternalID: "BROK1", Currency: "USD", SourceSHA256: "00ab00cd",
			PeriodStart:  time.Date(2024, time.April, 1, 0, 0, 0, 0, time.UTC).Unix(),
			AsOf:         time.Date(2024, time.April, 30, 0, 0, 0, 0, time.UTC).Unix(),
			NetAdditions: d(100), EndingValue: d(1100),
		}}})
	})
	if err := db.Close(); err != nil {
		t.Fatalf("close gold: %v", err)
	}

	return writeGoldCfg(t, goldPath)
}

func strp(s string) *string { return &s }

func TestReturnsCLIEndToEnd(t *testing.T) {
	t.Parallel()
	cfg := setupReturnsGold(t)

	t.Run("accounts both total", func(t *testing.T) {
		so, se, code := run(t, "-c", cfg, "returns", "accounts", "-x", "USD", "--method", "both", "--period", "total")
		if code != 0 {
			t.Fatalf("exit=%d stderr=%s", code, se)
		}
		for _, want := range []string{"twr_pct", "mwr_pct", "Brokerage", "nonpositive_base", "nav_only"} {
			if !strings.Contains(so, want) {
				t.Errorf("stdout missing %q:\n%s", want, so)
			}
		}
	})

	t.Run("global in CHF resolves via FX", func(t *testing.T) {
		so, se, code := run(t, "-c", cfg, "returns", "global", "-x", "CHF")
		if code != 0 {
			t.Fatalf("exit=%d stderr=%s", code, se)
		}
		if !strings.Contains(so, "start_CHF") {
			t.Errorf("CHF header missing:\n%s", so)
		}
	})

	t.Run("period variants + sources", func(t *testing.T) {
		for _, p := range []string{"monthly", "quarterly", "annual", "total"} {
			if _, se, code := run(t, "-c", cfg, "returns", "sources", "--period", p); code != 0 {
				t.Errorf("--period %s exit=%d stderr=%s", p, code, se)
			}
		}
	})

	t.Run("json and csv", func(t *testing.T) {
		so, se, code := run(t, "-c", cfg, "returns", "accounts", "-f", "json", "--method", "both")
		if code != 0 {
			t.Fatalf("json exit=%d stderr=%s", code, se)
		}
		if !strings.Contains(so, "\"twr\"") && !strings.Contains(so, "twr") {
			t.Errorf("json missing twr field:\n%s", so)
		}
		if _, _, code := run(t, "-c", cfg, "returns", "accounts", "-f", "csv"); code != 0 {
			t.Errorf("csv exit=%d", code)
		}
	})

	t.Run("privacy redacts amounts but keeps returns", func(t *testing.T) {
		so, _, code := run(t, "-c", cfg, "returns", "accounts", "-p", "--method", "both")
		if code != 0 {
			t.Fatalf("exit=%d", code)
		}
		if strings.Contains(so, "1200.00") {
			t.Errorf("privacy leaked a money amount:\n%s", so)
		}
	})

	t.Run("unknown view errors", func(t *testing.T) {
		_, se, code := run(t, "-c", cfg, "returns", "nope")
		if code != 2 {
			t.Errorf("exit=%d, want 2", code)
		}
		if !strings.Contains(se, "unknown view") {
			t.Errorf("stderr missing 'unknown view': %s", se)
		}
	})

	t.Run("bad flag errors", func(t *testing.T) {
		if _, _, code := run(t, "-c", cfg, "returns", "accounts", "--method", "bogus"); code != 2 {
			t.Errorf("invalid --method exit=%d, want 2", code)
		}
	})
}

// `returns stated` sets the fixture's stated April against the engine's
// April for the account, refuses -x, and redacts its amounts under -p.
func TestReturnsStatedCLI(t *testing.T) {
	t.Parallel()
	cfg := setupReturnsGold(t)
	so, se, code := run(t, "-c", cfg, "returns", "stated", "-f", "csv", "-C", "account,period,stated_net_additions,net_flow,flow_gap,document")
	if code != 0 {
		t.Fatalf("exit=%d stderr=%s", code, se)
	}
	lines := strings.Split(strings.TrimSpace(so), "\n")
	if len(lines) != 2 || !strings.HasPrefix(lines[1], "Brokerage,2024-04,100.00,") || !strings.HasSuffix(lines[1], ",00ab00cd") {
		t.Fatalf("stated rows:\n%s", so)
	}
	if _, _, code := run(t, "-c", cfg, "returns", "stated", "-x", "CHF"); code != 2 {
		t.Errorf("-x exit = %d, want a usage error", code)
	}
	so, _, code = run(t, "-c", cfg, "returns", "stated", "-p", "-f", "csv", "-C", "stated_net_additions,document")
	if code != 0 || strings.Contains(so, "100.00") || strings.Contains(so, "00ab00cd") {
		t.Errorf("-p left an amount or the document legible:\n%s", so)
	}
}

// The returns_transfer_matching block turns the stored links on only
// where it is enabled; the ignored knobs change nothing.
func TestReturnsCfgSettingsTransferMatching(t *testing.T) {
	t.Parallel()
	days := 3
	for _, tc := range []struct {
		name  string
		block *config.ReturnsTransferMatching
		want  bool
	}{
		{"absent", nil, false},
		{"disabled", &config.ReturnsTransferMatching{}, false},
		{"disabled with a knob", &config.ReturnsTransferMatching{WindowDays: &days}, false},
		{"enabled", &config.ReturnsTransferMatching{Enabled: true}, true},
		{"enabled with a knob", &config.ReturnsTransferMatching{Enabled: true, WindowDays: &days}, true},
	} {
		cfg := &config.Config{ReturnsTransferMatching: tc.block}
		if got := returnsCfgSettings(cfg).TransferMatching; got != tc.want {
			t.Errorf("%s: TransferMatching = %v, want %v", tc.name, got, tc.want)
		}
	}
}

// A benchmark belongs to the whole grain alone: every other grain and the
// side views refuse it.
func TestCheckReturnsBenchmarkWholeOnly(t *testing.T) {
	t.Parallel()
	for _, v := range []string{"accounts", "portfolios", "sources", "stated", "bridge"} {
		if checkReturnsBenchmark(mcpOptions{}, v, "spx") == nil {
			t.Errorf("%s: a benchmark is accepted", v)
		}
	}
	if err := checkReturnsBenchmark(mcpOptions{}, "global", "spx"); err != nil {
		t.Errorf("global: %v", err)
	}
	if err := checkReturnsBenchmark(mcpOptions{}, "sources", ""); err != nil {
		t.Errorf("no benchmark: %v", err)
	}
}
