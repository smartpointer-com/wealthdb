package ubs

import (
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/silvertest"
)

// mortgageFoldPSN is a PSN silver of one custody holding on each of the
// given days, and a cash balance alone on day 250.
func mortgageFoldPSN(t *testing.T, days ...int64) string {
	t.Helper()
	path, db := newFixtureSilver(t)
	for _, d := range days {
		silvertest.Exec(t, db, `INSERT INTO holdings(snapshot_at, relationship_id, safekeeping_external_id, isin, payload)
            VALUES (?, 'SFTPCHxx', 'CH00SAFE', 'CH0000000001', '{"fields":{"19A":[":HOLD//CHF100,"]}}')`, d)
	}
	silvertest.Exec(t, db, `INSERT INTO cash_balances(snapshot_at, relationship_id, account_external_id, balance_kind, currency_iso, payload)
        VALUES (250, 'SFTPCHxx', 'CH00CASH', 'closing', 'CHF', '{"amount":10.00,"credit_debit":"C"}')`)
	return path
}

// mortgagePositions are the mortgage positions of the stream, by day and
// account, each its market value as text.
func mortgagePositions(t *testing.T, conn silver.Connection) map[int64]map[string]string {
	t.Helper()
	out := map[int64]map[string]string{}
	for _, b := range silvertest.Snapshots(t, conn, canonical.Window{Start: 0, End: 10000, HasChanges: true}) {
		for _, p := range b.Positions {
			if p.Vehicle != canonical.VehicleMortgage {
				continue
			}
			if out[p.SnapshotAt] == nil {
				out[p.SnapshotAt] = map[string]string{}
			}
			if _, dup := out[p.SnapshotAt][p.AccountExternalID]; dup {
				t.Errorf("day %d: two rows of mortgage %s", p.SnapshotAt, p.AccountExternalID)
			}
			v := "nil"
			if p.MarketValue != nil {
				v = p.MarketValue.String()
			}
			if string(p.Payload) == string(silver.ClosureMarkerPayload) {
				v += " (closure)"
			}
			out[p.SnapshotAt][p.AccountExternalID] = v
		}
	}
	return out
}

// assertMortgages compares the mortgage positions by day and account.
func assertMortgages(t *testing.T, got, want map[int64]map[string]string) {
	t.Helper()
	if len(got) != len(want) {
		t.Errorf("days with a mortgage = %v, want %v", got, want)
	}
	for day, accounts := range want {
		for id, v := range accounts {
			if got[day][id] != v {
				t.Errorf("day %d mortgage %s = %q, want %q", day, id, got[day][id], v)
			}
		}
		if len(got[day]) != len(accounts) {
			t.Errorf("day %d mortgages = %v, want %v", day, got[day], accounts)
		}
	}
}

// Each PSN day carries each mortgage as the newest dump at or before it
// states it, a day before the first dump as the first dump states it. A
// mortgage first listed by a later dump is not on the days before it. A
// mortgage a dump of its relationship leaves out takes one zero row, on
// the first PSN holdings day from that dump, and none after it. A dump
// with no mortgage row decides nothing, and a PSN batch without
// positions carries no mortgage.
func TestTheFoldStatesEachMortgageAsItsDumpDoes(t *testing.T) {
	webPath, web := silvertest.NewDB(t, webSilverSchemaSQL)
	silvertest.Exec(t, web, `
INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES
    (150, 17, '/x/1'), (350, 17, '/x/2'), (450, 17, '/x/3'), (470, 17, '/x/4');
INSERT INTO positions(snapshot_at, portfolio_external_id, account_external_id, instrument_isin,
                      currency_iso, market_value, description, payload) VALUES
    (150, 'P1', 'CH00WEBCASH', NULL, 'CHF', 10, 'Checking', '{}'),
    (350, 'P1', 'CH00WEBCASH', NULL, 'CHF', 10, 'Checking', '{}'),
    (450, 'P1', 'CH00WEBCASH', NULL, 'CHF', 10, 'Checking', '{}');
INSERT INTO mortgages(snapshot_at, account_external_id, banking_relationship_id, currency_iso,
                      outstanding_balance, payload) VALUES
    (150, 'M1', 'REL1', 'CHF', -1000, '{}'),
    (350, 'M1', 'REL1', 'CHF', -900, '{}'),
    (350, 'M2', 'REL1', 'CHF', -500, '{}'),
    (450, 'M2', 'REL1', 'CHF', -500, '{}');`)
	conn := openSubsources(t, mortgageFoldPSN(t, 100, 200, 300, 400, 500, 600), webPath)
	got := mortgagePositions(t, conn)

	want := map[int64]map[string]string{
		100: {"M1": "-1000"},
		200: {"M1": "-1000"},
		300: {"M1": "-1000"},
		400: {"M1": "-900", "M2": "-500"},
		500: {"M1": "0 (closure)", "M2": "-500"},
		600: {"M2": "-500"},
	}
	assertMortgages(t, got, want)
}

