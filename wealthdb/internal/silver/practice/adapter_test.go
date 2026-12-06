package practice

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

// The two days the fixture states, and the run that read them.
var (
	day1 = silvertest.Day(2026, 3, 8)
	day2 = silvertest.Day(2026, 3, 9)
	run  = silvertest.Day(2026, 3, 10) + 9*3600
)

const noon = 43200

func newFixtureSilver(t *testing.T) (string, *sql.DB) {
	t.Helper()
	return silvertest.NewDB(t, silverSchemaSQL)
}

func openAdapter(t *testing.T, path string) silver.Connection {
	t.Helper()
	return silvertest.Open(t, &Adapter{}, path)
}

// seed fills a silver with the practice bank's shapes over two days: the
// two accounts in CHF, two funds, each day's balances and positions, one
// transaction of every type the bank writes, and one of a type it does
// not. Every figure is invented.
func seed(t *testing.T, db *sql.DB) {
	t.Helper()
	silvertest.Exec(t, db, `
        INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES (?1, 1, '/x/run');
        INSERT INTO accounts(account_id, name, type, currency, payload) VALUES
            ('practice-checking', 'Practice Checking Account', 'Checking', 'CHF', '{"type":"Checking"}'),
            ('practice-investment', 'Practice Investment Account', 'Investment', 'CHF', '{"type":"Investment"}');
        INSERT INTO securities(security_id, name, type, payload) VALUES
            ('PB-WORLD', 'Practice World Equity Fund', 'Equity fund', '{"type":"Equity fund"}'),
            ('PB-GOLD', 'Practice Gold Fund', 'Gold fund', '{"type":"Gold fund"}');
        INSERT INTO balances(snapshot_at, account_id, balance, payload) VALUES
            (?2, 'practice-checking', '5000.00', '{}'),
            (?2, 'practice-investment', '700.00', '{}'),
            (?3, 'practice-checking', '6399.50', '{}'),
            (?3, 'practice-investment', '506.25', '{}');
        INSERT INTO positions(snapshot_at, account_id, security_id, quantity, price, market_value, cost_basis, payload) VALUES
            (?2, 'practice-investment', 'PB-WORLD', '10', '100.00', '1000.00', '900.00', '{}'),
            (?2, 'practice-investment', 'PB-GOLD', '5', '60.00', '300.00', '310.00', '{}'),
            (?3, 'practice-investment', 'PB-WORLD', '12', '101.00', '1212.00', '1102.00', '{}'),
            (?3, 'practice-investment', 'PB-GOLD', '5', '61.00', '305.00', '310.00', '{}');
        INSERT INTO transactions(transaction_id, account_id, booked_at, sequence, type, description, payee, category, amount, security_id, quantity, price, payload) VALUES
            ('c:salary', 'practice-checking', ?3, 0, 'Deposit', 'Salary', 'Practice Employer', 'Salary', '4800.00', NULL, NULL, NULL, '{}'),
            ('c:rent', 'practice-checking', ?3, 1, 'Payment', 'Rent', 'Practice Homes', 'Rent', '-1850.00', NULL, NULL, NULL, '{}'),
            ('c:transfer', 'practice-checking', ?3, 2, 'Transfer', 'To investment account', NULL, NULL, '-1000.00', NULL, NULL, NULL, '{}'),
            ('c:interest', 'practice-checking', ?3, 3, 'Interest', 'Interest', 'Practice Bank', 'Interest', '1.50', NULL, NULL, NULL, '{}'),
            ('i:transfer', 'practice-investment', ?3, 0, 'Transfer', 'From checking account', NULL, NULL, '1000.00', NULL, NULL, NULL, '{}'),
            ('i:buy', 'practice-investment', ?3, 1, 'Buy', 'Buy Practice World Equity Fund', NULL, NULL, '-202.00', 'PB-WORLD', '2', '101.00', '{}'),
            ('i:dividend', 'practice-investment', ?3, 2, 'Dividend', 'Dividend Practice World Equity Fund', NULL, NULL, '8.25', 'PB-WORLD', NULL, NULL, '{}'),
            ('c:adjustment', 'practice-checking', ?2, 0, 'Adjustment', 'Correction', NULL, NULL, '-2.00', NULL, NULL, NULL, '{"type":"Adjustment"}');`,
		run, day1, day2)
}

func seeded(t *testing.T) silver.Connection {
	t.Helper()
	path, db := newFixtureSilver(t)
	seed(t, db)
	return openAdapter(t, path)
}

