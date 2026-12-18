package main

import (
	"bytes"
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	_ "github.com/duckdb/duckdb-go/v2"
	_ "modernc.org/sqlite"
)

// silverFixture is the minimal Schwab silver schema, duplicated
// here so this end-to-end test doesn't reach across packages.
const silverFixture = `
CREATE TABLE dump_runs (
    snapshot_at           INTEGER NOT NULL PRIMARY KEY,
    silver_schema_version INTEGER NOT NULL,
    run_dir               TEXT    NOT NULL
);
CREATE TABLE accounts (
    snapshot_at         INTEGER NOT NULL,
    account_external_id TEXT    NOT NULL,
    payload             TEXT    NOT NULL,
    PRIMARY KEY (snapshot_at, account_external_id)
);
CREATE TABLE account_balances (
    snapshot_at         INTEGER NOT NULL,
    account_external_id TEXT    NOT NULL,
    balance_kind        TEXT    NOT NULL,
    payload             TEXT    NOT NULL,
    PRIMARY KEY (snapshot_at, account_external_id, balance_kind)
);
CREATE TABLE positions (
    snapshot_at         INTEGER NOT NULL,
    account_external_id TEXT    NOT NULL,
    instrument_key      TEXT    NOT NULL,
    payload             TEXT    NOT NULL,
    PRIMARY KEY (snapshot_at, account_external_id, instrument_key)
);
CREATE TABLE transactions (
    activity_id         TEXT    NOT NULL PRIMARY KEY,
    timestamp           INTEGER NOT NULL,
    account_external_id TEXT    NOT NULL,
    kind                TEXT    NOT NULL,
    payload             TEXT    NOT NULL
);
INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES (1000, 1, '/x/1');
INSERT INTO accounts(snapshot_at, account_external_id, payload) VALUES (1000, 'ACC1', '{}');
INSERT INTO positions(snapshot_at, account_external_id, instrument_key, payload) VALUES
    (1000, 'ACC1', '037833100',
     '{"longQuantity":10,"shortQuantity":0,"marketValue":1500.00,
       "instrument":{"assetType":"EQUITY","cusip":"037833100","symbol":"AAPL","description":"Apple Inc"}}');
`

// setupCLITest writes a wealthdb.cfg + a Schwab silver fixture
// under a tmpdir and returns the config path. Used by every
// end-to-end CLI test below.
func setupCLITest(t *testing.T) (configPath string) {
	t.Helper()
	dir := t.TempDir()
	silverPath := filepath.Join(dir, "schwab.db")

	sdb, err := sql.Open("sqlite", "file:"+silverPath)
	if err != nil {
		t.Fatalf("open silver: %v", err)
	}
	defer sdb.Close()
	if _, err := sdb.Exec(silverFixture); err != nil {
		t.Fatalf("apply silver fixture: %v", err)
	}

	cfgPath := filepath.Join(dir, "wealthdb.cfg")
	body := fmt.Sprintf(`{
        "gold_db": %q,
        "default_currency": "USD",
        "silver_sources": [{"id":"schwab-test","kind":"schwab","path":%q}]
    }`, filepath.Join(dir, "wealthdb.db"), silverPath)
	if err := os.WriteFile(cfgPath, []byte(body), 0o644); err != nil {
		t.Fatalf("write cfg: %v", err)
	}
	return cfgPath
}

