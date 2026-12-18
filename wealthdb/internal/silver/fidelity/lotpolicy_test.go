package fidelity

import (
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/lots"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/silvertest"
)

func TestCorporateActionReadsTheAction(t *testing.T) {
	for desc, want := range map[string]canonical.TxAction{
		"RETURN OF CAPITAL EXAMPLE CORP":         canonical.TxActionReturnOfCapital,
		"IN LIEU OF FRX SHARE EXAMPLE CORP":      canonical.TxActionCashInLieu,
		"Expired call":                           canonical.TxActionExpiry,
		"MERGER MER FROM 000000000 EXAMPLE":      canonical.TxActionReorganization,
		"REVERSE SPLIT R/S FROM 000000000":       canonical.TxActionReorganization,
		"DISTRIBUTION EXAMPLE CORP (XYZ) (Cash)": canonical.TxActionReorganization,
		"":                                       canonical.TxActionReorganization,
	} {
		if got := lotAction(canonical.TxKindCorporateAction, desc); got != want {
			t.Errorf("%q: %q, want %q", desc, got, want)
		}
	}
	if got := lotAction(canonical.TxKindDividend, "RETURN OF CAPITAL EXAMPLE CORP"); got != "" {
		t.Errorf("a dividend's kind says it: %q", got)
	}
	p, ok := lots.PolicyFor(kindName)
	if !ok || p.Mode != lots.Fill || !p.DatedBySettlement {
		t.Errorf("policy %+v", p)
	}
}

// An option leg keyed on its underlying moves no lot of the stock,
// whatever its kind; the stock's own rows read by their kind.
func TestAnOptionLegOnTheStockMovesNoLot(t *testing.T) {
	for desc, kind := range map[string]canonical.TxKind{
		"YOU BOUGHT PUT (XYZ) EXAMPLE CORP CL A":           canonical.TxKindBuy,
		"YOU SOLD CALL (XYZ) EXAMPLE CORP CL A":            canonical.TxKindSell,
		"INTER BROKER DELIVER PUT (XYZ) EXAMPLE CORP CL A": canonical.TxKindTransferOut,
		"EXPIRED CALL (XYZ) EXAMPLE CORP CL A":             canonical.TxKindCorporateAction,
	} {
		if got := lotAction(kind, desc); got != canonical.TxActionIgnore {
			t.Errorf("%q: %q, want ignored", desc, got)
		}
	}
	if got := lotAction(canonical.TxKindSell, "YOU SOLD EXAMPLE CORP CL A @ 100.00"); got != "" {
		t.Errorf("a share sale: %q", got)
	}
	if got := lotAction(canonical.TxKindCorporateAction, "CALLED BOND EXAMPLE 4.5% 2030"); got != canonical.TxActionReorganization {
		t.Errorf("a call of a bond is no option leg: %q", got)
	}
}

// A canceled trade and the trade it names move no lot: read by its kind
// the cancellation would be a second sale, two disposals where there is
// none. Where no trade answers to a cancellation, it moves the shares by
// its quantity's sign. Where two trades answer, the day it names picks
// one. Every figure is invented.
func TestACanceledTradeMovesNoLot(t *testing.T) {
	const day = 86400
	jan2, jan3, jan4 := int64(19724*day), int64(19725*day), int64(19726*day) // 2024-01-02 to 04
	path, seed := newFixtureSilver(t)
	silvertest.Exec(t, seed, `
        INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES (?4, 3, '/x/1');
        INSERT INTO transactions(activity_id, timestamp, account_external_id, kind, instrument_key, currency, quantity, price, amount, payload) VALUES
            ('sold',     900, 'ACC1', 'SELL', 'XYZ', 'USD', -10, 50, 500.00,
             '{"Action": "YOU SOLD EXAMPLE CORP COM (XYZ) (Cash)"}'),
            ('cancel',   901, 'ACC1', 'SELL', 'XYZ', 'USD', 10, 50, -500.00,
             '{"Action": "SELL CANCEL CANCELED TRADE AS OF 01-02-24 EXAMPLE CORP COM (XYZ) (Cash)"}'),
            ('lonesell', 902, 'ACC1', 'SELL', 'ABC', 'USD', 5, 50, -250.00,
             '{"Action": "SELL CANCEL CANCELED TRADE AS OF 01-02-24 EXAMPLE TWO COM (ABC) (Cash)"}'),
            ('lonebuy',  903, 'ACC1', 'BUY',  'DEF', 'USD', -3, 100, 300.00,
             '{"Action": "BUY CANCEL CANCELED TRADE AS OF 01-02-24 EXAMPLE THREE COM (DEF) (Cash)"}'),
            ('lonecall', 904, 'ACC1', 'SELL', 'XYZ', 'USD', 1, 2, -200.00,
             '{"Action": "SELL CANCEL CALL (XYZ) EXAMPLE CORP JAN 17 25 $50 (100 SHS) (Cash)"}'),
            ('first',    ?1,  'ACC2', 'BUY',  'XYZ', 'USD', 4, 50, -200.00,
             '{"Action": "YOU BOUGHT EXAMPLE CORP COM (XYZ) (Cash)"}'),
            ('second',   ?2,  'ACC2', 'BUY',  'XYZ', 'USD', 4, 50, -200.00,
             '{"Action": "YOU BOUGHT EXAMPLE CORP COM (XYZ) (Cash)"}'),
            ('named',    ?3,  'ACC2', 'BUY',  'XYZ', 'USD', -4, 50, 200.00,
             '{"Action": "BUY CANCEL CANCELED TRADE AS OF 01-02-24 EXAMPLE CORP COM (XYZ) (Cash)"}');`,
		jan2, jan3, jan4, jan4+day)
	conn := openAdapter(t, path)
	got := map[string]canonical.TxAction{}
	for _, tx := range silvertest.Transactions(t, conn, silvertest.WindowSince0(t, conn)) {
		got[tx.TransactionExternalID] = tx.Action
	}
	for id, want := range map[string]canonical.TxAction{
		"sold":     canonical.TxActionIgnore,
		"cancel":   canonical.TxActionIgnore,
		"lonesell": canonical.TxActionIn,
		"lonebuy":  canonical.TxActionOut,
		"lonecall": canonical.TxActionIgnore,
		"first":    canonical.TxActionIgnore,
		"second":   "",
		"named":    canonical.TxActionIgnore,
	} {
		if got[id] != want {
			t.Errorf("%s action = %q, want %q", id, got[id], want)
		}
	}
}
