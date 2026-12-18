package ubs

import (
	"context"
	"database/sql"
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
)

// Confirmation over settlement line. A securities trade reaches PSN on
// two rails that share no id — the MT515 confirmation and the MT940
// `:61:` line for the cash leg settling it — so one trade is two rows
// unless something matches them on the booking. These tests pin that
// match: what folds, what survives, and which account the survivor
// names.
//
// Every id, account, ISIN, figure and date below is invented, and the
// dates sit in a decade the source cannot have booked in.

const (
	foldCashAcctID = "00000000000000000000A" // the bank's internal form
	foldCashIBAN   = "CH00CASHFOLD0000000A"  // what the registry is keyed by
	foldSafeAcct   = "00000000000000S9"
	foldISIN       = "XX0000000001"
)

// Two days in 2099, far outside any era the adapter reads. The fold keys
// on the settlement DAY, so the gap between them is what the fixture is
// for; both are UTC midnight.
const (
	foldTradeDay  int64 = 4070908800 // 2099-01-01
	foldSettleDay int64 = 4071081600 // 2099-01-03
)

func seedFoldCashAccount(t *testing.T, db *sql.DB) {
	t.Helper()
	if _, err := db.Exec(`
        INSERT INTO cash_accounts (snapshot_at, relationship_id,
            account_external_id, portfolio_external_id, payload)
        VALUES (1, 'R1', ?, 'P1', json_object('AcctId', ?))`,
		foldCashIBAN, foldCashAcctID); err != nil {
		t.Fatalf("seed cash account: %v", err)
	}
}

func seedTradeConfirmation(t *testing.T, db *sql.DB, eventID, side, amount string, settleUnix int64) {
	t.Helper()
	if _, err := db.Exec(`
        INSERT INTO events (event_external_id, timestamp, relationship_id,
            account_external_id, kind, currency_iso, payload)
        VALUES (?, ?, 'R1', ?, 'trade_confirmation', 'CHF',
                json_object('side', ?, 'isin', ?, 'net_amount', ?,
                            'net_currency', 'CHF', 'quantity', 10,
                            'price', 1, 'security_name', 'Fake Equity No1',
                            'cash_account_external_id', ?,
                            'safekeeping_external_id', ?,
                            'settlement_date_unix', ?))`,
		eventID, foldTradeDay, foldSafeAcct, side, foldISIN, amount,
		foldCashAcctID, foldSafeAcct, settleUnix); err != nil {
		t.Fatalf("seed trade confirmation %s: %v", eventID, err)
	}
}

func seedSettlementLeg(t *testing.T, db *sql.DB, eventID, amount, creditDebit string, day int64) {
	t.Helper()
	if _, err := db.Exec(`
        INSERT INTO events (event_external_id, timestamp, relationship_id,
            account_external_id, kind, currency_iso, payload)
        VALUES (?, ?, 'R1', ?, 'cash_movement', 'CHF',
                json_object('amount', ?, 'credit_debit', ?, 'narrative', 'B00?',
                            'account', ?, 'funds', 'CHF', 'txn_type', 'NSEC'))`,
		eventID, day, foldCashIBAN, amount, creditDebit, foldCashIBAN); err != nil {
		t.Fatalf("seed settlement leg %s: %v", eventID, err)
	}
}

// TestOneTradeIsOneRowWhicheverRailPrintedIt: the confirmation and the
// cash line it settles are one booking. The confirmation survives — it
// names the instrument, the quantity and the price where the cash line
// carries a booking code and no security at all.
func TestOneTradeIsOneRowWhicheverRailPrintedIt(t *testing.T) {
	_, db := newFixtureSilver(t)
	seedFoldCashAccount(t, db)
	seedTradeConfirmation(t, db, "mt515:T1", "BUY", "1000.00", foldSettleDay)
	seedSettlementLeg(t, db, "mt940:C1", "1000.00", "D", foldSettleDay)

	got := psnRowsWith(t, db, psnHints{})
	if len(got) != 1 {
		t.Fatalf("emitted %d row(s), want 1: %v", len(got), got)
	}
	tx, ok := got["mt515:T1"]
	if !ok {
		t.Fatalf("the confirmation was dropped and the cash line kept: %v", got)
	}
	if tx.InstrumentExternalID == nil || *tx.InstrumentExternalID != foldISIN {
		t.Errorf("surviving row names no instrument")
	}
}