// writeCLIConfig rewrites the config setupCLITest wrote, with blocks, a
// JSON fragment that opens with a comma, added after its sources.
func writeCLIConfig(t *testing.T, cfgPath, blocks string) {
	t.Helper()
	body := fmt.Sprintf(`{"gold_db": %q, "default_currency": "USD",
        "silver_sources": [{"id":"schwab-test","kind":"schwab","path":%q}]%s}`,
		goldPathFromCfg(cfgPath), filepath.Join(filepath.Dir(cfgPath), "schwab.db"), blocks)
	if err := os.WriteFile(cfgPath, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

// goldPathFromCfg is the gold_db path setupCLITest and writeGoldCfg
// write: wealthdb.db beside the config.
func goldPathFromCfg(cfgPath string) string {
	return filepath.Join(filepath.Dir(cfgPath), "wealthdb.db")
}

// copyFixture copies the directory of the fixture config cfg into a new
// t.TempDir and returns the copy's config, which names the copied files.
// DuckDB refuses a second open of one file under another configuration
// in the same process, and the CLI and the MCP server open it
// differently, so parallel subtests that run both read their own copy.
func copyFixture(t *testing.T, cfg string) string {
	t.Helper()
	src, dst := filepath.Dir(cfg), t.TempDir()
	if err := os.CopyFS(dst, os.DirFS(src)); err != nil {
		t.Fatalf("copy fixture: %v", err)
	}
	body, err := os.ReadFile(cfg)
	if err != nil {
		t.Fatal(err)
	}
	out := filepath.Join(dst, filepath.Base(cfg))
	if err := os.WriteFile(out, bytes.ReplaceAll(body, []byte(src), []byte(dst)), 0o644); err != nil {
		t.Fatal(err)
	}
	return out
}

// writeGoldCfg writes the minimal config for the gold file at goldPath,
// with no silver sources, beside it as wealthdb.cfg, and returns the
// config's path.
func writeGoldCfg(t *testing.T, goldPath string) string {
	t.Helper()
	cfg := filepath.Join(filepath.Dir(goldPath), "wealthdb.cfg")
	body := fmt.Sprintf(`{"gold_db": %q, "default_currency": "USD", "silver_sources": []}`, goldPath)
	if err := os.WriteFile(cfg, []byte(body), 0o644); err != nil {
		t.Fatalf("write cfg: %v", err)
	}
	return cfg
}

// execGold runs q on the gold file at goldPath, opened read-write, and
// fails the test on an error.
func execGold(t *testing.T, goldPath, q string, args ...any) {
	t.Helper()
	db, err := sql.Open("duckdb", goldPath)
	if err != nil {
		t.Fatalf("open gold: %v", err)
	}
	defer db.Close()
	if _, err := db.Exec(q, args...); err != nil {
		t.Fatalf("%s: %v", q, err)
	}
}

// countGold is the one integer q reads from the gold file at goldPath,
// opened read-only.
func countGold(t *testing.T, goldPath, q string, args ...any) int {
	t.Helper()
	db, err := sql.Open("duckdb", goldPath+"?access_mode=read_only")
	if err != nil {
		t.Fatalf("open gold read-only: %v", err)
	}
	defer db.Close()
	var n int
	if err := db.QueryRow(q, args...).Scan(&n); err != nil {
		t.Fatalf("%s: %v", q, err)
	}
	return n
}

// run invokes Run() with stdio captured into buffers and returns
// stdout, stderr and the exit code.
func run(t *testing.T, args ...string) (stdout, stderr string, exit int) {
	t.Helper()
	var so, se bytes.Buffer
	exit = Run(args, nil, &so, &se)
	return so.String(), se.String(), exit
}

// fixtureToday is a day soon after the fixtures' last snapshot
// (2026-06-30). A test whose report reads today's holdings runs on it:
// a holding carries a year past its last observation, so on the wall
// clock such a test would find nothing held once that year is out.
var fixtureToday = time.Date(2026, time.July, 15, 12, 0, 0, 0, time.UTC)

// runToday is run with the reports reading today as fixtureToday.
func runToday(t *testing.T, args ...string) (stdout, stderr string, exit int) {
	t.Helper()
	var so, se bytes.Buffer
	exit = runAt(func() time.Time { return fixtureToday }, args, nil, &so, &se)
	return so.String(), se.String(), exit
}

// mustRun is runToday for a command that must succeed: its stdout.
func mustRun(t *testing.T, args ...string) string {
	t.Helper()
	out, se, code := runToday(t, args...)
	if code != 0 {
		t.Fatalf("%v: exit %d: %s", args, code, se)
	}
	return out
}

// onFixtureToday pins an MCP server's today to fixtureToday.
func onFixtureToday(s *mcpServer) *mcpServer {
	s.now = func() time.Time { return fixtureToday }
	return s
}

func TestUnknownSubcommand(t *testing.T) {
	t.Parallel()
	_, se, code := run(t, "nope")
	if code != 2 {
		t.Errorf("exit = %d, want 2", code)
	}
	if !strings.Contains(se, "unknown subcommand") {
		t.Errorf("stderr missing 'unknown subcommand': %s", se)
	}
}

func TestNoArgsShowsUsage(t *testing.T) {
	t.Parallel()
	_, se, code := run(t)
	if code != 2 {
		t.Errorf("exit = %d, want 2", code)
	}
	if !strings.Contains(se, "wealthdb — a household's complete financial picture") {
		t.Errorf("stderr missing usage banner: %s", se)
	}
}

func TestInitLoadPositionsEndToEnd(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)

	// init
	so, se, code := run(t, "-c", cfg, "init")
	if code != 0 {
		t.Fatalf("init exit=%d stderr=%s", code, se)
	}
	if !strings.Contains(so, "created the database at") {
		t.Errorf("init stdout missing creation message: %s", so)
	}

	// load
	so, se, code = run(t, "-c", cfg, "load", "schwab-test")
	if code != 0 {
		t.Fatalf("load exit=%d stderr=%s", code, se)
	}
	if !strings.Contains(so, "schwab-test") {
		t.Errorf("load stdout missing source id: %s", so)
	}

	// positions
	so, se, code = run(t, "-c", cfg, "holdings", "positions")
	if code != 0 {
		t.Fatalf("positions exit=%d stderr=%s", code, se)
	}
	// Expect a table with the Apple position visible.
	if !strings.Contains(so, "037833100") {
		t.Errorf("positions stdout missing instrument key: %s", so)
	}
	if !strings.Contains(so, "equity") {
		t.Errorf("positions stdout missing asset class: %s", so)
	}
	if !strings.Contains(so, "(1 row)") {
		t.Errorf("positions stdout missing single-row footer: %s", so)
	}
}

func TestInitTwice(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	so, se, code := run(t, "-c", cfg, "init")
	if code != 0 || !strings.Contains(so, "created the database at") {
		t.Fatalf("first init: code=%d stdout=%s stderr=%s", code, so, se)
	}
	// The silver of the one source is there: the next step is the load.
	// It names the config the run read, as every pointer does.
	load := "wealthdb -c " + cfg + " load -a"
	if !strings.HasSuffix(so, "\nNext: "+load+"\n") {
		t.Errorf("first init names no next step: %s", so)
	}
	so, se, code = run(t, "-c", cfg, "init")
	if code != 0 {
		t.Errorf("second init exit = %d, want 0; stderr %s", code, se)
	}
	if !strings.Contains(so, "the database exists already at") || !strings.HasSuffix(so, "\nNext: "+load+"\n") {
		t.Errorf("second init: %s", so)
	}
}

func TestPositionsFailsBeforeInit(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	_, se, code := run(t, "-c", cfg, "holdings", "positions")
	if code != 3 {
		t.Errorf("positions before init exit = %d, want 3 (ExitMissingDB)", code)
	}
	if !strings.Contains(se, "does not exist") {
		t.Errorf("stderr missing 'does not exist': %s", se)
	}
	// The init it names reads the same config.
	if want := "Run 'wealthdb -c " + cfg + " init' first"; !strings.Contains(se, want) {
		t.Errorf("stderr lacks %q: %s", want, se)
	}
	for _, args := range [][]string{{"load", "-a"}, {"resolutions"}, {"categorizations"}} {
		if _, se, code := run(t, append([]string{"-c", cfg}, args...)...); code != 3 || !strings.Contains(se, "Run 'wealthdb -c "+cfg+" init' first") {
			t.Errorf("%v before init: exit %d, stderr %s", args, code, se)
		}
	}
}

// TestInitWithNoSource: a database for a config that names no source is
// followed by the setup command of that config.
func TestInitWithNoSource(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	cfg := filepath.Join(dir, "wealthdb.cfg")
	body := fmt.Sprintf(`{"gold_db": %q, "default_currency": "USD"}`, filepath.Join(dir, "wealthdb.db"))
	if err := os.WriteFile(cfg, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	so, se, code := run(t, "-c", cfg, "init")
	if code != 0 {
		t.Fatalf("init: exit %d, %s", code, se)
	}
	if want := "\nNext: wealthdb -c " + cfg + " config\n"; !strings.HasSuffix(so, want) {
		t.Errorf("init with no source lacks %q:\n%s", want, so)
	}
}

// TestInitWithASourceToCollect: a database for a config whose source has
// no data yet is followed by the refresh that collects it.
func TestInitWithASourceToCollect(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	cfg := filepath.Join(dir, "wealthdb.cfg")
	body := fmt.Sprintf(`{"gold_db": %q, "default_currency": "USD", "silver_sources": [
  {"id": "viac", "kind": "viac", "path": %q}]}`, filepath.Join(dir, "wealthdb.db"), filepath.Join(dir, "viac", "viac.db"))
	if err := os.WriteFile(cfg, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	so, se, code := run(t, "-c", cfg, "init")
	if want := "\nNext: wealthdb -c " + cfg + " refresh\n"; code != 0 || !strings.HasSuffix(so, want) {
		t.Errorf("init: exit %d, want %q last:\n%s%s", code, want, so, se)
	}
}

func TestLoadAllNoSources(t *testing.T) {
	t.Parallel()
	// Config with empty silver_sources array
	dir := t.TempDir()
	cfg := filepath.Join(dir, "wealthdb.cfg")
	body := fmt.Sprintf(`{
        "gold_db": %q, "default_currency": "USD", "silver_sources": []
    }`, filepath.Join(dir, "wealthdb.db"))
	os.WriteFile(cfg, []byte(body), 0o644)

	freshGoldFor(t, cfg)
	_, se, code := run(t, "-c", cfg, "load", "-a")
	if code == 0 {
		t.Errorf("load -a with empty sources should fail; stderr=%s", se)
	}
}

func TestPositionsColumnsFlag(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}

	// Default columns include "symbol".
	so, _, code := run(t, "-c", cfg, "holdings", "positions")
	if code != 0 {
		t.Fatal("positions default failed")
	}
	if !strings.Contains(so, "symbol") || !strings.Contains(so, "market_value") {
		t.Errorf("default columns missing 'symbol' or 'market_value':\n%s", so)
	}

	// Explicit narrow list.
	so, _, code = run(t, "-c", cfg, "holdings", "positions", "--columns", "silver_source,symbol,market_value")
	if code != 0 {
		t.Fatal("positions narrow failed")
	}
	// Header should contain only the chosen three; quantity/asset_class absent.
	header := strings.SplitN(so, "\n", 2)[0]
	if !strings.Contains(header, "silver_source") || !strings.Contains(header, "symbol") || !strings.Contains(header, "market_value") {
		t.Errorf("narrow header missing chosen columns: %q", header)
	}
	if strings.Contains(header, "quantity") || strings.Contains(header, "asset_class") {
		t.Errorf("narrow header has unwanted columns: %q", header)
	}

	// `all` preset.
	so, _, code = run(t, "-c", cfg, "holdings", "positions", "--columns", "all")
	if code != 0 {
		t.Fatal("positions all failed")
	}
	for _, name := range []string{"account_id", "name", "relationship_id"} {
		if !strings.Contains(strings.SplitN(so, "\n", 2)[0], name) {
			t.Errorf("'all' missing column %q", name)
		}
	}

	// Unknown column → exit 2 with helpful message listing all.
	_, se, code := run(t, "-c", cfg, "holdings", "positions", "--columns", "silver_source,bogus")
	if code != 2 {
		t.Errorf("unknown column exit = %d, want 2", code)
	}
	if !strings.Contains(se, "unknown column") || !strings.Contains(se, "available") {
		t.Errorf("unknown-column stderr lacks guidance: %s", se)
	}
}

func TestPositionsCurrencyConversion(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}

	// Default output currency from config is USD; the Schwab
	// fixture is USD-only, so the value column should equal
	// market_value (rate is 1.0 when from == to).
	so, _, code := run(t, "-c", cfg, "holdings", "positions", "--columns", "currency,market_value,value")
	if code != 0 {
		t.Fatalf("positions default-ccy failed; stderr=...")
	}
	if !strings.Contains(so, "value_USD") {
		t.Errorf("default ccy header should show value_USD: %s", so)
	}
	if !strings.Contains(so, "1500.00") {
		// Schwab fixture position has market_value 1500.00
		t.Errorf("expected 1500.00 in output: %s", so)
	}

	// -x CHF with no USD↔CHF rate in this fixture: the SQL FX layer
	// leaves the value cell empty (NULL) rather than erroring. The
	// command still succeeds and the natural-currency market_value is
	// untouched.
	so, se, code := run(t, "-c", cfg, "holdings", "positions", "-x", "CHF", "-f", "csv",
		"--columns", "currency,market_value,value")
	if code != 0 {
		t.Fatalf("positions -x CHF should succeed with empty values; exit=%d stderr=%s", code, se)
	}
	if !strings.Contains(so, "value_CHF") {
		t.Errorf("CHF header should show value_CHF: %s", so)
	}
	var emptyCHF bool
	for _, ln := range strings.Split(so, "\n") {
		// Data rows start with the currency; value_CHF is the last,
		// empty field, so the row ends with a trailing comma.
		if strings.HasPrefix(ln, "USD,") && strings.HasSuffix(ln, ",") {
			emptyCHF = true
		}
	}
	if !emptyCHF {
		t.Errorf("expected a USD row with an empty value_CHF cell: %s", so)
	}

	// Bad currency → exit 2.
	_, _, code = run(t, "-c", cfg, "holdings", "positions", "-x", "DOLLAR")
	if code != 2 {
		t.Errorf("bad currency exit = %d, want 2", code)
	}
}

// TestAccountsBasicRollup checks the happy path of `wealthdb
// accounts`: one row per account, the derived total_value cell
// reflects the sum of positions + cash (and equals
// total_value_<CCY> when output and base match), and the default
// column set includes all the right names.
func TestAccountsBasicRollup(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}

	so, _, code := run(t, "-c", cfg, "holdings", "accounts")
	if code != 0 {
		t.Fatalf("accounts failed; code=%d so=%q", code, so)
	}
	// One row + header + "(1 row)" footer.
	if !strings.Contains(so, "(1 row)") {
		t.Errorf("missing (1 row) footer: %s", so)
	}
	for _, col := range []string{"silver_source", "account", "base_currency",
		"positions_value", "cash_balance", "total_value", "total_value_USD"} {
		if !strings.Contains(so, col) {
			t.Errorf("default columns missing %q:\n%s", col, so)
		}
	}
	// Single position is 1500 USD. Base currency is USD so
	// total_value == total_value_USD == "1500.00".
	if !strings.Contains(so, "1500.00") {
		t.Errorf("expected 1500.00 total in output:\n%s", so)
	}
}

