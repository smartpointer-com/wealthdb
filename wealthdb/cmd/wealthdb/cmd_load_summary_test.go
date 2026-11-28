package main

import (
	"database/sql"
	"fmt"
	"path/filepath"
	"strings"
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/spending"
)

// TestTimedPassPrintsDuration pins the timing line a load and a reload
// print for each gold pass, including a pass that fails.
func TestTimedPassPrintsDuration(t *testing.T) {
	t.Parallel()
	var out strings.Builder
	if err := timedPass(&out, "enrichment", func() error { return nil }); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "timing: enrichment ") {
		t.Errorf("pass duration missing: %q", out.String())
	}
	out.Reset()
	err := timedPass(&out, "lots", func() error { return fmt.Errorf("boom") })
	if err == nil || !strings.Contains(out.String(), "timing: lots ") {
		t.Errorf("a failed pass should still report its duration: err=%v out=%q", err, out.String())
	}
}

// TestLoadPrintsBothFamilyBlocks pins what `load` says about the pass.
//
// The pass writes two overlays in one transaction and the summary is
// how a reader learns either happened, but the income block was
// unpinned: delete the second printFamilySummary call and every other
// test in the suite stays green. So does moving the transfer-override
// line, which belongs under spending because there is ONE matcher and
// one override ledger, and read under income's block it is a remark
// about the family it is not about.
func TestLoadPrintsBothFamilyBlocks(t *testing.T) {
	t.Parallel()
	var out strings.Builder
	spend := spending.FamilyResult{
		Enriched: 10, MatcherRows: 1, RuleRows: 2, ProviderRows: 3,
		PinRows: 1, SignatureOnlyRows: 3,
		UnmatchedPins: 1, UnresolvedScopeAccounts: 1,
		UnmappedProviderCategories: 1, RekeyedVerdicts: 2, SplitVerdicts: 1,
		StatedExposures: 3, UnstatedInvesting: 7,
	}
	income := spending.FamilyResult{
		Enriched: 4, MatcherRows: 1, RuleRows: 1, ProviderRows: 0,
		PinRows: 0, SignatureOnlyRows: 2,
		UnmatchedPins: 2, UnresolvedScopeAccounts: 3,
		UnmappedProviderCategories: 4, RekeyedVerdicts: 5, SplitVerdicts: 6,
	}
	// Driven through printPassSummary rather than through two direct
	// calls: the defect this pins is a missing CALL, not a broken
	// printer, so the test has to reach the place the calls are made.
	printPassSummary(&out, &spending.Result{
		FamilyResult:               spend,
		Income:                     income,
		UnmatchedTransferOverrides: 2,
		IdleTransferMatches:        5,
		ReimbursementPairs:         3,
		UnmatchedReimbursements:    1,
		UnlinkedReimbursements:     4,
	})
	got := out.String()

	// Each family's own numbers, under its own name, in its own nouns.
	for _, want := range []string{
		"spending: 10 row(s) enriched — 1 matcher, 2 rule, 3 provider, 1 pinned, 3 unplaced",
		"spending: 3 investing row(s) say what the capital went into, 7 still do not",
		"income: 4 row(s) enriched — 1 matcher, 1 rule, 0 provider, 0 pinned, 2 unplaced",
		"income: 2 pin(s) matched no transaction",
		"`income.accounts` keys on the account id",
		"income: 5 payer verdict(s) carried forward",
		"income: 6 payer verdict(s) left behind",
		"spending: 2 merchant verdict(s) carried forward",
		"spending: 5 transfer override `match` line(s) named both legs but paired none",
		"spending: 3 reimbursement pair(s) from the ledger, 1 ledger line(s) naming none; " +
			"4 repayment(s) no road links (a `reimburse` line links one)",
	} {
		if !strings.Contains(got, want) {
			t.Errorf("the load summary is missing %q:\n%s", want, got)
		}
	}
	// The income block never says "merchant", and vice versa.
	incomeBlock := got[strings.Index(got, "income: 4 row(s)"):]
	if strings.Contains(incomeBlock, "merchant") {
		t.Errorf("the income block says \"merchant\":\n%s", incomeBlock)
	}
	if strings.Contains(got[:strings.Index(got, "income: 4 row(s)")], "payer") {
		t.Errorf("the spending block says \"payer\":\n%s", got)
	}
	// Spending first, then income — the order the pass runs them in and
	// the order every other surface names them in.
	if strings.Index(got, "spending:") > strings.Index(got, "income:") {
		t.Errorf("income is reported before spending:\n%s", got)
	}
	// The override ledger is spending's: one matcher, one ledger, both
	// families reading its verdicts. Its line belongs under spending's
	// block, not after income's, where it reads as a remark about the
	// family it is not about.
	override := strings.Index(got, "transfer override(s) matched no leg")
	if override < 0 {
		t.Fatalf("the override line is missing:\n%s", got)
	}
	if override > strings.Index(got, "income: 4 row(s)") {
		t.Errorf("the transfer-override line prints after the income block:\n%s", got)
	}
	if strings.Index(got, "paired none") > strings.Index(got, "income: 4 row(s)") {
		t.Errorf("the idle match line prints after the income block:\n%s", got)
	}
	// The reimbursement line is spending's too: the repayments net in
	// spending, and the ledger that links them is the override ledger.
	if strings.Index(got, "reimbursement pair(s)") > strings.Index(got, "income: 4 row(s)") {
		t.Errorf("the reimbursement line prints after the income block:\n%s", got)
	}

	// A quiet run says one line per family and nothing else: the
	// counters that are zero stay silent, which is what makes a
	// non-zero one worth reading.
	var quiet strings.Builder
	printFamilySummary(&quiet, "income", "payer", spending.FamilyResult{Enriched: 2})
	if n := strings.Count(strings.TrimSpace(quiet.String()), "\n"); n != 0 {
		t.Errorf("a quiet income run printed %d extra line(s):\n%s", n, quiet.String())
	}
}

