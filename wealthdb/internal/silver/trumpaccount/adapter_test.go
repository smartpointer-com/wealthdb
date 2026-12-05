package trumpaccount

import (
	"context"
	"database/sql"
	_ "embed"
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/silvertest"
)

//go:embed testdata/silver_schema.sql
var silverSchemaSQL string

// Synthetic values only.
const (
	acct    = "000000000001"
	sibling = "000000000002"
	inst    = "00000000-0000-4000-8000-000000000001"
)

func newFixtureSilver(t *testing.T) (string, *sql.DB) {
	t.Helper()
	return silvertest.NewDB(t, silverSchemaSQL)
}

func openAdapter(t *testing.T, path string) silver.Connection {
	t.Helper()
	return silvertest.Open(t, &Adapter{}, path)
}

// seedRun writes one run of one account: its row with `cash` (none where
// cash is ""), its positions read, its value series headline `value` at
// `valuedAt` (none where value is ""), and the instrument.
func seedRun(t *testing.T, db *sql.DB, snap int64, cash, value string, valuedAt int64) {
	t.Helper()
	seedAccount(t, db, snap, acct, cash, value, valuedAt)
}

func seedAccount(t *testing.T, db *sql.DB, snap int64, account, cash, value string, valuedAt int64) {
	t.Helper()
	silvertest.Exec(t, db, `INSERT OR IGNORE INTO dump_runs (snapshot_at, silver_schema_version, run_dir)
                            VALUES (?, 1, 'run')`, snap)
	silvertest.Exec(t, db, `
        INSERT INTO accounts (snapshot_at, account_external_id, brokerage_account_type,
                              account_type, state, nickname, portfolio_cash, positions_read, payload)
             VALUES (?, ?, 'plan_530a_trump', 'cash', 'active', 'Synthetic Child', NULLIF(?, ''), 1, '{}')`,
		snap, account, cash)
	silvertest.Exec(t, db, `
        INSERT OR IGNORE INTO instruments (instrument_external_id, symbol, name, instrument_type,
                                           first_seen_at, last_seen_at, payload)
             VALUES (?, 'SPYM', 'Example S&P 500 ETF', 'etp', ?, ?, '{}')`, inst, snap, snap)
	if value != "" {
		silvertest.Exec(t, db, `
            INSERT INTO account_values (snapshot_at, account_external_id, valued_at, value, currency)
                 VALUES (?, ?, ?, ?, 'USD');`, snap, account, valuedAt, value)
	}
}

// seedBar sets the run's last bar: the series' last point before it
// opened.
func seedBar(t *testing.T, db *sql.DB, snap, at int64, value string) {
	t.Helper()
	silvertest.Exec(t, db, `UPDATE account_values SET last_bar_at = ?, last_bar_value = ?
                             WHERE snapshot_at = ? AND account_external_id = ?`, at, value, snap, acct)
}

// seedPosition writes a position whose cost basis, where there is one, is
// stated for the quantity held.
func seedPosition(t *testing.T, db *sql.DB, snap int64, instrument, qty, basis string) {
	t.Helper()
	seedHolding(t, db, snap, acct, instrument, qty, basis)
}

func seedHolding(t *testing.T, db *sql.DB, snap int64, account, instrument, qty, basis string) {
	t.Helper()
	silvertest.Exec(t, db, `
        INSERT INTO positions (snapshot_at, account_external_id, instrument_external_id, symbol,
                               quantity, average_buy_price, clearing_cost_basis,
                               clearing_running_quantity, payload)
             VALUES (?, ?, ?, 'SPYM', ?, '100.0000', NULLIF(?, ''), ?, '{}');`,
		snap, account, instrument, qty, basis, qty)
}

func dec(t *testing.T, s string) canonical.Decimal {
	t.Helper()
	d, err := canonical.NewDecimalFromString(s)
	if err != nil {
		t.Fatal(err)
	}
	return d
}

