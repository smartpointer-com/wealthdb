package ubs

import (
	"context"
	"fmt"
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/silvertest"
)

// statementCashBalances are the statement cash balances a web-only
// connection emits over w, each "<kind>@<day>".
func statementCashBalances(t *testing.T, r *webReader, w canonical.Window) map[string]string {
	t.Helper()
	out := map[string]string{}
	stream := connSnapshots(t, &Connection{web: r}, w)
	for {
		batch, more, err := stream.Next(context.Background())
		if err != nil {
			t.Fatal(err)
		}
		for _, b := range batch.CashBalances {
			out[fmt.Sprintf("%s@%d", b.BalanceKind, b.SnapshotAt)] = b.Amount.String()
		}
		if !more {
			break
		}
	}
	return out
}

// A statement period's closing balance is read whatever becomes of its
// opening balance: one the statement does not state, and one before the
// window's start.
func TestAStatementClosingBalanceStandsWithoutItsOpening(t *testing.T) {
	r := newWebFixture(t)
	silvertest.Exec(t, r.db, `
INSERT INTO historical_cash_balances(period_end, account_external_id, currency_iso, period_start,
    opening_balance, closing_balance, source_doc_token, payload) VALUES
    (800, 'CH00CASH', 'CHF', 500, NULL, 200, 'doc-1', '{}'),
    (1800, 'CH00CASH', 'CHF', 1500, 200, 300, 'doc-2', '{}');`)

	got := statementCashBalances(t, r, canonical.Window{Start: 0, End: 10000, HasChanges: true})
	if got["closing@800"] != "200" || got["opening@1500"] != "200" || got["closing@1800"] != "300" {
		t.Errorf("full window balances = %v, want closing@800, opening@1500 and closing@1800", got)
	}
	if _, ok := got["opening@500"]; ok {
		t.Errorf("an opening the statement does not state was emitted: %v", got)
	}

	got = statementCashBalances(t, r, canonical.Window{Start: 1600, End: 10000, HasChanges: true})
	if len(got) != 1 || got["closing@1800"] != "300" {
		t.Errorf("window from 1600 = %v, want closing@1800 alone", got)
	}
}

// A statement holding that states no currency or no "Valued in"
// currency loads, without either.
func TestAStatementHoldingWithoutCurrenciesLoads(t *testing.T) {
	r := newWebFixture(t)
	silvertest.Exec(t, r.db, liveWebTables+`
INSERT INTO historical_position_snapshots(as_of_date, portfolio_external_id, account_external_id,
    instrument_isin, currency_iso, units, market_value, market_value_currency, description,
    source_doc_token, payload) VALUES
    (1000, '0999AAAAAAAA01', '', 'CH0000000001', NULL, 10, 1500, NULL, 'Reg.shs Example AG',
     'doc-1', '{}');`)

	merged := silvertest.Merged(t, &Connection{web: r}, canonical.Window{Start: 0, End: 10000, HasChanges: true})
	if len(merged.Positions) != 1 {
		t.Fatalf("positions = %d, want 1", len(merged.Positions))
	}
	if p := merged.Positions[0]; p.Currency != "" || p.MarketValue == nil || p.MarketValue.String() != "1500" {
		t.Errorf("position = currency %q value %v, want no currency and 1500", p.Currency, p.MarketValue)
	}
}

// A statement holding of an ISIN that PSN describes takes PSN's class,
// on its position as on its instrument, whatever its description reads
// as.
func TestAStatementHoldingTakesPSNsClass(t *testing.T) {
	psnPath, psnDB := newFixtureSilver(t)
	silvertest.Exec(t, psnDB, `
INSERT INTO instruments(snapshot_at, relationship_id, isin, payload) VALUES
    (2000, 'SFTPCHxx', 'XS0000000011', '{"InstrCtgyCFI":"DBFTFR","InstrNm":"Example Notes","GacInstrRskCcyIsoCd":"CHF"}');`)
	webPath, web := silvertest.NewDB(t, webSilverSchemaSQL)
	silvertest.Exec(t, web, `
INSERT INTO historical_position_snapshots(as_of_date, portfolio_external_id, account_external_id,
    instrument_isin, currency_iso, units, market_value, market_value_currency, description,
    source_doc_token, payload) VALUES
    (1000, '0999AAAAAAAA01', '', 'XS0000000011', 'CHF', 10000, 10100, 'CHF',
     '1.5 % Notes Example Issuer 2020-2030', 'doc-1', '{}'),
    (1000, '0999AAAAAAAA01', '', 'CH0000000001', 'CHF', 10, 1500, 'CHF',
     'Reg.shs Example AG', 'doc-1', '{}');`)

	conn := openSubsources(t, psnPath, webPath)
	for _, b := range silvertest.Snapshots(t, conn, canonical.Window{Start: 0, End: 1500, HasChanges: true}) {
		for _, p := range b.Positions {
			want := canonical.AssetClassFixedIncome
			if p.PositionKey == "CH0000000001" {
				want = canonical.AssetClassPublicEquity
			}
			if p.AssetClass != want {
				t.Errorf("position %s = %s/%s, want %s", p.PositionKey, p.AssetClass, p.Vehicle, want)
			}
		}
		for _, i := range b.Instruments {
			if i.InstrumentExternalID == "XS0000000011" && i.AssetClass != canonical.AssetClassFixedIncome {
				t.Errorf("instrument = %s/%s, want PSN's class", i.AssetClass, i.Vehicle)
			}
		}
	}
}