// TestPortfoliosBasic checks the happy path of `wealthdb
// portfolios`. The fixture has one Schwab account (no portfolio)
// so the sentinel row carries its value; non-zero output proves
// the orphan-aggregation path works.
func TestPortfoliosBasic(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}

	so, _, code := run(t, "-c", cfg, "holdings", "portfolios")
	if code != 0 {
		t.Fatalf("portfolios failed; code=%d so=%q", code, so)
	}
	// Schwab fixture has no real portfolios → one sentinel row only.
	if !strings.Contains(so, "(no portfolio)") {
		t.Errorf("expected sentinel '(no portfolio)' row: %s", so)
	}
	// Value of the single Schwab position (1500 USD) is the
	// sentinel's total.
	if !strings.Contains(so, "1500.00") {
		t.Errorf("expected 1500.00 sentinel total: %s", so)
	}
}

// TestAccountsAllColumnsAndBadColumn exercises the `all` preset
// and the unknown-column error path.
func TestAccountsAllColumnsAndBadColumn(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}

	so, _, code := run(t, "-c", cfg, "holdings", "accounts", "--columns", "all")
	if code != 0 {
		t.Fatalf("accounts --columns all failed: %d", code)
	}
	header := strings.SplitN(so, "\n", 2)[0]
	for _, name := range []string{"account_kind", "relationship_id", "account_nickname",
		"account_category", "positions_value_USD", "cash_balance_USD"} {
		if !strings.Contains(header, name) {
			t.Errorf("'all' header missing %q: %s", name, header)
		}
	}

	_, se, code := run(t, "-c", cfg, "holdings", "accounts", "--columns", "bogus")
	if code != 2 {
		t.Errorf("unknown column exit = %d, want 2", code)
	}
	if !strings.Contains(se, "unknown column") {
		t.Errorf("missing guidance: %s", se)
	}
}