func assertDec(t *testing.T, what string, got *canonical.Decimal, want string) {
	t.Helper()
	switch {
	case want == "" && got != nil:
		t.Errorf("%s = %s, want none", what, got)
	case want != "" && got == nil:
		t.Errorf("%s = none, want %s", what, want)
	case want != "" && !got.Equal(dec(t, want)):
		t.Errorf("%s = %s, want %s", what, got, want)
	}
}

func TestStatusEmpty(t *testing.T) {
	silvertest.AssertEmptyStatus(t, &Adapter{}, silverSchemaSQL)
}

// TestSnapshotsMapTheAccount covers the account (a brokerage account in
// the 530a wrapper, automated, the nickname apart from the display
// name), the instrument (an ETF of public equity in USD), the position
// valued at the account's value less its cash with its stated cost, and
// the cash.
func TestSnapshotsMapTheAccount(t *testing.T) {
	path, db := newFixtureSilver(t)
	seedRun(t, db, 1000, "5.0000", "205.00", 990)
	seedPosition(t, db, 1000, inst, "2.00000000", "190.00")

	b := silvertest.Merged(t, openAdapter(t, path), silvertest.WindowSince0(t, openAdapter(t, path)))
	if len(b.Accounts) != 1 {
		t.Fatalf("accounts = %d, want 1", len(b.Accounts))
	}
	a := b.Accounts[0]
	if a.AccountKind != canonical.AccountKindBrokerage || *a.TaxWrapper != canonical.TaxWrapper530A ||
		*a.ManagementStyle != canonical.ManagementStyleAutomated || *a.BaseCurrency != "USD" {
		t.Errorf("account = %+v", a)
	}
	if *a.DisplayName != "Trump Account" || *a.Nickname != "Synthetic Child" ||
		*a.AccountCategory != "plan_530a_trump" {
		t.Errorf("account names = %q %q %q", *a.DisplayName, *a.Nickname, *a.AccountCategory)
	}

	if len(b.Instruments) != 1 {
		t.Fatalf("instruments = %d, want 1", len(b.Instruments))
	}
	i := b.Instruments[0]
	if i.AssetClass != canonical.AssetClassPublicEquity || i.Vehicle != canonical.VehicleETF ||
		*i.Symbol != "SPYM" || *i.Currency != "USD" {
		t.Errorf("instrument = %+v", i)
	}

	if len(b.Positions) != 1 {
		t.Fatalf("positions = %d, want 1", len(b.Positions))
	}
	p := b.Positions[0]
	assertDec(t, "quantity", p.Quantity, "2")
	assertDec(t, "market value", p.MarketValue, "200.00")
	assertDec(t, "book value", p.BookValue, "190.00")
	if p.Basis != statedBasis || p.ValuedAt != 990 || p.Currency != "USD" ||
		p.AssetClass != canonical.AssetClassPublicEquity || p.Vehicle != canonical.VehicleETF {
		t.Errorf("position = %+v", p)
	}

	if len(b.CashBalances) != 1 || !b.CashBalances[0].Amount.Equal(dec(t, "5")) ||
		b.CashBalances[0].BalanceKind != canonical.BalanceKindCurrent {
		t.Errorf("cash = %+v", b.CashBalances)
	}
}

// A position without a stated cost basis costs its quantity at the
// average buy price.
func TestBookValueFallsBackToTheAveragePrice(t *testing.T) {
	path, db := newFixtureSilver(t)
	seedRun(t, db, 1000, "0", "300", 1000)
	seedPosition(t, db, 1000, inst, "2.5", "")
	b := silvertest.Merged(t, openAdapter(t, path), silvertest.WindowSince0(t, openAdapter(t, path)))
	assertDec(t, "book value", b.Positions[0].BookValue, "250")
	if b.Positions[0].Basis != derivedBasis {
		t.Errorf("basis = %+v, want derived", b.Positions[0].Basis)
	}
}

