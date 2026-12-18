package gold

import (
	"context"
	"database/sql"
	"maps"
	"math"
	"slices"
	"testing"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/yield"
)

func TestBenchmarkFundFigures(t *testing.T) {
	t.Parallel()
	day := time.Date(2026, 6, 30, 0, 0, 0, 0, time.UTC)
	dated := func(v float64) *yield.Dated { return &yield.Dated{Value: v, Day: day} }
	lines := func(y, d float64, covered, debt float64, asOf time.Time) *yield.LineSummary {
		return &yield.LineSummary{AsOf: asOf, Yield: &y, Duration: &d, CoveredPct: covered, DurationPct: covered, DebtPct: debt}
	}
	for name, c := range map[string]struct {
		fund          yield.Fund
		yield, length *float64
	}{
		"a stated yield wins, in the report's order": {
			yield.Fund{SECYield: dated(2), TrailingYield: dated(3), Lines: lines(9, 9, 100, 0, day)}, f64(2), f64(0)},
		"a distribution yield beats a SEC yield": {
			yield.Fund{DistributionYield: dated(1), SECYield: dated(2)}, f64(1), nil},
		"a stated duration wins": {
			yield.Fund{Duration: dated(6), Risk: map[string]map[string]float64{"USD": {"5Y": 1}}, NetAssets: f64(100)}, nil, f64(6)},
		"a filing's DV01 over its net assets beats the lines": {
			yield.Fund{Risk: map[string]map[string]float64{"USD": {"5Y": 30, "10Y": 20}}, NetAssets: f64(100_000),
				Lines: lines(4, 9, 100, 100, day)}, f64(4), f64(5)},
		"the lines stand in where they cover enough": {
			yield.Fund{Lines: lines(4, 8, 60, 50, day)}, f64(4), f64(4)},
		"lines that cover too little say nothing": {
			yield.Fund{Lines: lines(4, 8, 40, 50, day)}, nil, nil},
		"lines dated after the day say nothing of it": {
			yield.Fund{Lines: lines(4, 8, 100, 100, day.AddDate(0, 1, 0))}, nil, nil},
		"a fund with next to no debt has no duration to speak of": {
			yield.Fund{Lines: &yield.LineSummary{AsOf: day.AddDate(0, 1, 0), DebtPct: 0.5}}, nil, f64(0)},
		"no record, no figure": {yield.Fund{}, nil, nil},
	} {
		y, d := benchmarkFundFigures(&c.fund, day)
		same := func(a, b *float64) bool { return (a == nil) == (b == nil) && (a == nil || math.Abs(*a-*b) < 1e-9) }
		if !same(y, c.yield) || !same(d, c.length) {
			t.Errorf("%s: yield %v duration %v", name, y, d)
		}
	}
}

// A filing's DV01s add up in one order on every run, so the last bits of
// the duration hold still.
func TestBenchmarkFundDurationIgnoresMapOrder(t *testing.T) {
	t.Parallel()
	f := yield.Fund{NetAssets: f64(1000), Risk: map[string]map[string]float64{
		"CHF": {"2Y": 0.1, "5Y": 0.7, "10Y": 1.3}, "EUR": {"2Y": 0.2, "5Y": 1.1, "10Y": 2.9},
		"USD": {"2Y": 0.3, "5Y": 3.1, "10Y": 5.3}}}
	_, want := benchmarkFundFigures(&f, time.Time{})
	for range 100 {
		if _, got := benchmarkFundFigures(&f, time.Time{}); *got != *want {
			t.Fatalf("duration %v, then %v", *want, *got)
		}
	}
}

func TestWeightedNeedsEveryFund(t *testing.T) {
	t.Parallel()
	mix := []benchmarkFundRow{{key: "a", weight: 60}, {key: "b", weight: 40}}
	got := weighted(mix, func(k string) *float64 { return map[string]*float64{"a": f64(1), "b": f64(2)}[k] })
	if got == nil || math.Abs(*got-1.4) > 1e-12 {
		t.Errorf("weighted = %v", got)
	}
	if weighted(mix, func(k string) *float64 { return map[string]*float64{"a": f64(1)}[k] }) != nil {
		t.Error("a fund with no figure leaves the mix with none")
	}
}

func exposureTotals(t *testing.T, db *sql.DB, ctx context.Context) map[string]float64 {
	t.Helper()
	out := map[string]float64{}
	if err := scanAll(ctx, db, `SELECT dimension, sum(share_pct) FROM benchmark_exposure WHERE benchmark = 'Test' GROUP BY 1`,
		func(rows *sql.Rows) error {
			var d string
			var v float64
			if err := rows.Scan(&d, &v); err != nil {
				return err
			}
			out[d] = v
			return nil
		}); err != nil {
		t.Fatal(err)
	}
	return out
}

// syncTestBenchmark names the mix exposureTotals reads: a fund of the
// exposure fixture and one gold holds nothing of.
func syncTestBenchmark(t *testing.T, db *sql.DB, ctx context.Context) {
	t.Helper()
	if _, err := SyncBenchmarks(ctx, db, []canonical.Benchmark{{Name: "Test", Funds: []canonical.BenchmarkFund{
		{FundRef: "symbol:FUNDX", WeightPct: 60}, {FundRef: "symbol:NOPE", WeightPct: 40}}}}); err != nil {
		t.Fatal(err)
	}
}