func TestResetClearsSource(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}

	// positions should have rows before reset.
	so, _, code := run(t, "-c", cfg, "holdings", "positions")
	if code != 0 || !strings.Contains(so, "(1 row)") {
		t.Fatalf("expected one position before reset; got code=%d so=%q", code, so)
	}

	so, _, code = run(t, "-c", cfg, "reset", "schwab-test")
	if code != 0 {
		t.Fatalf("reset failed; code=%d", code)
	}
	if !strings.Contains(so, "cleared") {
		t.Errorf("reset stdout: %q", so)
	}
	// The load it names reads the config the reset read.
	if want := "are now stale — run 'wealthdb -c " + cfg + " load -a' to re-assert them\n"; !strings.Contains(so, want) {
		t.Errorf("reset stdout lacks %q: %q", want, so)
	}

	// After reset, positions should produce zero rows.
	so, _, code = run(t, "-c", cfg, "holdings", "positions")
	if code != 0 {
		t.Fatalf("positions post-reset failed; code=%d", code)
	}
	if !strings.Contains(so, "(0 rows)") {
		t.Errorf("expected (0 rows) after reset; got %q", so)
	}

	// Re-load should re-register and re-populate.
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("re-load failed")
	}
	so, _, code = run(t, "-c", cfg, "holdings", "positions")
	if code != 0 || !strings.Contains(so, "(1 row)") {
		t.Fatalf("expected one position after re-load; got code=%d", code)
	}
}