// TestTheMarkOfARun covers which runs are valued, and how. A run's
// positions and its cash are emitted together or not at all.
func TestTheMarkOfARun(t *testing.T) {
	const other = "00000000-0000-4000-8000-000000000002"
	cases := []struct {
		name      string
		cash      string
		value     string
		valuedAt  int64
		positions [][2]string // instrument, quantity
		emitted   bool
		want      []string // market value per position
		valued    int64
	}{
		{"one held: value less cash", "5", "105", 900, [][2]string{{inst, "1"}}, true, []string{"100"}, 900},
		{"a mark after the run is the run's own", "0", "105", 1005, [][2]string{{inst, "1"}}, true, []string{"105"}, 0},
		{"one held beside a closed one", "0", "50", 900, [][2]string{{inst, "1"}, {other, "0"}}, true, []string{"50", "0"}, 900},
		{"none held: all worth zero", "0", "", 0, [][2]string{{inst, "0"}}, true, []string{"0"}, 0},
		{"no position: the cash alone", "5", "", 0, nil, true, nil, 0},
		{"no value read: left out", "0", "", 0, [][2]string{{inst, "1"}}, false, nil, 0},
		{"no cash read: left out", "", "100", 900, [][2]string{{inst, "1"}}, false, nil, 0},
		{"no cash read, none held: left out", "", "", 0, nil, false, nil, 0},
		{"two held: left out", "0", "100", 900, [][2]string{{inst, "1"}, {other, "1"}}, false, nil, 0},
		{"value below cash: left out", "10", "5", 900, [][2]string{{inst, "1"}}, false, nil, 0},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			path, db := newFixtureSilver(t)
			seedRun(t, db, 1000, tc.cash, tc.value, tc.valuedAt)
			for _, p := range tc.positions {
				seedPosition(t, db, 1000, p[0], p[1], "")
			}
			b := silvertest.Merged(t, openAdapter(t, path), silvertest.WindowSince0(t, openAdapter(t, path)))
			if len(b.Accounts) != 1 {
				t.Errorf("accounts = %d, want 1 whatever the holdings", len(b.Accounts))
			}
			if !tc.emitted {
				if len(b.Positions) != 0 || len(b.CashBalances) != 0 {
					t.Errorf("positions %d, cash %d, want neither", len(b.Positions), len(b.CashBalances))
				}
				return
			}
			if len(b.CashBalances) != 1 || !b.CashBalances[0].Amount.Equal(dec(t, tc.cash)) {
				t.Errorf("cash = %+v, want %s", b.CashBalances, tc.cash)
			}
			if len(b.Positions) != len(tc.want) {
				t.Fatalf("positions = %d, want %d", len(b.Positions), len(tc.want))
			}
			for i, p := range b.Positions {
				assertDec(t, p.PositionKey+" market value", p.MarketValue, tc.want[i])
			}
			if len(b.Positions) > 0 && b.Positions[0].ValuedAt != tc.valued {
				t.Errorf("valued at %d, want %d", b.Positions[0].ValuedAt, tc.valued)
			}
		})
	}
}

