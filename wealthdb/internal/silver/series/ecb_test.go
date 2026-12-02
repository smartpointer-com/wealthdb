package series

import (
	"context"
	"database/sql"
	"encoding/json"
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/silvertest"
)

// ecbSchemaSQL is the ecb fixture schema. It lives in ecb/testdata, where
// the collector's schema test (collectors/ecb/tests/test_schema.py)
// compares it with the collector's migrations.
var ecbSchemaSQL = mustRead("../ecb/testdata/silver_schema.sql")

const (
	ecbDay1 = int64(1_767_571_200) // 2026-01-05
	ecbDay2 = int64(1_767_657_600) // 2026-01-06
)

// ecbRun1 and ecbRun2 are two fetch runs. The first wrote both days, the
// second rewrote the second.
const (
	ecbRun1 = int64(1_767_700_000)
	ecbRun2 = int64(1_767_786_400)
)

// newECB opens the seeded ecb silver (seedECB).
func newECB(t *testing.T) silver.Connection {
	t.Helper()
	path, _ := seedECB(t)
	return silvertest.Open(t, &Adapter{kind: "ecb"}, path)
}

// seedECB is an ecb silver of two days of invented rates against the
// euro, loaded by one fetch run. The second day has no dollar rate, so
// it gets no crosses.
func seedECB(t *testing.T) (string, *sql.DB) {
	t.Helper()
	path, db := silvertest.NewDB(t, ecbSchemaSQL)
	silvertest.Exec(t, db, `INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES (?, 1, '/x/1')`, ecbRun1)
	silvertest.Exec(t, db, `
        INSERT INTO fx_rates(snapshot_at, base_currency_iso, quote_currency_iso, mid, payload, loaded_at) VALUES
            (?, 'CHF', 'EUR', '0.9312', '{}', ?),
            (?, 'JPY', 'EUR', '162.41', '{}', ?),
            (?, 'USD', 'EUR', '1.0425', '{}', ?),
            (?, 'CHF', 'EUR', '0.9320', '{}', ?)`,
		ecbDay1, ecbRun1, ecbDay1, ecbRun1, ecbDay1, ecbRun1, ecbDay2, ecbRun1)
	return path, db
}

// A run past the watermark opens a window over the days it wrote, not
// the whole history: the second run rewrote the second day alone.
func TestECBWindowSpansTheDaysOfNewRuns(t *testing.T) {
	path, db := seedECB(t)
	silvertest.Exec(t, db, `INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES (?, 1, '/x/2')`, ecbRun2)
	silvertest.Exec(t, db, `UPDATE fx_rates SET mid = '0.9330', loaded_at = ? WHERE snapshot_at = ?`, ecbRun2, ecbDay2)
	conn := silvertest.Open(t, &Adapter{kind: "ecb"}, path)
	ctx := context.Background()

	w, err := conn.ChangeWindow(ctx, ecbRun1)
	if err != nil {
		t.Fatal(err)
	}
	if !w.HasChanges || w.Start != ecbDay2 || w.End != ecbDay2 || w.NewChangeNumber != ecbRun2 {
		t.Fatalf("window = %+v, want the second day alone, to run 2", w)
	}
	fx := silvertest.Merged(t, conn, w).FxRates
	if len(fx) != 1 || fx[0].SnapshotAt != ecbDay2 || fx[0].MidRate.String() != "0.933" {
		t.Errorf("rates = %+v, want the second day's one rate", fx)
	}
	if w, err = conn.ChangeWindow(ctx, -1); err != nil || w.Start != ecbDay1 || w.End != ecbDay2 {
		t.Errorf("first load: window = %+v, %v; want both days", w, err)
	}
	if w, err = conn.ChangeWindow(ctx, ecbRun2); err != nil || w.HasChanges {
		t.Errorf("no run past the watermark: window = %+v, %v", w, err)
	}
}

// A run that revised only the dollar's rate of a day re-emits the whole
// day: each of its rates, and each cross at the new dollar rate.
func TestECBWindowReemitsTheCrossesOfARevisedDollar(t *testing.T) {
	path, db := seedECB(t)
	silvertest.Exec(t, db, `INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES (?, 1, '/x/2')`, ecbRun2)
	silvertest.Exec(t, db, `UPDATE fx_rates SET mid = '1.05', loaded_at = ? WHERE snapshot_at = ? AND base_currency_iso = 'USD'`,
		ecbRun2, ecbDay1)
	conn := silvertest.Open(t, &Adapter{kind: "ecb"}, path)
	w, err := conn.ChangeWindow(context.Background(), ecbRun1)
	if err != nil {
		t.Fatal(err)
	}
	if !w.HasChanges || w.Start != ecbDay1 || w.End != ecbDay1 {
		t.Fatalf("window = %+v, want the first day alone", w)
	}
	checkRates(t, ecbRatesIn(t, conn, w), map[string]string{
		"CHF/EUR@1": "0.9312", "JPY/EUR@1": "162.41", "USD/EUR@1": "1.05",
		// 0.9312 / 1.05 and 162.41 / 1.05, to ten places.
		"CHF/USD@1": "0.8868571429", "JPY/USD@1": "154.6761904762",
	})
}