// TestTheSurvivingTradeNamesAnAccountTheRegistryKnows: the confirmation
// states the cash account in the bank's internal form, which is not the
// IBAN every other rail — and gold's account registry — uses. Left as
// given, the trade reaches the ledger attached to an account nothing
// else records.
func TestTheSurvivingTradeNamesAnAccountTheRegistryKnows(t *testing.T) {
	_, db := newFixtureSilver(t)
	seedFoldCashAccount(t, db)
	seedTradeConfirmation(t, db, "mt515:T1", "BUY", "1000.00", foldSettleDay)

	tx := psnRowsWith(t, db, psnHints{})["mt515:T1"]
	if tx.AccountExternalID != foldCashIBAN {
		t.Errorf("account = %q, want the IBAN %q", tx.AccountExternalID, foldCashIBAN)
	}
}

// TestATradeTheCashFeedNeverCarriedKeepsItsConfirmation: the MT940 feed
// does not deliver every cash account, so a confirmation with no cash
// line to pair is the only record of that trade and must stand.
func TestATradeTheCashFeedNeverCarriedKeepsItsConfirmation(t *testing.T) {
	_, db := newFixtureSilver(t)
	seedFoldCashAccount(t, db)
	seedTradeConfirmation(t, db, "mt515:T1", "BUY", "1000.00", foldSettleDay)
	// A cash line for a DIFFERENT figure: same account, same day, not
	// this trade.
	seedSettlementLeg(t, db, "mt940:C9", "4321.00", "D", foldSettleDay)

	got := psnRowsWith(t, db, psnHints{})
	if len(got) != 2 {
		t.Fatalf("emitted %d row(s), want both: %v", len(got), got)
	}
}

// TestAFundRedemptionIsASale: ISO 15022 states a fund order's direction
// in the business function (`:22H::BUSE//`) rather than the party the
// holder was, so a redemption says REDM where a market sale says SELL.
// Read for the market vocabulary alone it fell to the buy default, and
// a disposal was booked as an acquisition.
func TestAFundRedemptionIsASale(t *testing.T) {
	for _, tc := range []struct {
		side string
		want canonical.TxKind
	}{
		{"BUY", canonical.TxKindBuy},
		{"SUBS", canonical.TxKindBuy},
		{"SELL", canonical.TxKindSell},
		{"REDM", canonical.TxKindSell},
	} {
		t.Run(tc.side, func(t *testing.T) {
			_, db := newFixtureSilver(t)
			seedFoldCashAccount(t, db)
			seedTradeConfirmation(t, db, "mt515:T1", tc.side, "1000.00", foldSettleDay)
			if got := psnRowsWith(t, db, psnHints{})["mt515:T1"].Kind; got != tc.want {
				t.Errorf("side %q = %q, want %q", tc.side, got, tc.want)
			}
		})
	}
}