// TestTheMarkIsTheLastBar covers the choice between the series' last bar
// before the run and the headline read in it: the bar holds unless the
// account moved after it, up to the read.
func TestTheMarkIsTheLastBar(t *testing.T) {
	const snap, read, bar = 1000, 1003, 900
	moves := map[string]string{
		"fill": `INSERT INTO executions (execution_external_id, order_external_id, account_external_id,
                                         executed_at, snapshot_at, payload)
                      VALUES ('x', 'o', ?, ?, 1000, '{}')`,
		"transfer": `INSERT INTO transfers (transfer_external_id, account_external_id, state,
                                            completed_at, snapshot_at, payload)
                          VALUES ('t', ?, 'completed', ?, 1000, '{}')`,
		"dividend": `INSERT INTO dividends (dividend_external_id, account_external_id, state, amount,
                                            paid_at, snapshot_at, payload)
                          VALUES ('d', ?, 'paid', '1', ?, 1000, '{}')`,
	}
	cases := []struct {
		name    string
		noBar   bool
		move    string
		account string
		at      int64
		want    string
		valued  int64
	}{
		{"the account stood still: the bar", false, "", "", 0, "95", bar},
		{"no bar: the headline", true, "", "", 0, "100", 0},
		{"a fill after the bar: the headline", false, "fill", acct, 950, "100", 0},
		{"a transfer at the read: the headline", false, "transfer", acct, read, "100", 0},
		{"a dividend after the bar: the headline", false, "dividend", acct, 950, "100", 0},
		{"a move at the bar: the bar", false, "fill", acct, bar, "95", bar},
		{"a move after the read: the bar", false, "transfer", acct, read + 1, "95", bar},
		{"another account's move: the bar", false, "fill", sibling, 950, "95", bar},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			path, db := newFixtureSilver(t)
			seedRun(t, db, snap, "5", "105", read)
			if !tc.noBar {
				seedBar(t, db, snap, bar, "100")
			}
			seedPosition(t, db, snap, inst, "1", "")
			if tc.move != "" {
				silvertest.Exec(t, db, moves[tc.move], tc.account, tc.at)
			}
			b := silvertest.Merged(t, openAdapter(t, path), silvertest.WindowSince0(t, openAdapter(t, path)))
			if len(b.Positions) != 1 {
				t.Fatalf("positions = %d, want 1", len(b.Positions))
			}
			assertDec(t, "market value", b.Positions[0].MarketValue, tc.want)
			if b.Positions[0].ValuedAt != tc.valued {
				t.Errorf("valued at %d, want %d", b.Positions[0].ValuedAt, tc.valued)
			}
		})
	}
}

func TestAccountMovesBetween(t *testing.T) {
	moves := accountMoves{acct: {100, 200, 300}}
	for _, tc := range []struct {
		from, to int64
		want     bool
	}{
		{0, 99, false},
		{0, 100, true},
		{100, 199, false},
		{100, 200, true},
		{150, 250, true},
		{300, 400, false},
		{250, 260, false},
	} {
		if got := moves.between(acct, tc.from, tc.to); got != tc.want {
			t.Errorf("between(%d, %d) = %v, want %v", tc.from, tc.to, got, tc.want)
		}
	}
	if moves.between(sibling, 0, 400) {
		t.Error("an account with no moves moved")
	}
}

// TestHoldingsNeedThePositionsRead covers a run of two accounts, one of
// whose positions were not read: that account emits no holdings, and
// gold carries its last ones, while the other's are emitted.
func TestHoldingsNeedThePositionsRead(t *testing.T) {
	path, db := newFixtureSilver(t)
	seedAccount(t, db, 1000, acct, "5", "105", 900)
	seedHolding(t, db, 1000, acct, inst, "1", "")
	seedAccount(t, db, 1000, sibling, "1", "51", 900)
	silvertest.Exec(t, db, `UPDATE accounts SET positions_read = 0 WHERE account_external_id = ?`, sibling)
	b := silvertest.Merged(t, openAdapter(t, path), silvertest.WindowSince0(t, openAdapter(t, path)))
	if len(b.Accounts) != 2 {
		t.Errorf("accounts = %d, want 2", len(b.Accounts))
	}
	if len(b.Positions) != 1 || b.Positions[0].AccountExternalID != acct {
		t.Errorf("positions = %+v, want the one of the account read", b.Positions)
	}
	if len(b.CashBalances) != 1 || b.CashBalances[0].AccountExternalID != acct {
		t.Errorf("cash = %+v, want the one of the account read", b.CashBalances)
	}
}