// The look-through alone. TestMaterializeExposureMatchesTheLiveViews runs
// it inside the whole pass and checks the household's rows beside it.
func TestMaterializeBenchmarkExposureLooksThroughTheMix(t *testing.T) {
	t.Parallel()
	db, ctx := openExposureFixture(t)
	if _, err := RebuildExposure(ctx, db); err != nil {
		t.Fatal(err)
	}
	syncTestBenchmark(t, db, ctx)
	tx, commit, err := beginPinned(ctx, db)
	if err != nil {
		t.Fatal(err)
	}
	defer tx.Rollback() //nolint:errcheck — no-op after commit
	if _, err := materializeBenchmarkExposure(ctx, tx, exAsOf, 2); err != nil {
		t.Fatal(err)
	}
	if err := commit(); err != nil {
		t.Fatal(err)
	}
	totals := exposureTotals(t, db, ctx)
	for _, d := range []string{BenchmarkDimClass, BenchmarkDimSector, BenchmarkDimRegion, BenchmarkDimCountry,
		BenchmarkDimCurrency, BenchmarkDimFundCurrency, debtDimensionCredit, debtDimensionMaturity,
		BenchmarkDimSecurity, BenchmarkDimIssuer} {
		if math.Abs(totals[d]-100) > 1e-6 {
			t.Errorf("%s sums to %v, want the whole mix: %v", d, totals[d], totals)
		}
	}
	var leaked int
	if err := db.QueryRowContext(ctx, `SELECT count(*) FROM report_exposure`).Scan(&leaked); err != nil {
		t.Fatal(err)
	}
	if leaked != 0 {
		t.Errorf("%d report_exposure rows: the virtual holdings leaked", leaked)
	}
	// The macro's shadow is gone with the pass: the live view reads the
	// household's holdings again, real estate among them, which no
	// benchmark holds.
	classes, err := ExposureClasses(ctx, db, exAsOf, "USD")
	if err != nil {
		t.Fatal(err)
	}
	if !slices.ContainsFunc(classes, func(c ExposureClassRow) bool { return c.AssetClass == "real_estate" }) {
		t.Errorf("the live view reads %+v, no real estate: the shadow outlived the pass", classes)
	}
}

// A household's issuer finds the benchmark's share under its own key:
// the (none) row, an issuer of an LEI, and one a name alone keys, which
// the benchmark spells another way. Another issuer of that spelling, under
// an LEI, changes nothing. Every name and LEI is invented.
func TestBenchmarkWeightsOfIssuersGoByKey(t *testing.T) {
	t.Parallel()
	db, ctx, at := seedIssuerBonds(t, []issuerBond{
		{"AB", "0000000A1", "ALPHA EXAMPLE 3% 2030", "USD", 1000, "QQQQ00000000000000A1", "Alpha Example Corp"},
	}, nil)
	snap := at - 86399
	execEach(t, db,
		`INSERT INTO instruments (silver_source_id, instrument_external_id, asset_class, vehicle, symbol, name, currency,
		    first_seen_at, last_seen_at) VALUES ('test-src', 'QFOO', 'public_equity', 'stock', 'QFOO', 'Foo Example Inc.', 'USD', 0, 0),
		    ('test-src', 'HOME', 'real_estate', 'real_property', NULL, 'Home', 'USD', 0, 0)`,
		`INSERT INTO positions (silver_source_id, snapshot_at, account_external_id, position_key, instrument_external_id,
		    asset_class, vehicle, currency, quantity, market_value) VALUES
		    ('test-src', `+itoa(snap)+`, 'A', 'QFOO', 'QFOO', 'public_equity', 'stock', 'USD', 1, 1000),
		    ('test-src', `+itoa(snap)+`, 'A', 'HOME', 'HOME', 'real_estate', 'real_property', 'USD', 1, 1000)`,
		`INSERT INTO benchmark_exposure (computed_at, benchmark, dimension, bucket, label, lei, share_pct) VALUES
		    (1, 'Test', 'issuer', '(none)', NULL, NULL, 5),
		    (1, 'Test', 'issuer', 'lei:QQQQ00000000000000A1', 'ALPHA EXAMPLE', 'QQQQ00000000000000A1', 60),
		    (1, 'Test', 'issuer', 'name:FOO EXAMPLE', 'FOO EXAMPLE CORP', NULL, 20),
		    (1, 'Test', 'issuer', 'lei:QQQQ00000000000000F1', 'FOO EXAMPLE INC.', 'QQQQ00000000000000F1', 15)`)
	rebuildExposureWithDefaults(t, db, ctx)
	weights, err := BenchmarkWeights(ctx, db, "Test", BenchmarkDimIssuer)
	if err != nil {
		t.Fatal(err)
	}
	iss, err := ExposureIssuers(ctx, db, at, "USD")
	if err != nil {
		t.Fatal(err)
	}
	got := map[string]float64{}
	for _, r := range iss {
		got[r.Issuer] = weights[r.BenchmarkKey()]
	}
	if want := map[string]float64{"(none)": 5, "Alpha Example Corp": 60, "Foo Example Inc.": 20}; !maps.Equal(got, want) {
		t.Errorf("the benchmark's weights %v, want %v", got, want)
	}
}