// TestLoadPrintsTheCashflowBoundary pins the third block, and the same
// defect the two family blocks are pinned against: delete the call and
// nothing else in the suite notices.
//
// The wrapper-coverage line is the one worth having. An unset wrapper
// reads as household, so a retirement or health account among the
// unset ones sits INSIDE the cash pool — its trades counted as the
// household's investing, its contributions absent rather than wrong.
// No reconciliation downstream can see a crossing that never happened.
func TestLoadPrintsTheCashflowBoundary(t *testing.T) {
	t.Parallel()
	var out strings.Builder
	printPassSummary(&out, &spending.Result{Cashflow: spending.CashflowResult{
		ScopeRows: 2, UnresolvedScopeAccounts: 1,
		WrapperRows: 23, WrapperOverrides: 1, FarAccounts: 17, StatedFarAccounts: 5,
		ReferencePairs: 3, StatedCounterPairs: 4, NamedPairs: 6, ConvertedPairs: 8, ReversalPairs: 7, AmbiguousReferences: 2,
		PooledAccountsWithoutWrapper: 4,
		DeclaredAccounts:             3, DeclaredPooled: 2, UnusedDeclarations: 1,
	}})
	got := out.String()
	for _, want := range []string{
		"cashflow: household boundary stamped — 23 wrapper(s), 1 overridden, 2 account(s) " +
			"out of the pool; 17 own-account move(s) carry a far account " +
			"(5 stated by the source itself); the matcher asserted 3 pair(s) on a shared " +
			"reference and 4 on a described counter leg, and paired 6 a narrative named, " +
			"8 across two currencies at the day's rate and 7 reversal(s) on one account",
		"cashflow: 2 source reference(s) named more than one movement",
		"cashflow: 4 pooled account(s) have no tax wrapper",
		"`cashflow.accounts` keys on the account id",
		"cashflow: 3 declared account(s), 2 inside the household pool; 1 named by no rule-placed row",
	} {
		if !strings.Contains(got, want) {
			t.Errorf("the load summary is missing %q:\n%s", want, got)
		}
	}
	// After both families: the boundary is a stamp rather than an
	// enrichment, and the pass writes it last.
	if strings.Index(got, "cashflow:") < strings.Index(got, "income:") {
		t.Errorf("the cashflow block prints before income's:\n%s", got)
	}

	// A deployment whose wrappers are all set says one line.
	var quiet strings.Builder
	printCashflowSummary(&quiet, spending.CashflowResult{WrapperRows: 23, FarAccounts: 17})
	if n := strings.Count(strings.TrimSpace(quiet.String()), "\n"); n != 0 {
		t.Errorf("a covered deployment printed %d extra line(s):\n%s", n, quiet.String())
	}

	// The pass that ENDS the migrated-but-unloaded state says so, once.
	// Before it the pool is every account and every matched own-account
	// move resolves to `vehicles · Unpaired transfers`, which reads as a
	// finding and is not one — so the load that fixes it is the place a
	// reader learns that any earlier report was wrong.
	var first strings.Builder
	printCashflowSummary(&first, spending.CashflowResult{WrapperRows: 23, FirstPass: true})
	if !strings.Contains(first.String(), "FIRST pass") {
		t.Errorf("the first pass did not announce itself:\n%s", first.String())
	}
	if strings.Contains(quiet.String(), "FIRST pass") {
		t.Errorf("a later pass repeated the first-pass notice:\n%s", quiet.String())
	}
}

// A load whose silver went backwards names the reload that re-syncs the
// source, with the run's config, and that reload succeeds.
func TestLoadNamesTheReloadWhenSilverWentBackwards(t *testing.T) {
	t.Parallel()
	cfgPath := setupCLITest(t)
	freshGoldFor(t, cfgPath)
	if _, se, code := run(t, "-c", cfgPath, "load", "schwab-test"); code != 0 {
		t.Fatalf("first load: exit %d: %s", code, se)
	}
	// An older silver restored: its latest change number is below the
	// watermark the first load stored.
	sdb, err := sql.Open("sqlite", "file:"+filepath.Join(filepath.Dir(cfgPath), "schwab.db"))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := sdb.Exec(`DELETE FROM positions; DELETE FROM accounts; DELETE FROM dump_runs;
INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES (500, 1, '/x/0');`); err != nil {
		t.Fatal(err)
	}
	if err := sdb.Close(); err != nil {
		t.Fatal(err)
	}
	_, se, code := run(t, "-c", cfgPath, "load", "schwab-test")
	want := "silver went backwards relative to stored watermark; run '" + commandFor(cfgPath, "reload schwab-test") + "'"
	if code == 0 || !strings.Contains(se, want) {
		t.Errorf("exit %d, stderr lacks %q:\n%s", code, want, se)
	}
	if _, se, code := run(t, "-c", cfgPath, "reload", "schwab-test"); code != 0 {
		t.Errorf("the reload it names: exit %d: %s", code, se)
	}
}