// TestReloadIsResetThenLoad confirms 'wealthdb reload <id>' clears
// gold and reloads in one step. The output line mentions both
// halves; positions are present after, just as if reset+load were
// invoked separately.
func TestReloadIsResetThenLoad(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}

	so, _, code := run(t, "-c", cfg, "reload", "schwab-test")
	if code != 0 {
		t.Fatalf("reload failed; code=%d so=%q", code, so)
	}
	if !strings.Contains(so, "reset +") {
		t.Errorf("reload stdout missing 'reset +' marker: %q", so)
	}

	// Positions are present after the reload.
	so, _, code = run(t, "-c", cfg, "holdings", "positions")
	if code != 0 || !strings.Contains(so, "(1 row)") {
		t.Fatalf("expected (1 row) after reload; got code=%d so=%q", code, so)
	}
}

// TestAReloadThatFailsLeavesTheSource: the reset of a reload is its
// load's own, so a silver that does not read leaves the source's rows
// in gold as they were.
func TestAReloadThatFailsLeavesTheSource(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}
	if err := os.WriteFile(filepath.Join(filepath.Dir(cfg), "schwab.db"), []byte("not a database"), 0o600); err != nil {
		t.Fatal(err)
	}
	if so, se, code := run(t, "-c", cfg, "reload", "schwab-test"); code == 0 || strings.Contains(so, "reset") {
		t.Fatalf("a reload of a silver that does not read: code=%d so=%q se=%q", code, so, se)
	}
	so, _, code := run(t, "-c", cfg, "holdings", "positions")
	if code != 0 || !strings.Contains(so, "(1 row)") {
		t.Fatalf("after the failed reload: code=%d so=%q, want the position kept", code, so)
	}
}