func TestStatusEmpty(t *testing.T) {
	silvertest.AssertEmptyStatus(t, &Adapter{}, silverSchemaSQL)
}

// A day's snapshot stands at the day's last second and a transaction at
// noon plus its sequence. The change number is the run, and the source
// is observed through it.
func TestStatusSpansTheDaysStated(t *testing.T) {
	s, err := seeded(t).Status(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	want := canonical.Status{
		OldestSnapshotAt:            day1 + silver.DayEndOffset,
		LatestSnapshotAt:            day2 + silver.DayEndOffset,
		OldestTransactionAt:         day1 + noon,
		LatestTransactionAt:         day2 + noon + 3,
		LatestChangeNumber:          run,
		ObservedSnapshotsThrough:    run,
		ObservedTransactionsThrough: run,
	}
	if s != want {
		t.Errorf("Status = %+v\nwant     %+v", s, want)
	}
}

// A run past the watermark re-emits the whole history. A reload with no
// new run has nothing to apply.
func TestARunOpensTheWholeHistory(t *testing.T) {
	conn := seeded(t)
	w, err := conn.ChangeWindow(context.Background(), -1)
	if err != nil || !w.HasChanges || !w.Full || w.NewChangeNumber != run {
		t.Fatalf("first window = %+v, %v; want the whole history, advancing to the run", w, err)
	}
	w, err = conn.ChangeWindow(context.Background(), run)
	if err != nil || w.HasChanges || w.NewChangeNumber != run {
		t.Errorf("idle window = %+v, %v; want no changes", w, err)
	}
}

func TestSnapshotsStateEachDaysClose(t *testing.T) {
	conn := seeded(t)
	batches := silvertest.Snapshots(t, conn, silvertest.WindowSince0(t, conn))
	if len(batches) != 2 {
		t.Fatalf("%d batches, want one per day", len(batches))
	}
	for i, close := range []int64{day1 + silver.DayEndOffset, day2 + silver.DayEndOffset} {
		b := batches[i]
		if len(b.Accounts) != 2 || len(b.Instruments) != 2 || len(b.CashBalances) != 2 || len(b.Positions) != 2 {
			t.Fatalf("day %d: %d accounts, %d instruments, %d balances, %d positions; want 2 of each",
				i+1, len(b.Accounts), len(b.Instruments), len(b.CashBalances), len(b.Positions))
		}
		for _, a := range b.Accounts {
			if a.FirstSeenAt != close || a.LastSeenAt != close {
				t.Errorf("day %d: account %s seen at %d..%d, want the close %d", i+1, a.AccountExternalID, a.FirstSeenAt, a.LastSeenAt, close)
			}
		}
		for _, c := range b.CashBalances {
			if c.SnapshotAt != close || c.BalanceKind != canonical.BalanceKindClosing || c.Currency != "CHF" {
				t.Errorf("day %d: balance %+v, want a closing CHF balance at %d", i+1, c, close)
			}
		}
		for _, p := range b.Positions {
			if p.SnapshotAt != close || p.Currency != "CHF" {
				t.Errorf("day %d: position %+v, want CHF at %d", i+1, p, close)
			}
		}
	}

	kinds := map[string]canonical.AccountKind{}
	for _, a := range batches[1].Accounts {
		kinds[a.AccountExternalID] = a.AccountKind
		if *a.TaxWrapper != canonical.TaxWrapperTaxablePersonal || *a.ManagementStyle != canonical.ManagementStyleSelfDirected ||
			*a.BaseCurrency != "CHF" {
			t.Errorf("account %s: wrapper %s, style %s, currency %s", a.AccountExternalID, *a.TaxWrapper, *a.ManagementStyle, *a.BaseCurrency)
		}
	}
	if kinds["practice-checking"] != canonical.AccountKindCash || kinds["practice-investment"] != canonical.AccountKindBrokerage {
		t.Errorf("account kinds = %v", kinds)
	}

	cash := map[string]string{}
	for _, c := range batches[1].CashBalances {
		cash[c.AccountExternalID] = c.Amount.String()
	}
	if cash["practice-checking"] != "6399.5" || cash["practice-investment"] != "506.25" {
		t.Errorf("cash at the second close = %v", cash)
	}

	for _, p := range batches[1].Positions {
		if p.PositionKey != "PB-WORLD" {
			continue
		}
		if p.AccountExternalID != "practice-investment" || *p.InstrumentExternalID != "PB-WORLD" ||
			p.AssetClass != canonical.AssetClassPublicEquity || p.Vehicle != canonical.VehicleFund ||
			p.Quantity.String() != "12" || p.MarketValue.String() != "1212" || p.BookValue.String() != "1102" ||
			p.Basis != statedBasis {
			t.Errorf("the equity fund's position = %+v", p)
		}
	}
	for _, in := range batches[1].Instruments {
		wantClass := canonical.AssetClassPublicEquity
		if in.InstrumentExternalID == "PB-GOLD" {
			wantClass = canonical.AssetClassMetal
		}
		if in.AssetClass != wantClass || in.Vehicle != canonical.VehicleFund || *in.Symbol != in.InstrumentExternalID ||
			*in.Currency != "CHF" || in.Name == nil {
			t.Errorf("instrument %+v, want a %s fund in CHF", in, wantClass)
		}
	}
}

func TestTransactionsCarryWhatTheReportsRead(t *testing.T) {
	conn := seeded(t)
	txs := silvertest.Transactions(t, conn, silvertest.WindowSince0(t, conn))
	type row struct {
		kind                         canonical.TxKind
		at                           int64
		amount                       string
		counterparty, category, fund string
	}
	want := map[string]row{
		"c:adjustment": {canonical.TxKindOther, day1 + noon, "-2", "", "", ""},
		"c:salary":     {canonical.TxKindDeposit, day2 + noon, "4800", "Practice Employer", "Salary", ""},
		"c:rent":       {canonical.TxKindWithdrawal, day2 + noon + 1, "-1850", "Practice Homes", "Rent", ""},
		"c:transfer":   {canonical.TxKindTransferOut, day2 + noon + 2, "-1000", "", "", ""},
		"c:interest":   {canonical.TxKindInterest, day2 + noon + 3, "1.5", "Practice Bank", "Interest", ""},
		"i:transfer":   {canonical.TxKindTransferIn, day2 + noon, "1000", "", "", ""},
		"i:buy":        {canonical.TxKindBuy, day2 + noon + 1, "-202", "", "", "PB-WORLD"},
		"i:dividend":   {canonical.TxKindDividend, day2 + noon + 2, "8.25", "", "", "PB-WORLD"},
	}
	if len(txs) != len(want) {
		t.Fatalf("%d transactions, want %d", len(txs), len(want))
	}
	str := func(p *string) string {
		if p == nil {
			return ""
		}
		return *p
	}
	for i, tx := range txs {
		w, ok := want[tx.TransactionExternalID]
		if !ok {
			t.Errorf("unexpected transaction %s", tx.TransactionExternalID)
			continue
		}
		got := row{tx.Kind, tx.OccurredAt, tx.NetAmount.String(), str(tx.Counterparty), str(tx.ProviderCategory), str(tx.InstrumentExternalID)}
		if got != w {
			t.Errorf("%s = %+v, want %+v", tx.TransactionExternalID, got, w)
		}
		if tx.Currency != "CHF" || tx.Description == nil || !tx.GrossAmount.Equal(*tx.NetAmount) {
			t.Errorf("%s: currency %s, description %v, gross %v", tx.TransactionExternalID, tx.Currency, tx.Description, tx.GrossAmount)
		}
		if i > 0 && txs[i-1].OccurredAt > tx.OccurredAt {
			t.Errorf("%s comes before an earlier transaction", txs[i-1].TransactionExternalID)
		}
	}
	for _, tx := range txs {
		if tx.TransactionExternalID != "i:buy" {
			continue
		}
		if tx.Quantity.String() != "2" || tx.Price.String() != "101" {
			t.Errorf("the purchase states %s units at %s", tx.Quantity, tx.Price)
		}
	}
}

// A word the bank has not used yet does not stop a load: the account,
// the fund or the transaction is `other`.
func TestAWordTheBankAddsLaterIsOther(t *testing.T) {
	if got := accountKindFor("Savings"); got != canonical.AccountKindOther {
		t.Errorf("accountKindFor(Savings) = %s", got)
	}
	if class, vehicle := taxonomyFor("Art fund"); class != canonical.AssetClassOther || vehicle != canonical.VehicleOther {
		t.Errorf("taxonomyFor(Art fund) = (%s, %s)", class, vehicle)
	}
	if got := txKindFor("Adjustment", nil); got != canonical.TxKindOther {
		t.Errorf("txKindFor(Adjustment) = %s", got)
	}
	for fundType := range fundTaxonomy {
		class, vehicle := taxonomyFor(fundType)
		if !canonical.ValidTaxonomyPair(class, vehicle) {
			t.Errorf("%s: (%s, %s) is no pair of the taxonomy", fundType, class, vehicle)
		}
	}
}