func TestBookValue(t *testing.T) {
	d := func(s string) *canonical.Decimal {
		if s == "" {
			return nil
		}
		v := dec(t, s)
		return &v
	}
	for _, tc := range []struct {
		name                           string
		qty, basis, basisQty, avgPrice string
		want                           string
		stamp                          canonical.Basis
	}{
		{"the basis for the quantity held", "2", "190", "2", "100", "190", statedBasis},
		{"a basis for another quantity", "3", "190", "2", "100", "300", derivedBasis},
		{"a basis for no stated quantity", "2", "190", "", "100", "200", derivedBasis},
		{"no basis", "2.5", "", "", "100", "250", derivedBasis},
		{"neither", "2", "", "", "", "", canonical.Basis{}},
	} {
		book, stamp := bookValue(d(tc.qty), d(tc.basis), d(tc.basisQty), d(tc.avgPrice))
		assertDec(t, tc.name, book, tc.want)
		if stamp != tc.stamp {
			t.Errorf("%s: basis %+v, want %+v", tc.name, stamp, tc.stamp)
		}
	}
}

// An instrument a position names that no instrument listing read is
// emitted with its symbol, so the position's reference holds.
func TestAnUnlistedInstrumentIsEmitted(t *testing.T) {
	const other = "00000000-0000-4000-8000-000000000002"
	path, db := newFixtureSilver(t)
	seedRun(t, db, 1000, "0", "100", 900)
	seedPosition(t, db, 1000, other, "1", "")
	b := silvertest.Merged(t, openAdapter(t, path), silvertest.WindowSince0(t, openAdapter(t, path)))
	byID := map[string]canonical.InstrumentChange{}
	for _, i := range b.Instruments {
		byID[i.InstrumentExternalID] = i
	}
	i, ok := byID[other]
	if !ok {
		t.Fatalf("instruments = %+v, want the unlisted one", b.Instruments)
	}
	if *i.Symbol != "SPYM" || *i.Currency != "USD" || i.AssetClass != canonical.AssetClassOther ||
		i.FirstSeenAt != 1000 || i.Name != nil {
		t.Errorf("unlisted instrument = %+v", i)
	}
}

func TestTaxonomy(t *testing.T) {
	for _, tc := range []struct {
		kind, name string
		class      canonical.AssetClass
		vehicle    canonical.Vehicle
	}{
		{"etp", "Example S&P 500 ETF", canonical.AssetClassPublicEquity, canonical.VehicleETF},
		{"stock", "Example Inc", canonical.AssetClassPublicEquity, canonical.VehicleStock},
		{"adr", "Example ADR", canonical.AssetClassPublicEquity, canonical.VehicleStock},
		{"warrant", "Example Warrant", canonical.AssetClassOther, canonical.VehicleOther},
	} {
		class, vehicle := taxonomyFor(tc.kind, tc.name)
		if class != tc.class || vehicle != tc.vehicle || !canonical.ValidTaxonomyPair(class, vehicle) {
			t.Errorf("taxonomyFor(%q) = %s/%s, want %s/%s", tc.kind, class, vehicle, tc.class, tc.vehicle)
		}
	}
	if taxWrapperFor("individual") != canonical.TaxWrapperOther {
		t.Error("another account type falls through to other")
	}
}