// TestOnlyASecuritiesSettlementFolds: the fold reads the bank's own
// `:61:` type, not the figure. An ordinary payment that happens to match
// a trade's account, day and amount is a different booking and stays.
func TestOnlyASecuritiesSettlementFolds(t *testing.T) {
	_, db := newFixtureSilver(t)
	seedFoldCashAccount(t, db)
	seedTradeConfirmation(t, db, "mt515:T1", "BUY", "1000.00", foldSettleDay)
	if _, err := db.Exec(`
        INSERT INTO events (event_external_id, timestamp, relationship_id,
            account_external_id, kind, currency_iso, payload)
        VALUES ('mt940:P1', ?, 'R1', ?, 'cash_movement', 'CHF',
                json_object('amount', '1000.00', 'credit_debit', 'D',
                            'narrative', 'Z44?Blue Harbor Cafe',
                            'account', ?, 'funds', 'CHF', 'txn_type', 'NTRF'))`,
		foldSettleDay, foldCashIBAN, foldCashIBAN); err != nil {
		t.Fatalf("seed payment: %v", err)
	}

	got := psnRowsWith(t, db, psnHints{})
	if len(got) != 2 {
		t.Fatalf("emitted %d row(s), want both: %v", len(got), got)
	}
}

// TestARedemptionsMiscellaneousCashLegFolds: the bank books the cash of
// a fund redemption under the miscellaneous code NMSC, not NSEC. When it
// matches the confirmation's account, settlement day, currency and
// amount, it is the same booking and folds.
func TestARedemptionsMiscellaneousCashLegFolds(t *testing.T) {
	_, db := newFixtureSilver(t)
	seedFoldCashAccount(t, db)
	seedTradeConfirmation(t, db, "mt515:T1", "REDM", "1000.00", foldSettleDay)
	if _, err := db.Exec(`
        INSERT INTO events (event_external_id, timestamp, relationship_id,
            account_external_id, kind, currency_iso, payload)
        VALUES ('mt940:R1', ?, 'R1', ?, 'cash_movement', 'CHF',
                json_object('amount', '1000.00', 'credit_debit', 'C',
                            'narrative', 'X00?',
                            'account', ?, 'funds', 'CHF', 'txn_type', 'NMSC'))`,
		foldSettleDay, foldCashIBAN, foldCashIBAN); err != nil {
		t.Fatalf("seed redemption cash: %v", err)
	}

	got := psnRowsWith(t, db, psnHints{})
	if len(got) != 1 {
		t.Fatalf("emitted %d row(s), want the confirmation alone: %v", len(got), got)
	}
	if _, ok := got["mt515:T1"]; !ok {
		t.Fatalf("the confirmation did not survive: %v", got)
	}
}

// TestTheSeamKeysOnTheReferenceAndTheAccount pins the key of the rule
// that drops a web row the feed holds under the bank's own number: the
// bank stamps one Transaction no. on both legs of an inter-account
// transfer, so a key built on the reference alone would drop a leg the
// feed never held.
//
// That a dropped row also leaves the offset veto alone is pinned end to
// end against the merged stream by
// TestASeamDroppedRowDoesNotConsumeAVetoMatch (offset_veto_test.go).
func TestTheSeamKeysOnTheReferenceAndTheAccount(t *testing.T) {
	const (
		sharedRef = "AW00000XX0000000"
		webOnly   = "AW00000XX0000001"
		acct      = "CH00SEAM000000000000"
		day       = foldTradeDay
	)
	_, psnDB := newFixtureSilver(t)
	if _, err := psnDB.Exec(`
        INSERT INTO cash_accounts (snapshot_at, relationship_id,
            account_external_id, portfolio_external_id, payload)
        VALUES (?, 'R1', ?, 'P1', json_object('AcctId', ?))`,
		day, acct, acct); err != nil {
		t.Fatalf("seed cash account: %v", err)
	}
	if _, err := psnDB.Exec(`
        INSERT INTO events (event_external_id, timestamp, relationship_id,
            account_external_id, kind, currency_iso, payload)
        VALUES ('mt940:S1', ?, 'R1', ?, 'cash_movement', 'CHF',
                json_object('amount', '250.00', 'credit_debit', 'D',
                            'narrative', 'Z44?Blue Harbor Cafe',
                            'account', ?, 'funds', 'CHF',
                            'txn_type', 'NTRF', 'bank_ref', ?))`,
		day, acct, acct, sharedRef); err != nil {
		t.Fatalf("seed psn movement: %v", err)
	}

	const other = "CH00OTHER00000000000"
	r := newWebTxFixture(t)
	seedWebTx(t, r, sharedRef, acct, day, "CHF", -99, false)
	seedWebTx(t, r, webOnly, acct, day, "CHF", -99, false)
	seedWebTx(t, r, sharedRef, other, day, "CHF", 99, false)
	rc, err := reconcile(context.Background(), r, &psnReader{db: psnDB}, nil)
	if err != nil {
		t.Fatalf("reconcile: %v", err)
	}
	if got := rc.lostTo(recExport, sharedRef+"@"+acct); got != ruleFeedOverWebByRef {
		t.Errorf("the booking PSN holds stands (%q); want it dropped", got)
	}
	if got := rc.lostTo(recExport, webOnly+"@"+acct); got != "" {
		t.Errorf("a booking PSN never held lost to %q — the web copy would be lost", got)
	}
	// The reference alone is not the identity: an inter-account
	// transfer's two legs share it and are two bookings.
	if got := rc.lostTo(recExport, sharedRef+"@"+other); got != "" {
		t.Errorf("the rule matched on the reference without the account (%q)", got)
	}
}