// TestReloadSeveralSourcesRunsThePassesOnce reloads two sources in one
// command. Each is reset and loaded, and each gold pass runs once.
func TestReloadSeveralSourcesRunsThePassesOnce(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	dir := filepath.Dir(cfg)
	second := filepath.Join(dir, "schwab2.db")
	src, err := os.ReadFile(filepath.Join(dir, "schwab.db"))
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(second, src, 0o600); err != nil {
		t.Fatal(err)
	}
	body := fmt.Sprintf(`{"gold_db": %q, "default_currency": "USD", "silver_sources": [
        {"id":"schwab-test","kind":"schwab","path":%q},
        {"id":"schwab-other","kind":"schwab","path":%q}
    ]}`, filepath.Join(dir, "wealthdb.db"), filepath.Join(dir, "schwab.db"), second)
	if err := os.WriteFile(cfg, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	freshGoldFor(t, cfg)
	so, se, code := run(t, "-c", cfg, "reload", "schwab-test", "schwab-other")
	if code != 0 {
		t.Fatalf("reload failed; code=%d so=%q se=%q", code, so, se)
	}
	for _, id := range []string{"schwab-test", "schwab-other"} {
		if !strings.Contains(so, "reload: "+id+": reset +") {
			t.Errorf("reload stdout missing %s: %q", id, so)
		}
	}
	for _, pass := range []string{"class", "enrichment", "lots", "exposure", "yield"} {
		if n := strings.Count(so, "timing: "+pass+" "); n != 1 {
			t.Errorf("%s timings = %d, want 1\n%s", pass, n, so)
		}
	}

	so, se, code = run(t, "-c", cfg, "reload", "schwab-test", "no-such")
	if code == 0 || !strings.Contains(se, "not found") || strings.Contains(so, "reset") {
		t.Fatalf("unknown source: code=%d so=%q se=%q", code, so, se)
	}
	_, se, code = run(t, "-c", cfg, "reload", "-a", "schwab-test")
	if code != 2 || !strings.Contains(se, "mutually exclusive") {
		t.Fatalf("-a with a source: code=%d se=%q", code, se)
	}
	_, se, code = run(t, "-c", cfg, "reload")
	if code != 2 || !strings.Contains(se, "expected one or more") {
		t.Fatalf("no source: code=%d se=%q", code, se)
	}
	_, se, code = run(t, "-c", cfg, "reload", "schwab-test", "schwab-test")
	if code != 2 || !strings.Contains(se, "named more than once") {
		t.Fatalf("duplicate source: code=%d se=%q", code, se)
	}
	_, se, code = run(t, "-c", cfg, "reload", "schwab-test", "schwab-other", "--in-place")
	if code != 2 || !strings.Contains(se, "--in-place only applies") {
		t.Fatalf("in-place on named sources: code=%d se=%q", code, se)
	}
}

// TestReloadAllNoSources covers the -a path. Empty config + -a should error
// (mirrors load -a) rather than silently succeed.
func TestReloadAllNoSources(t *testing.T) {
	t.Parallel()
	tmp := t.TempDir()
	cfg := tmp + "/wealthdb.cfg"
	body := `{"gold_db":"` + tmp + `/g.db","default_currency":"USD","silver_sources":[]}`
	if err := os.WriteFile(cfg, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
	freshGoldFor(t, cfg)
	_, se, code := run(t, "-c", cfg, "reload", "-a")
	if code != 1 {
		t.Errorf("reload -a on empty config exit = %d, want 1", code)
	}
	if !strings.Contains(se, "no silver sources are configured") {
		t.Errorf("guidance missing: %s", se)
	}
}

func TestResetMissingDB(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	_, se, code := run(t, "-c", cfg, "reset", "schwab-test")
	if code != 3 {
		t.Errorf("reset on missing DB exit = %d, want 3 (ExitMissingDB)", code)
	}
	if !strings.Contains(se, "does not exist") {
		t.Errorf("missing-DB guidance absent: %s", se)
	}
}

func TestSnapshotsListsLoadedTimes(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}

	so, _, code := run(t, "-c", cfg, "snapshots", "schwab-test")
	if code != 0 {
		t.Fatalf("snapshots failed; code=%d so=%q", code, so)
	}
	// Each row is "<source>  <YYYY-MM-DD>"; fixture has one
	// snapshot at epoch 1000 → 1970-01-01.
	if !strings.Contains(so, "schwab-test") {
		t.Errorf("missing source prefix: %s", so)
	}
	if !strings.Contains(so, "1970-01-01") {
		t.Errorf("expected 1970-01-01 in output: %s", so)
	}
}

func TestSnapshotsAll(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}
	so, _, code := run(t, "-c", cfg, "snapshots", "-a")
	if code != 0 {
		t.Fatalf("snapshots -a failed; code=%d", code)
	}
	if !strings.Contains(so, "schwab-test") {
		t.Errorf("missing source prefix in -a output: %s", so)
	}
}