func seedLedger(t *testing.T, db *sql.DB) {
	t.Helper()
	silvertest.Exec(t, db, `
        INSERT INTO dump_runs (snapshot_at, silver_schema_version, run_dir) VALUES (5000, 1, 'run');
        INSERT INTO orders (order_external_id, account_external_id, instrument_external_id, side, state,
                            cumulative_quantity, average_price, executed_notional, fees, currency,
                            created_at, last_transaction_at, snapshot_at, payload) VALUES
            ('buy', '`+acct+`', '`+inst+`', 'buy', 'filled', '1.5', '100', '150.00', '0', 'USD', 1100, 1200, 5000, '{}'),
            ('sell', '`+acct+`', '`+inst+`', 'sell', 'filled', '0.5', '110', '55.00', '0.02', 'USD', 1300, 1400, 5000, '{}'),
            ('queued', '`+acct+`', '`+inst+`', 'buy', 'queued', '0', NULL, NULL, '0', 'USD', 1500, NULL, 5000, '{}'),
            ('odd', '`+acct+`', '`+inst+`', 'swap', 'filled', '1', '100', '100.00', '0', 'USD', 1600, 1600, 5000, '{}'),
            ('part', '`+acct+`', '`+inst+`', 'buy', 'cancelled', '0.25', '100', '25.00', '0', 'USD', 1700, 1710, 5000, '{}'),
            ('bare', '`+acct+`', '`+inst+`', 'buy', 'filled', '1', NULL, NULL, NULL, 'USD', 1800, 1810, 5000, '{}');
        INSERT INTO transfers (transfer_external_id, account_external_id, transfer_type, direction, flow,
                               state, amount, net_amount, currency, created_at, completed_at,
                               contribution_direction, tax_year, snapshot_at, payload) VALUES
            ('dep', '`+acct+`', 'originated_ach', 'pull', 'in', 'completed', '150.00', '150.00', 'USD', 900, 1000, 'CONTRIBUTION', 2026, 5000, '{}'),
            ('wd', '`+acct+`', 'originated_ach', 'push', 'out', 'completed', '-20.00', '-20.00', 'USD', 2000, 2100, NULL, NULL, 5000, '{}'),
            ('pend', '`+acct+`', 'originated_ach', 'pull', 'in', 'pending', '50.00', '50.00', 'USD', 3000, NULL, 'CONTRIBUTION', 2026, 5000, '{}'),
            ('unk', '`+acct+`', 'journal', 'sideways', NULL, 'completed', '7.00', '7.00', 'USD', 2200, 2300, NULL, NULL, 5000, '{}'),
            ('own', '`+acct+`', 'internal', 'push', 'out', 'completed', '-10.00', '-10.00', 'USD', 2350, 2400, NULL, NULL, 5000, '{}'),
            ('own', '`+sibling+`', 'internal', 'push', 'in', 'completed', '10.00', '10.00', 'USD', 2350, 2400, NULL, NULL, 5000, '{}');
        INSERT INTO dividends (dividend_external_id, account_external_id, instrument_external_id, state,
                               amount, withholding, payable_date, paid_at, snapshot_at, payload) VALUES
            ('div', '`+acct+`', '`+inst+`', 'reinvested', '1.20', '0.20', '1970-01-01', 2500, 5000, '{}'),
            ('div2', '`+acct+`', '`+inst+`', 'paid', '0.80', NULL, '1970-01-02', NULL, 5000, '{}'),
            ('divp', '`+acct+`', '`+inst+`', 'pending', '0.50', NULL, '1970-01-03', NULL, 5000, '{}');`)
}