// TestOneConfirmationFoldsOneCashLeg pins the arity. Two NSEC lines can
// land on one account, day, currency and magnitude — one settling a
// trade, one not — and a fold keyed on a set would drop both against the
// single confirmation, taking the second booking's money out of the cash
// ledger with it.
func TestOneConfirmationFoldsOneCashLeg(t *testing.T) {
	_, db := newFixtureSilver(t)
	seedFoldCashAccount(t, db)
	seedTradeConfirmation(t, db, "mt515:T1", "BUY", "1000.00", foldSettleDay)
	seedSettlementLeg(t, db, "mt940:C1", "1000.00", "D", foldSettleDay)
	seedSettlementLeg(t, db, "mt940:C2", "1000.00", "D", foldSettleDay)

	got := psnRowsWith(t, db, psnHints{})
	if len(got) != 2 {
		t.Fatalf("emitted %d row(s), want the confirmation and the unpaired leg: %v", len(got), got)
	}
	if _, ok := got["mt515:T1"]; !ok {
		t.Error("the confirmation was dropped")
	}
	_, c1 := got["mt940:C1"]
	_, c2 := got["mt940:C2"]
	if c1 == c2 {
		t.Errorf("want exactly one cash leg folded, got C1=%v C2=%v", c1, c2)
	}
}

// seedTradeMessage inserts a trade confirmation of the given message
// function and reference, the linkage block naming prev where it is set.
func seedTradeMessage(t *testing.T, db *sql.DB, eventID, action, seme, prev, amount string) {
	t.Helper()
	link := `[]`
	if prev != "" {
		link = `[["16R","LINK"],["20C",":PREV//` + prev + `"],["16S","LINK"]]`
	}
	if _, err := db.Exec(`
        INSERT INTO events (event_external_id, timestamp, relationship_id,
            account_external_id, kind, currency_iso, payload)
        VALUES (?, ?, 'R1', ?, 'trade_confirmation', 'CHF',
                json_object('action', ?, 'seme', ?, 'raw_fields', json(?),
                            'side', 'BUY', 'isin', ?, 'net_amount', ?,
                            'net_currency', 'CHF', 'quantity', 10, 'price', 1,
                            'cash_account_external_id', ?,
                            'settlement_date_unix', ?))`,
		eventID, foldTradeDay, foldSafeAcct, action, seme, link, foldISIN, amount,
		foldCashAcctID, foldSettleDay); err != nil {
		t.Fatalf("seed trade message %s: %v", eventID, err)
	}
}

