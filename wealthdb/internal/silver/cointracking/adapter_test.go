package cointracking

import (
	"context"
	"database/sql"
	_ "embed"
	"encoding/json"
	"maps"
	"path/filepath"
	"reflect"
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/silvertest"
)

//go:embed testdata/silver_schema.sql
var silverSchemaSQL string

// newFixtureSilver creates a temp DuckDB silver, runs `seed` against
// it, then CLOSES it — cointracking's adapter opens DuckDB
// read-only, and DuckDB won't grant a read-only handle while a
// read-write one is still open on the same file. Returns the path.
func newFixtureSilver(t *testing.T, seed string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "cointracking.duckdb")
	db, err := sql.Open("duckdb", path)
	if err != nil {
		t.Fatalf("open: %v", err)
	}
	if _, err := db.Exec(silverSchemaSQL); err != nil {
		db.Close()
		t.Fatalf("schema: %v", err)
	}
	if seed != "" {
		if _, err := db.Exec(seed); err != nil {
			db.Close()
			t.Fatalf("seed: %v", err)
		}
	}
	if err := db.Close(); err != nil {
		t.Fatalf("close seed db: %v", err)
	}
	return path
}

func openAdapter(t *testing.T, path string) silver.Connection {
	t.Helper()
	return silvertest.Open(t, &Adapter{}, path)
}