func TestStatusOverviewAndDetailed(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)

	// Status with no load yet — overview should still work.
	so, _, code := run(t, "-c", cfg, "status")
	if code != 0 {
		t.Fatalf("status (no load) failed; code=%d", code)
	}
	if !strings.Contains(so, "schwab-test") {
		t.Errorf("overview missing source: %s", so)
	}
	if !strings.Contains(so, "not loaded yet") {
		t.Errorf("expected 'not loaded yet' for fresh source: %s", so)
	}
	// The detailed view names the load, for the config the status read.
	so, _, code = run(t, "-c", cfg, "status", "schwab-test")
	if want := "not registered in gold; run `wealthdb -c " + cfg + " load schwab-test` first\n"; code != 0 || !strings.Contains(so, want) {
		t.Errorf("status of a source not loaded: exit %d, want %q: %s", code, want, so)
	}

	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}

	// Status overview after load — fixture seeds 1 position and
	// 0 transactions.
	so, _, code = run(t, "-c", cfg, "status")
	if code != 0 {
		t.Fatalf("status (post-load) failed; code=%d", code)
	}
	if !strings.Contains(so, "1 pos") || !strings.Contains(so, "0 tx") {
		t.Errorf("expected '1 pos, 0 tx' in overview: %s", so)
	}

	// Status detailed.
	so, _, code = run(t, "-c", cfg, "status", "schwab-test")
	if code != 0 {
		t.Fatalf("status detailed failed; code=%d", code)
	}
	for _, want := range []string{"high_watermark:", "gold-side counts:", "positions:", "transactions:", "silver-side:"} {
		if !strings.Contains(so, want) {
			t.Errorf("detailed status missing %q: %s", want, so)
		}
	}

	// Status -v adds drift counts. Note: Go's stdlib flag parser
	// stops at the first positional, so flags must come before the
	// silver_source_id.
	so, _, code = run(t, "-c", cfg, "status", "-v", "schwab-test")
	if code != 0 {
		t.Fatalf("status -v failed; code=%d, stderr-via-stdout=%s", code, so)
	}
	if !strings.Contains(so, "taxonomy drift") {
		t.Errorf("status -v missing taxonomy drift section: %s", so)
	}
}