// A cancellation books nothing, and nor does the confirmation it
// withdraws: the one its linkage block names, else the one of the same
// account, security, side, quantity, net amount and trade day. Neither
// excuses the settlement line of the trade that did not happen. A
// confirmation nothing cancels books its trade.
func TestACancelledTradeBooksNothing(t *testing.T) {
	_, db := newFixtureSilver(t)
	seedFoldCashAccount(t, db)
	seedTradeMessage(t, db, "mt515:T1", "NEWM", "S1", "", "1000.00")
	seedTradeMessage(t, db, "mt515:T1C", "CANC", "S1C", "S1", "1000.00")
	seedTradeMessage(t, db, "mt515:T2", "NEWM", "S2", "", "500.00")
	seedTradeMessage(t, db, "mt515:T2C", "CANC", "S2C", "", "500.00")
	seedTradeMessage(t, db, "mt515:T3", "NEWM", "S3", "", "700.00")
	seedSettlementLeg(t, db, "mt940:C1", "1000.00", "D", foldSettleDay)

	got := psnRowsWith(t, db, psnHints{})
	if len(got) != 2 {
		t.Errorf("emitted %d row(s), want 2: %v", len(got), got)
	}
	for _, id := range []string{"mt515:T3", "mt940:C1"} {
		if _, ok := got[id]; !ok {
			t.Errorf("%s missing: %v", id, got)
		}
	}
}

// A line that undoes a settlement (RD, RC), or moves the cash the other
// way, settles no confirmation: the confirmation excuses the line of its
// own direction, whichever the feed's row order puts first.
func TestAReversedSettlementLineIsNotTheTradesCashLeg(t *testing.T) {
	_, db := newFixtureSilver(t)
	seedFoldCashAccount(t, db)
	seedSettlementLeg(t, db, "mt940:C0", "1000.00", "RD", foldSettleDay)
	seedSettlementLeg(t, db, "mt940:C2", "1000.00", "C", foldSettleDay)
	seedSettlementLeg(t, db, "mt940:C1", "1000.00", "D", foldSettleDay)
	seedTradeConfirmation(t, db, "mt515:T1", "BUY", "1000.00", foldSettleDay)

	got := psnRowsWith(t, db, psnHints{})
	for _, id := range []string{"mt515:T1", "mt940:C0", "mt940:C2"} {
		if _, ok := got[id]; !ok {
			t.Errorf("%s missing: %v", id, got)
		}
	}
	if _, ok := got["mt940:C1"]; ok || len(got) != 3 {
		t.Errorf("emitted %v, want the debit line to give way to the confirmation", got)
	}
}

// The `:61:` funds code is one letter, the third of the currency. The
// currency is the event's: a line that states a funds code books in it,
// and settles its confirmation.
func TestTheFundsCodeIsNotTheCurrency(t *testing.T) {
	_, db := newFixtureSilver(t)
	seedFoldCashAccount(t, db)
	seedTradeConfirmation(t, db, "mt515:T1", "BUY", "1000.00", foldSettleDay)
	for _, l := range []struct{ id, amount, txnType string }{{"mt940:C1", "1000.00", "NSEC"}, {"mt940:C2", "40.00", "NTRF"}} {
		if _, err := db.Exec(`
        INSERT INTO events (event_external_id, timestamp, relationship_id,
            account_external_id, kind, currency_iso, payload)
        VALUES (?, ?, 'R1', ?, 'cash_movement', 'CHF',
                json_object('amount', ?, 'credit_debit', 'D', 'funds', 'F', 'narrative', 'B00?',
                            'account', ?, 'txn_type', ?))`,
			l.id, foldSettleDay, foldCashIBAN, l.amount, foldCashIBAN, l.txnType); err != nil {
			t.Fatal(err)
		}
	}

	got := psnRowsWith(t, db, psnHints{})
	if _, ok := got["mt940:C1"]; ok {
		t.Errorf("the settlement line did not give way to its confirmation: %v", got)
	}
	if tx, ok := got["mt940:C2"]; !ok || tx.Currency != "CHF" {
		t.Errorf("line currency = %q, want CHF", tx.Currency)
	}
}