// ecbRates are the rates a first load of conn emits, by base/quote@day.
func ecbRates(t *testing.T, conn silver.Connection) map[string]canonical.FxRateChange {
	t.Helper()
	w, err := conn.ChangeWindow(context.Background(), -1)
	if err != nil {
		t.Fatal(err)
	}
	return ecbRatesIn(t, conn, w)
}

// ecbRatesIn are the rates conn emits over w, by base/quote@day.
func ecbRatesIn(t *testing.T, conn silver.Connection, w canonical.Window) map[string]canonical.FxRateChange {
	t.Helper()
	out := map[string]canonical.FxRateChange{}
	for _, r := range silvertest.Merged(t, conn, w).FxRates {
		k := r.BaseCurrency + "/" + r.QuoteCurrency + "@" + map[int64]string{ecbDay1: "1", ecbDay2: "2"}[r.SnapshotAt]
		if _, dup := out[k]; dup {
			t.Errorf("%s emitted twice", k)
		}
		out[k] = r
	}
	return out
}

func TestECBRegistersAsAnExchangeRateSource(t *testing.T) {
	c, ok := silver.CollectorNamed("ecb")
	if !ok || !c.FX || c.Group != silver.GroupMarketData {
		t.Fatalf("ecb = %+v, %v; want a market-data source of exchange rates", c, ok)
	}
}

// ecbFirstLoad are the rates a first load of the seeded silver emits
// (seedECB): each stored rate, and the dollar crosses of the first day.
var ecbFirstLoad = map[string]string{
	"CHF/EUR@1": "0.9312", "JPY/EUR@1": "162.41", "USD/EUR@1": "1.0425", "CHF/EUR@2": "0.932",
	// 0.9312 / 1.0425 and 162.41 / 1.0425, to ten places.
	"CHF/USD@1": "0.8932374101", "JPY/USD@1": "155.7889688249",
}

// checkRates holds the mid rates of got to want, by base/quote@day.
func checkRates(t *testing.T, got map[string]canonical.FxRateChange, want map[string]string) {
	t.Helper()
	if len(got) != len(want) {
		t.Errorf("rates = %v, want %d", keys(got), len(want))
	}
	for k, mid := range want {
		r, ok := got[k]
		if !ok {
			t.Errorf("%s not emitted", k)
			continue
		}
		if w, _ := canonical.NewDecimalFromString(mid); !r.MidRate.Equal(w) {
			t.Errorf("%s = %s, want %s", k, r.MidRate, mid)
		}
	}
}

// Each stored rate passes as it is, and each currency of a day with a
// dollar rate gains its rate against the dollar.
func TestECBEmitsItsRatesAndTheirDollarCrosses(t *testing.T) {
	checkRates(t, ecbRates(t, newECB(t)), ecbFirstLoad)
}

// A cross does not depend on the page its dollar rate comes in: the
// dollar's rates of the whole window are read before the first page, so
// a page of one rate each gives the same crosses.
func TestECBCrossesSpanPages(t *testing.T) {
	lowered := silver.FxBatchSize
	silver.FxBatchSize = 1
	t.Cleanup(func() { silver.FxBatchSize = lowered })
	checkRates(t, ecbRates(t, newECB(t)), ecbFirstLoad)
}

// The euro cross survives the trip through the dollar: CHF per JPY by
// the two crosses is CHF per JPY by the two stored rates.
func TestECBCrossesCancelTheDollar(t *testing.T) {
	got := ecbRates(t, newECB(t))
	viaUSD := got["CHF/USD@1"].MidRate.Div(got["JPY/USD@1"].MidRate)
	viaEUR := got["CHF/EUR@1"].MidRate.Div(got["JPY/EUR@1"].MidRate)
	if diff := viaUSD.Sub(viaEUR).Abs(); diff.GreaterThan(canonical.NewDecimalFromFloat(1e-12)) {
		t.Errorf("CHF per JPY through USD %s, through EUR %s", viaUSD, viaEUR)
	}
}

func TestECBCrossPayloadNamesItsFixing(t *testing.T) {
	var p map[string]string
	if err := json.Unmarshal(ecbRates(t, newECB(t))["CHF/USD@1"].Payload, &p); err != nil {
		t.Fatal(err)
	}
	if p["through"] != "EUR" || p["base_per_eur"] != "0.9312" || p["usd_per_eur"] != "1.0425" {
		t.Errorf("payload = %v", p)
	}
}

// fred states no cross: its rates are against the dollar already.
func TestFredEmitsNoCrosses(t *testing.T) {
	path, db := newFredSilver(t)
	seedFred(t, db)
	w, err := openFred(t, path).ChangeWindow(context.Background(), -1)
	if err != nil {
		t.Fatal(err)
	}
	if n := len(silvertest.Merged(t, openFred(t, path), w).FxRates); n != 3 {
		t.Errorf("fred rates = %d, want its 3 stored ones", n)
	}
}

func TestECBStatesNoRateSeries(t *testing.T) {
	path, db := silvertest.NewDB(t, ecbSchemaSQL)
	var n int
	if err := db.QueryRow(`SELECT count(*) FROM sqlite_master WHERE name = 'rates'`).Scan(&n); err != nil || n != 0 {
		t.Fatalf("ecb fixture holds a rates table: %d, %v", n, err)
	}
	_ = silvertest.Open(t, &Adapter{kind: "ecb"}, path) // opens without one
}

func keys(m map[string]canonical.FxRateChange) []string {
	var out []string
	for k := range m {
		out = append(out, k)
	}
	return out
}