func TestPositionsCSVAndJSON(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}

	// CSV with header
	so, _, code := run(t, "-c", cfg, "holdings", "positions", "-f", "csv", "--columns", "silver_source,symbol,market_value")
	if code != 0 {
		t.Fatalf("csv failed; code=%d", code)
	}
	lines := strings.Split(strings.TrimRight(so, "\n"), "\n")
	if lines[0] != "silver_source,symbol,market_value" {
		t.Errorf("csv header = %q", lines[0])
	}
	if !strings.Contains(lines[1], "schwab-test") {
		t.Errorf("csv first data row missing source: %q", lines[1])
	}

	// CSV plain — no header
	so, _, code = run(t, "-c", cfg, "holdings", "positions", "-f", "csv_plain", "--columns", "silver_source,symbol")
	if code != 0 {
		t.Fatalf("csv_plain failed; code=%d", code)
	}
	if strings.HasPrefix(so, "silver_source") {
		t.Errorf("csv_plain should not have header: %q", so)
	}

	// JSON
	so, _, code = run(t, "-c", cfg, "holdings", "positions", "-f", "json", "--columns", "silver_source,symbol,market_value")
	if code != 0 {
		t.Fatalf("json failed; code=%d", code)
	}
	if !strings.Contains(so, `"silver_source": "schwab-test"`) {
		t.Errorf("json missing expected key/value: %s", so)
	}
	if !strings.HasPrefix(strings.TrimSpace(so), "[") {
		t.Errorf("json should be a top-level array: %s", so)
	}
}

func TestHelp(t *testing.T) {
	t.Parallel()
	_, se, code := run(t, "help")
	if code != 0 {
		t.Errorf("help exit = %d, want 0", code)
	}
	for _, want := range []string{"init", "load", "holdings"} {
		if !strings.Contains(se, want) {
			t.Errorf("help missing %q: %s", want, se)
		}
	}
}

// TestHoldingsDispatch covers the `holdings` parent command: routing
// to a view, the no-view and unknown-view error paths, and `-h`.
func TestHoldingsDispatch(t *testing.T) {
	t.Parallel()
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	if _, _, code := run(t, "-c", cfg, "load", "schwab-test"); code != 0 {
		t.Fatal("load failed")
	}

	// A view routed through holdings produces that view's output.
	so, _, code := run(t, "-c", cfg, "holdings", "global")
	if code != 0 {
		t.Fatalf("holdings global exit=%d", code)
	}
	if !strings.Contains(so, "total_value_USD") {
		t.Errorf("holdings global missing total column: %s", so)
	}
	so, _, code = run(t, "-c", cfg, "holdings", "sources")
	if code != 0 || !strings.Contains(so, "schwab-test") {
		t.Errorf("holdings sources failed: code=%d so=%q", code, so)
	}

	// No view → exit 2 with the holdings usage.
	_, se, code := run(t, "-c", cfg, "holdings")
	if code != 2 {
		t.Errorf("bare holdings exit = %d, want 2", code)
	}
	if !strings.Contains(se, "what is held, where, and what it is worth") {
		t.Errorf("bare holdings missing usage: %s", se)
	}

	// Unknown view → exit 2.
	_, se, code = run(t, "-c", cfg, "holdings", "bogus")
	if code != 2 {
		t.Errorf("unknown view exit = %d, want 2", code)
	}
	if !strings.Contains(se, "unknown view") {
		t.Errorf("unknown view missing guidance: %s", se)
	}

	// `holdings -h` prints the group usage and exits 0.
	_, se, code = run(t, "-c", cfg, "holdings", "-h")
	if code != 0 {
		t.Errorf("holdings -h exit = %d, want 0", code)
	}
	if !strings.Contains(se, "wealthdb holdings <view>") {
		t.Errorf("holdings -h missing usage: %s", se)
	}
}