// A dump that read positions and no mortgage, such as a positions pass
// over one portfolio view, is no evidence about a mortgage: the mortgage
// keeps the figure of the dump before it and takes no zero row.
func TestAPartialDumpDoesNotEndAMortgage(t *testing.T) {
	webPath, web := silvertest.NewDB(t, webSilverSchemaSQL)
	silvertest.Exec(t, web, `
INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES
    (150, 17, '/x/1'), (350, 17, '/x/2');
INSERT INTO positions(snapshot_at, portfolio_external_id, account_external_id, instrument_isin,
                      currency_iso, market_value, description, payload) VALUES
    (150, 'P1', 'CH00WEBCASH', NULL, 'CHF', 10, 'Checking', '{}'),
    (350, 'P1', 'CH00WEBCASH', NULL, 'CHF', 10, 'Checking', '{}');
INSERT INTO mortgages(snapshot_at, account_external_id, banking_relationship_id, currency_iso,
                      outstanding_balance, payload) VALUES
    (150, 'M1', 'REL1', 'CHF', -1000, '{}');`)
	got := mortgagePositions(t, openSubsources(t, mortgageFoldPSN(t, 100, 200, 400, 500), webPath))
	assertMortgages(t, got, map[int64]map[string]string{
		100: {"M1": "-1000"}, 200: {"M1": "-1000"}, 400: {"M1": "-1000"}, 500: {"M1": "-1000"},
	})
}

// A dump that lists a mortgage of a relationship is evidence about every
// mortgage of it: one it leaves out ends with one zero row, and the one
// it lists goes on.
func TestAMortgageItsRelationshipsDumpLeavesOutEnds(t *testing.T) {
	webPath, web := silvertest.NewDB(t, webSilverSchemaSQL)
	silvertest.Exec(t, web, `
INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES
    (150, 17, '/x/1'), (350, 17, '/x/2');
INSERT INTO mortgages(snapshot_at, account_external_id, banking_relationship_id, currency_iso,
                      outstanding_balance, payload) VALUES
    (150, 'M1', 'REL1', 'CHF', -1000, '{}'),
    (150, 'M2', 'REL1', 'CHF', -500, '{}'),
    (350, 'M2', 'REL1', 'CHF', -500, '{}');`)
	got := mortgagePositions(t, openSubsources(t, mortgageFoldPSN(t, 100, 200, 400, 500), webPath))
	assertMortgages(t, got, map[int64]map[string]string{
		100: {"M1": "-1000", "M2": "-500"},
		200: {"M1": "-1000", "M2": "-500"},
		400: {"M1": "0 (closure)", "M2": "-500"},
		500: {"M2": "-500"},
	})
}