// TestTransactionsMapTheLedger covers the signs and quantities of a buy
// and a sale with its fee, an order that filled nothing, an order of
// another side, a cancelled order that filled in part, a fill that states
// no amount, the deposit with its contribution year, a withdrawal, a
// pending transfer, a transfer of no direction, a transfer between two
// accounts, and the dividends: reinvested with tax withheld, paid with no
// payment instant (booked on its payable date), and pending.
func TestTransactionsMapTheLedger(t *testing.T) {
	path, db := newFixtureSilver(t)
	seedLedger(t, db)
	conn := openAdapter(t, path)
	txs := silvertest.Transactions(t, conn, silvertest.WindowSince0(t, conn))
	byID := map[string]canonical.TransactionChange{}
	for _, tx := range txs {
		byID[tx.TransactionExternalID] = tx
	}
	if len(byID) != 12 {
		t.Fatalf("transactions = %d, want 12", len(byID))
	}
	for _, skipped := range []string{"queued", "pend", "divp"} {
		if _, ok := byID[skipped]; ok {
			t.Errorf("%s moved no money and is emitted", skipped)
		}
	}
	for _, tc := range []struct {
		id, account     string
		kind            canonical.TxKind
		at              int64
		qty, gross, net string
		description     string
	}{
		{"buy", acct, canonical.TxKindBuy, 1200, "1.5", "-150.00", "-150.00", ""},
		{"sell", acct, canonical.TxKindSell, 1400, "-0.5", "55.00", "54.98", ""},
		{"odd", acct, canonical.TxKindOther, 1600, "1", "", "", ""},
		{"part", acct, canonical.TxKindBuy, 1710, "0.25", "-25.00", "-25.00", ""},
		{"bare", acct, canonical.TxKindBuy, 1810, "1", "", "", ""},
		{"dep", acct, canonical.TxKindDeposit, 1000, "", "150.00", "150.00", "Contribution for tax year 2026"},
		{"wd", acct, canonical.TxKindWithdrawal, 2100, "", "-20.00", "-20.00", ""},
		{"unk", acct, canonical.TxKindOther, 2300, "", "7.00", "7.00", ""},
		{"own:" + acct, acct, canonical.TxKindWithdrawal, 2400, "", "-10.00", "-10.00", ""},
		{"own:" + sibling, sibling, canonical.TxKindDeposit, 2400, "", "10.00", "10.00", ""},
		{"div", acct, canonical.TxKindDividend, 2500, "", "1.20", "1.00", ""},
		{"div2", acct, canonical.TxKindDividend, 86400, "", "0.80", "0.80", ""},
	} {
		tx, ok := byID[tc.id]
		if !ok {
			t.Errorf("%s: not emitted", tc.id)
			continue
		}
		if tx.AccountExternalID != tc.account || tx.Kind != tc.kind || tx.OccurredAt != tc.at || tx.Currency != "USD" {
			t.Errorf("%s: %s %s at %d %s, want %s at %d USD", tc.id, tx.AccountExternalID, tx.Kind,
				tx.OccurredAt, tx.Currency, tc.kind, tc.at)
		}
		assertDec(t, tc.id+" quantity", tx.Quantity, tc.qty)
		assertDec(t, tc.id+" gross", tx.GrossAmount, tc.gross)
		assertDec(t, tc.id+" net", tx.NetAmount, tc.net)
		got := ""
		if tx.Description != nil {
			got = *tx.Description
		}
		if got != tc.description {
			t.Errorf("%s: description %q, want %q", tc.id, got, tc.description)
		}
	}
	if *byID["dep"].ProviderCategory != "originated_ach" {
		t.Errorf("provider category = %q", *byID["dep"].ProviderCategory)
	}
}

// The source is observed through its latest run, its ledger spans the
// rows that book a transaction, and an idle reload has nothing to emit.
func TestStatusFollowsTheLatestRun(t *testing.T) {
	path, db := newFixtureSilver(t)
	seedRun(t, db, 1000, "0", "100", 1000)
	seedRun(t, db, 2000, "0", "100", 2000)
	seedLedger(t, db)
	conn := openAdapter(t, path)
	s, err := conn.Status(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if s.ObservedSnapshotsThrough != 5000 || s.ObservedTransactionsThrough != 5000 {
		t.Errorf("observed %d %d, want the latest run", s.ObservedSnapshotsThrough, s.ObservedTransactionsThrough)
	}
	if s.OldestTransactionAt != 1000 || s.LatestTransactionAt != 86400 {
		t.Errorf("ledger %d to %d, want the deposit to the paid dividend", s.OldestTransactionAt, s.LatestTransactionAt)
	}
	w, err := conn.ChangeWindow(context.Background(), 5000)
	if err != nil {
		t.Fatal(err)
	}
	if w.HasChanges {
		t.Errorf("an idle reload has changes: %+v", w)
	}
}