func TestStatusEmpty(t *testing.T) {
	path := newFixtureSilver(t, "")
	conn := openAdapter(t, path)
	s, err := conn.Status(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	want := canonical.UnknownStatus()
	if s != want {
		t.Errorf("Status = %+v, want %+v", s, want)
	}
}

// TestSnapshotsCryptoPositionAndFiatCash covers the cointracking
// projection: a crypto holding becomes a PositionChange valued at
// quantity × portfolio_prices.price in the portfolio's quote
// currency; a fiat holding (USD) becomes a CashBalanceChange, not
// a position; accounts are account_kind=crypto / self_directed /
// taxable_personal.
func TestSnapshotsCryptoPositionAndFiatCash(t *testing.T) {
	path := newFixtureSilver(t, `
        INSERT INTO dump_runs VALUES (1000, 2, '/x/1', NULL);
        INSERT INTO portfolios VALUES ('cu1', 1, 'aaa', 1000, NULL);
        INSERT INTO wallets VALUES ('cu1', 'cu1:Kraken', 'Kraken', 1000, NULL);
        INSERT INTO transactions VALUES
            ('tx1', 'cu1', 'cu1:Kraken', 1000, TIMESTAMP '2024-01-01 00:00:00',
             'Trade', 2.0, 'BTC', 60000.0, 'USD', NULL, NULL, NULL, NULL, NULL);
        INSERT INTO positions_daily VALUES
            (DATE '2024-01-01', 'cu1', 'cu1:Kraken', 'BTC', 2.0, 1000),
            (DATE '2024-01-01', 'cu1', 'cu1:Kraken', 'USD', 500.0, 1000);
        INSERT INTO portfolio_prices VALUES
            (DATE '2024-01-01', 'cu1', 'BTC', 'USD', 30000.0, 1000);
    `)
	conn := openAdapter(t, path)
	w, err := conn.ChangeWindow(context.Background(), -1)
	if err != nil {
		t.Fatal(err)
	}
	if !w.HasChanges {
		t.Fatal("ChangeWindow.HasChanges = false, want true")
	}

	// Drain to the snapshot batch carrying the 2024-01-01 holdings.
	var crypto canonical.PositionChange
	var cash canonical.CashBalanceChange
	var btcInst, usdInst canonical.InstrumentChange
	var nPos, nCash int
	for _, batch := range silvertest.Snapshots(t, conn, w) {
		for _, p := range batch.Positions {
			nPos++
			crypto = p
		}
		for _, c := range batch.CashBalances {
			nCash++
			cash = c
		}
		for _, ins := range batch.Instruments {
			switch ins.InstrumentExternalID {
			case "BTC":
				btcInst = ins
			case "USD":
				usdInst = ins
			}
		}
	}

	// InstrumentChange carries the same 2-D pair as the position.
	if btcInst.AssetClass != canonical.AssetClassCrypto {
		t.Errorf("instrument asset_class = %q, want crypto", btcInst.AssetClass)
	}
	if btcInst.Vehicle != canonical.VehiclePhysical {
		t.Errorf("instrument vehicle = %q, want physical", btcInst.Vehicle)
	}

	// A fiat ticker's instrument is money, as its balance is.
	if usdInst.AssetClass != canonical.AssetClassCash || usdInst.Vehicle != canonical.VehicleDemandDeposit {
		t.Errorf("USD instrument = (%q, %q), want (cash, demand_deposit)", usdInst.AssetClass, usdInst.Vehicle)
	}
	if !canonical.ValidTaxonomyPair(usdInst.AssetClass, usdInst.Vehicle) {
		t.Errorf("(%q, %q) is not a valid taxonomy pair", usdInst.AssetClass, usdInst.Vehicle)
	}

	if nPos != 1 {
		t.Fatalf("positions = %d, want 1 (BTC; USD is cash)", nPos)
	}
	if crypto.PositionKey != "BTC" {
		t.Errorf("position key = %q, want BTC", crypto.PositionKey)
	}
	// 2-D taxonomy: every cointracking holding is crypto exposure
	// held directly in a wallet → crypto × physical.
	if crypto.AssetClass != canonical.AssetClassCrypto {
		t.Errorf("asset_class = %q, want crypto", crypto.AssetClass)
	}
	if crypto.Vehicle != canonical.VehiclePhysical {
		t.Errorf("vehicle = %q, want physical", crypto.Vehicle)
	}
	if !canonical.ValidTaxonomyPair(crypto.AssetClass, crypto.Vehicle) {
		t.Errorf("(%q, %q) is not a valid taxonomy pair",
			crypto.AssetClass, crypto.Vehicle)
	}
	if crypto.Currency != "USD" {
		t.Errorf("currency = %q, want USD", crypto.Currency)
	}
	if crypto.Quantity == nil || crypto.Quantity.String() != "2" {
		t.Errorf("quantity = %v, want 2", crypto.Quantity)
	}
	// market_value = 2 × 30000 = 60000.
	if crypto.MarketValue == nil || crypto.MarketValue.String() != "60000" {
		t.Errorf("market_value = %v, want 60000", crypto.MarketValue)
	}

	if nCash != 1 {
		t.Fatalf("cash_balances = %d, want 1 (the USD holding)", nCash)
	}
	if cash.Currency != "USD" || cash.Amount.String() != "500" {
		t.Errorf("cash = %s %s, want USD 500", cash.Currency, cash.Amount.String())
	}

	// Account taxonomy is on the latest batch's Accounts. Re-open to
	// read the dimension records (they ride the latest batch).
	conn2 := openAdapter(t, path)
	w2, _ := conn2.ChangeWindow(context.Background(), -1)
	var acct canonical.AccountChange
	var nAcct int
	for _, batch := range silvertest.Snapshots(t, conn2, w2) {
		for _, a := range batch.Accounts {
			nAcct++
			acct = a
		}
	}
	if nAcct != 1 {
		t.Fatalf("accounts = %d, want 1", nAcct)
	}
	if acct.AccountKind != canonical.AccountKindCrypto {
		t.Errorf("account_kind = %q, want crypto", acct.AccountKind)
	}
	if acct.ManagementStyle == nil || *acct.ManagementStyle != canonical.ManagementStyleSelfDirected {
		t.Errorf("management_style = %v, want self_directed", acct.ManagementStyle)
	}
	if acct.TaxWrapper == nil || *acct.TaxWrapper != canonical.TaxWrapperTaxablePersonal {
		t.Errorf("tax_wrapper = %v, want taxable_personal", acct.TaxWrapper)
	}
}

// A row states what it does to the lots, which the kind alone cannot
// tell: a deposit from an airdrop, or a trade whose fee is in a third
// currency. Such a fee goes on the row that buys, never on the sell leg
// of a trade split in two, and rides the payload with the type, the
// comment and the trade's currencies.
func TestTransactionsStateTheLotAction(t *testing.T) {
	path := newFixtureSilver(t, `
        INSERT INTO dump_runs VALUES (1000, 2, '/x/1', NULL);
        INSERT INTO portfolios VALUES ('cu1', 1, 'aaa', 1000, NULL);
        INSERT INTO wallets VALUES ('cu1', 'cu1:Kraken', 'Kraken', 1000, NULL);
        INSERT INTO transactions (transaction_external_id, portfolio_external_id, wallet_external_id, snapshot_at,
                                  occurred_at, type, buy_amount, buy_currency, sell_amount, sell_currency,
                                  fee_amount, fee_currency, comment) VALUES
            ('t1', 'cu1', 'cu1:Kraken', 1000, TIMESTAMP '2024-01-01 10:00:00', 'Trade',
             2.0, 'BTC', 60000.0, 'USD', 0.01, 'BNB', NULL),
            ('t2', 'cu1', 'cu1:Kraken', 1000, TIMESTAMP '2024-01-02 10:00:00', 'Airdrop',
             5.0, 'ETH', NULL, NULL, 0, NULL, 'promo'),
            ('t3', 'cu1', 'cu1:Kraken', 1000, TIMESTAMP '2024-01-03 10:00:00', 'Trade',
             10.0, 'ETH', 0.5, 'BTC', 0.02, 'BNB', NULL),
            ('t4', 'cu1', 'cu1:Kraken', 1000, TIMESTAMP '2024-01-04 10:00:00', 'Trade',
             1.0, 'BTC', 30000.0, 'USD', 5.0, 'usd', NULL);
        INSERT INTO portfolio_prices VALUES (DATE '2024-01-01', 'cu1', 'BTC', 'USD', 30000.0, 1000);
    `)
	conn := openAdapter(t, path)
	w, err := conn.ChangeWindow(context.Background(), -1)
	if err != nil {
		t.Fatal(err)
	}
	stream, err := conn.Transactions(context.Background(), w)
	if err != nil {
		t.Fatal(err)
	}
	defer stream.Close()
	payloads := map[string]map[string]any{}
	actions := map[string]canonical.TxAction{}
	for {
		batch, more, err := stream.Next(context.Background())
		if err != nil {
			t.Fatal(err)
		}
		for _, tx := range batch.Transactions {
			var m map[string]any
			if err := json.Unmarshal(tx.Payload, &m); err != nil {
				t.Fatalf("%s payload %q: %v", tx.TransactionExternalID, tx.Payload, err)
			}
			payloads[tx.TransactionExternalID] = m
			actions[tx.TransactionExternalID] = tx.Action
		}
		if !more {
			break
		}
	}
	trade, drop := payloads["t1"], payloads["t2"]
	if trade["type"] != "Trade" || trade["fee_currency"] != "BNB" || trade["fee_amount"] != 0.01 ||
		trade["buy_currency"] != "BTC" || trade["sell_currency"] != "USD" {
		t.Errorf("trade payload %v", trade)
	}
	if drop["type"] != "Airdrop" || drop["comment"] != "promo" {
		t.Errorf("airdrop payload %v", drop)
	}
	if _, ok := drop["fee_amount"]; ok {
		t.Errorf("a zero fee is left out: %v", drop)
	}
	want := map[string]canonical.TxAction{
		"t1": canonical.TxActionThirdCurrencyFee, "t2": canonical.TxActionIncome,
		"t3:s": "", "t3:b": canonical.TxActionThirdCurrencyFee, "t4": "",
	}
	if !maps.Equal(actions, want) {
		t.Errorf("actions %v, want %v", actions, want)
	}
}

// TestEveryBatchCoversTheWalletsSeenByThen checks that each batch states
// every wallet with a balance on or before its day as whole, so gold ends
// a balance at the first batch that leaves it out: a fiat balance spent
// to zero, a wallet emptied into another, and the only wallet emptied.
// A wallet first seen later is not covered before its first day.
func TestEveryBatchCoversTheWalletsSeenByThen(t *testing.T) {
	const day1, day2 = 1704067200, 1704153600 // 2024-01-01, 2024-01-02
	type held struct {
		positions, cash []string // wallet/ticker
		covers          []string
	}
	cases := []struct {
		name, balances string
		want           map[int64]held
	}{{
		name: "fiat spent to zero",
		balances: `
            (DATE '2024-01-01', 'cu1', 'cu1:A', 'USD', 500.0, 1000),
            (DATE '2024-01-02', 'cu1', 'cu1:A', 'USD', 0.0, 1000),
            (DATE '2024-01-02', 'cu1', 'cu1:A', 'BTC', 0.01, 1000)`,
		want: map[int64]held{
			day1: {cash: []string{"cu1:A/USD"}, covers: []string{"cu1:A"}},
			day2: {positions: []string{"cu1:A/BTC"}, covers: []string{"cu1:A"}},
		},
	}, {
		name: "wallet emptied into another",
		balances: `
            (DATE '2024-01-01', 'cu1', 'cu1:A', 'BTC', 1.0, 1000),
            (DATE '2024-01-02', 'cu1', 'cu1:A', 'BTC', 0.0, 1000),
            (DATE '2024-01-02', 'cu1', 'cu1:B', 'BTC', 1.0, 1000)`,
		want: map[int64]held{
			day1: {positions: []string{"cu1:A/BTC"}, covers: []string{"cu1:A"}},
			day2: {positions: []string{"cu1:B/BTC"}, covers: []string{"cu1:A", "cu1:B"}},
		},
	}, {
		name: "only wallet emptied",
		balances: `
            (DATE '2024-01-01', 'cu1', 'cu1:A', 'BTC', 1.0, 1000),
            (DATE '2024-01-02', 'cu1', 'cu1:A', 'BTC', 0.0, 1000)`,
		want: map[int64]held{
			day1: {positions: []string{"cu1:A/BTC"}, covers: []string{"cu1:A"}},
			day2: {covers: []string{"cu1:A"}},
		},
	}}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			path := newFixtureSilver(t, `
                INSERT INTO dump_runs VALUES (1000, 2, '/x/1', NULL);
                INSERT INTO portfolios VALUES ('cu1', 1, 'Book', 1000, NULL);
                INSERT INTO wallets VALUES
                    ('cu1', 'cu1:A', 'A', 1000, NULL), ('cu1', 'cu1:B', 'B', 1000, NULL);
                INSERT INTO positions_daily VALUES `+tc.balances+`;`)
			conn := openAdapter(t, path)
			w, err := conn.ChangeWindow(context.Background(), -1)
			if err != nil {
				t.Fatal(err)
			}
			got := map[int64]held{}
			for _, b := range silvertest.Snapshots(t, conn, w) {
				var h held
				var at int64
				for _, p := range b.Positions {
					at = p.SnapshotAt
					h.positions = append(h.positions, p.AccountExternalID+"/"+p.PositionKey)
				}
				for _, c := range b.CashBalances {
					at = c.SnapshotAt
					h.cash = append(h.cash, c.AccountExternalID+"/"+c.Currency)
				}
				for _, c := range b.Covers {
					at = c.SnapshotAt
					h.covers = append(h.covers, c.AccountExternalID)
				}
				got[at] = h
			}
			if !reflect.DeepEqual(got, tc.want) {
				t.Errorf("batches = %+v, want %+v", got, tc.want)
			}
		})
	}
}