// A dump that lists the mortgages of one relationship says nothing of
// another's: the other's mortgage keeps its figure. The relationship is
// compared where both rows state one, else the portfolio. A mortgage that
// states neither is spoken for by any dump with a mortgage row.
func TestADumpOfAnotherRelationshipDoesNotEndAMortgage(t *testing.T) {
	kept := map[int64]map[string]string{
		100: {"M1": "-1000", "M2": "-500"},
		200: {"M1": "-1000", "M2": "-500"},
		400: {"M1": "-900", "M2": "-500"},
		500: {"M1": "-900", "M2": "-500"},
	}
	for _, c := range []struct {
		name       string
		rel1, rel2 string // banking_relationship_id of M1's and M2's rows
		pf1, pf2   string // portfolio_external_id of M1's and M2's rows
		want       map[int64]map[string]string
	}{
		{"by relationship", "REL1", "REL2", "", "", kept},
		{"by portfolio", "", "", "P1", "P2", kept},
		{"by relationship over a shared portfolio", "REL1", "REL2", "P1", "P1", kept},
		{"neither stated", "", "", "", "", map[int64]map[string]string{
			100: {"M1": "-1000", "M2": "-500"},
			200: {"M1": "-1000", "M2": "-500"},
			400: {"M1": "-900", "M2": "0 (closure)"},
			500: {"M1": "-900"},
		}},
	} {
		t.Run(c.name, func(t *testing.T) {
			webPath, web := silvertest.NewDB(t, webSilverSchemaSQL)
			silvertest.Exec(t, web, `INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir)
                VALUES (150, 17, '/x/1'), (350, 17, '/x/2')`)
			silvertest.Exec(t, web, `
INSERT INTO mortgages(snapshot_at, account_external_id, banking_relationship_id,
                      portfolio_external_id, currency_iso, outstanding_balance, payload) VALUES
    (150, 'M1', NULLIF(?1, ''), NULLIF(?3, ''), 'CHF', -1000, '{}'),
    (150, 'M2', NULLIF(?2, ''), NULLIF(?4, ''), 'CHF', -500, '{}'),
    (350, 'M1', NULLIF(?1, ''), NULLIF(?3, ''), 'CHF', -900, '{}')`, c.rel1, c.rel2, c.pf1, c.pf2)
			got := mortgagePositions(t, openSubsources(t, mortgageFoldPSN(t, 100, 200, 400, 500), webPath))
			assertMortgages(t, got, c.want)
		})
	}
}

// A maturity notice dated on or after the first PSN holdings day gives
// way to the PSN stream's row of the mortgage, so a statement batch of
// another account on that day does not carry a second row of it. A
// notice before that day stays.
func TestANoticeInThePSNEraGivesWayToTheFold(t *testing.T) {
	webPath, web := silvertest.NewDB(t, webSilverSchemaSQL)
	silvertest.Exec(t, web, `
INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES (150, 17, '/x/1');
INSERT INTO positions(snapshot_at, portfolio_external_id, account_external_id, instrument_isin,
                      currency_iso, market_value, description, payload) VALUES
    (150, 'P1', 'CH00WEBCASH', NULL, 'CHF', 10, 'Checking', '{}');
INSERT INTO mortgages(snapshot_at, account_external_id, banking_relationship_id, currency_iso,
                      outstanding_balance, payload) VALUES
    (150, 'M1', 'REL1', 'CHF', -1000, '{}');
INSERT INTO historical_cash_balances(period_end, account_external_id, currency_iso, period_start,
    opening_balance, closing_balance, source_doc_token, payload) VALUES
    (50, 'CH00OTHER', 'CHF', 0, 40, 50, 'doc-1', '{}'),
    (300, 'CH00OTHER', 'CHF', 200, 50, 60, 'doc-2', '{}');
INSERT INTO historical_mortgages(as_of_date, account_external_id, currency_iso, outstanding_balance,
    product_name, source_doc_token, payload) VALUES
    (50, 'M1', 'CHF', 1100, 'Fixed-rate mortgage', 'doc-3', '{}'),
    (300, 'M1', 'CHF', 1000, 'Fixed-rate mortgage', 'doc-4', '{}');`)
	got := mortgagePositions(t, openSubsources(t, mortgageFoldPSN(t, 100, 300), webPath))
	for day, want := range map[int64]string{50: "-1100", 100: "-1000", 300: "-1000"} {
		if got[day]["M1"] != want {
			t.Errorf("day %d mortgage = %q, want %q", day, got[day]["M1"], want)
		}
	}
}
