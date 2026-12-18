package loader

import (
	"context"
	"path/filepath"
	"strings"
	"testing"

	_ "modernc.org/sqlite"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/gold"
)

func TestParseTransferLedger(t *testing.T) {
	csv := `silver_source_id,account,occurred_at,direction,quantity,cost_basis,value,currency,instrument,note
brokerco,Brokerage,2020-12-31,in,100,50,12000,USD,VTI,example transfer-in

brokerco,Account B,2021-06-30,out,20,10,3000,USD,VTI,example transfer-out
trustco,Trust,2025-03-31,in,0,0,0,USD,QQQ,placeholder to fill in
`
	got, err := parseTransferLedger(strings.NewReader(csv))
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	if len(got["brokerco"]) != 2 {
		t.Fatalf("brokerco rows = %d, want 2 (blank line skipped)", len(got["brokerco"]))
	}
	if len(got["trustco"]) != 1 {
		t.Fatalf("trustco rows = %d, want 1", len(got["trustco"]))
	}
	e := got["brokerco"][0]
	if e.Account != "Brokerage" || e.Direction != "in" || e.Quantity != 100 || e.CostBasis != 50 || e.Value != 12000 || e.Instrument != "VTI" {
		t.Errorf("row 0 mis-parsed: %+v", e)
	}
	// 0-value placeholder is allowed (a not-yet-known transfer books nothing).
	if p := got["trustco"][0]; p.Value != 0 || p.Quantity != 0 || p.CostBasis != 0 {
		t.Errorf("placeholder should be all-zero, got %+v", p)
	}
}

func TestParseTransferLedgerColumnOrderIndependent(t *testing.T) {
	csv := `note,value,currency,direction,occurred_at,account,silver_source_id
x,1000,usd,IN,2024-01-02,A,brokerco
`
	got, err := parseTransferLedger(strings.NewReader(csv))
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	e := got["brokerco"][0]
	if e.Account != "A" || e.Value != 1000 || e.Direction != "in" || e.Currency != "USD" {
		t.Errorf("reordered/cased columns mis-parsed: %+v", e)
	}
}

func TestParseTransferLedgerErrors(t *testing.T) {
	cases := map[string]string{
		"missing required column": "silver_source_id,account,occurred_at,direction,value\nbrokerco,A,2024-01-01,in,1\n",
		"bad direction":           "silver_source_id,account,occurred_at,direction,value,currency\nbrokerco,A,2024-01-01,sideways,1,USD\n",
		"bad date":                "silver_source_id,account,occurred_at,direction,value,currency\nbrokerco,A,01/02/2024,in,1,USD\n",
		"bad currency":            "silver_source_id,account,occurred_at,direction,value,currency\nbrokerco,A,2024-01-01,in,1,US\n",
		"negative value":          "silver_source_id,account,occurred_at,direction,value,currency\nbrokerco,A,2024-01-01,in,-1,USD\n",
		"missing account":         "silver_source_id,account,occurred_at,direction,value,currency\nbrokerco,,2024-01-01,in,1,USD\n",
	}
	for name, csv := range cases {
		if _, err := parseTransferLedger(strings.NewReader(csv)); err == nil {
			t.Errorf("%s: expected an error", name)
		}
	}
}

// The figures read as every ledger reads an amount: grouped by three
// with a comma or an apostrophe, never a decimal comma, never a value
// that is not finite. A refusal names the line and the column.
func TestParseTransferLedgerAmounts(t *testing.T) {
	const header = "silver_source_id,account,occurred_at,direction,value,currency,quantity\n"
	got, err := parseTransferLedger(strings.NewReader(header + `brokerco,A,2024-01-02,in,"1,234.50",USD,1'000` + "\n"))
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	if e := got["brokerco"][0]; e.Value != 1234.5 || e.Quantity != 1000 {
		t.Errorf("grouped figures = value %v, quantity %v; want 1234.5 and 1000", e.Value, e.Quantity)
	}
	for row, want := range map[string]string{
		`brokerco,A,2024-01-02,in,"1234,56",USD,`: `line 2: value "1234,56" is not a number`,
		"brokerco,A,2024-01-02,in,NaN,USD,":       `line 2: value "NaN" is not a number`,
		"brokerco,A,2024-01-02,in,1,USD,Inf":      `line 2: quantity "Inf" is not a number`,
	} {
		if _, err := parseTransferLedger(strings.NewReader(header + row + "\n")); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: err = %v, want %q", row, err, want)
		}
	}
}

// A column the ledger does not know is refused, as the other ledgers
// refuse one: a misspelled to_account would turn a move into one leg.
func TestParseTransferLedgerRefusesAnUnknownColumn(t *testing.T) {
	csv := "silver_source_id,account,occurred_at,direction,value,currency,to_silver_source_id,to_acount\n" +
		"brokerco,A,2024-01-02,out,1,USD,trustco,T\n"
	if _, err := parseTransferLedger(strings.NewReader(csv)); err == nil ||
		!strings.Contains(err.Error(), `equity_transfers: unknown column "to_acount"`) {
		t.Errorf("err = %v, want the unknown column named", err)
	}
}

// Two legs that differ in their value alone would be one transaction
// twice: the parse refuses the second with both lines, where the load
// would fail on the key with neither. Legs that differ in their
// quantity, and legs of two sources, are two transfers.
func TestParseTransferLedgerRefusesARepeatedLeg(t *testing.T) {
	const header = "silver_source_id,account,occurred_at,direction,value,currency,quantity,to_silver_source_id,to_account\n"
	csv := header +
		"brokerco,A,2024-01-02,in,100,USD,,,\n" +
		"brokerco,A,2024-01-02,in,100,USD,5,,\n" +
		"brokerco,A,2024-01-02,out,100,USD,,trustco,T\n" +
		"\n" +
		"trustco,T,2024-01-02,in,250,USD,,,\n"
	if _, err := parseTransferLedger(strings.NewReader(csv)); err == nil ||
		!strings.Contains(err.Error(), "equity_transfers: line 6 states the transfer of line 4 again") {
		t.Errorf("a leg stated twice: err = %v", err)
	}
	if _, err := parseTransferLedger(strings.NewReader(header +
		"brokerco,A,2024-01-02,in,100,USD,,,\n" +
		"brokerco,A,2024-01-02,in,250,USD,,,\n")); err == nil ||
		!strings.Contains(err.Error(), "line 3 states the transfer of line 2 again") {
		t.Errorf("two values of one leg: err = %v", err)
	}
	got, err := parseTransferLedger(strings.NewReader(header +
		"brokerco,A,2024-01-02,in,100,USD,,,\n" +
		"brokerco,A,2024-01-02,in,100,USD,5,,\n" +
		"trustco,A,2024-01-02,in,100,USD,,,\n"))
	if err != nil || len(got["brokerco"]) != 2 || len(got["trustco"]) != 1 {
		t.Errorf("three transfers: %v, %v", got, err)
	}
}

// A row that names the receiving account states the whole move: the
// two legs a two-row file states it with, ids included, each naming
// the other in its payload.
func TestParseTransferLedgerOneRowMove(t *testing.T) {
	header := "silver_source_id,account,occurred_at,direction,quantity,cost_basis,value,currency,instrument,note"
	one, err := parseTransferLedger(strings.NewReader(header + ",to_silver_source_id,to_account\n" +
		"brokerco,Brokerage,2098-05-06,out,100,40,90,USD,VTI,a move,trustco,Trust\n"))
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	two, err := parseTransferLedger(strings.NewReader(header + "\n" +
		"brokerco,Brokerage,2098-05-06,out,100,40,90,USD,VTI,a move\n" +
		"trustco,Trust,2098-05-06,in,100,40,90,USD,VTI,a move\n"))
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	if len(one["brokerco"]) != 1 || len(one["trustco"]) != 1 {
		t.Fatalf("legs by source = %d and %d, want one each", len(one["brokerco"]), len(one["trustco"]))
	}
	out, in := one["brokerco"][0], one["trustco"][0]
	if in.Direction != "in" || in.Account != "Trust" || in.Quantity != 100 || in.CostBasis != 40 || in.Value != 90 ||
		in.Instrument != "VTI" || in.Note != "a move" || in.OccurredAt != out.OccurredAt {
		t.Errorf("receiving leg mis-built: %+v", in)
	}
	if out.PairSource != "trustco" || out.PairID != in.syntheticID() || in.PairSource != "brokerco" || in.PairID != out.syntheticID() {
		t.Errorf("legs do not name each other: %+v / %+v", out, in)
	}
	for src, legs := range two {
		got, want := one[src][0], legs[0]
		if got.syntheticID() != want.syntheticID() {
			t.Errorf("%s: id %s, the two-row form's %s", src, got.syntheticID(), want.syntheticID())
		}
		got.PairSource, got.PairID, got.Line = "", "", want.Line
		if got != want {
			t.Errorf("%s: leg %+v, the two-row form's %+v", src, got, want)
		}
		if p := string(one[src][0].toChange("X").Payload); !strings.Contains(p, `"`+canonical.PayloadPairSource+`":`) ||
			!strings.Contains(p, `"`+canonical.PayloadPairTransaction+`":"`+one[src][0].PairID+`"`) {
			t.Errorf("%s: payload %s names no partner", src, p)
		}
		if p := string(want.toChange("X").Payload); strings.Contains(p, "pair_") {
			t.Errorf("%s: a two-row leg's payload names a partner: %s", src, p)
		}
	}
}

func TestParseTransferLedgerOneRowMoveErrors(t *testing.T) {
	header := "silver_source_id,account,occurred_at,direction,value,currency,to_silver_source_id,to_account\n"
	for name, row := range map[string]string{
		"source without account": "brokerco,A,2098-01-01,out,1,USD,trustco,\n",
		"account without source": "brokerco,A,2098-01-01,out,1,USD,,T\n",
		"receiving row":          "brokerco,A,2098-01-01,in,1,USD,trustco,T\n",
	} {
		if _, err := parseTransferLedger(strings.NewReader(header + row)); err == nil {
			t.Errorf("%s: expected an error", name)
		}
	}
}

func TestParseTransferLedgerMissingFile(t *testing.T) {
	got, err := ParseTransferLedger("/no/such/ledger.csv")
	if err != nil || got != nil {
		t.Errorf("missing file should be (nil, nil); got (%v, %v)", got, err)
	}
	if got, err := ParseTransferLedger(""); err != nil || got != nil {
		t.Errorf("empty path should be (nil, nil); got (%v, %v)", got, err)
	}
}

func TestTransferEntryToChange(t *testing.T) {
	in := TransferEntry{SilverSourceID: "brokerco", Account: "H", OccurredAt: 1609372800, Direction: "in", Value: 12000, Currency: "USD", Quantity: 100, CostBasis: 50, Instrument: "VTI", Note: "x"}
	ch := in.toChange("H")
	if ch.Kind != canonical.TxKindTransferIn {
		t.Errorf("in → %q, want transfer_in", ch.Kind)
	}
	if ch.NetAmount == nil || ch.NetAmount.InexactFloat64() <= 0 {
		t.Errorf("transfer_in net_amount should be positive, got %v", ch.NetAmount)
	}
	if !strings.HasPrefix(ch.TransactionExternalID, canonical.LedgerTransferIDPrefix) {
		t.Errorf("id %q lacks the ledger prefix", ch.TransactionExternalID)
	}
	if !strings.Contains(string(ch.Payload), `"cost_basis":50`) {
		t.Errorf("payload should carry cost_basis, got %s", ch.Payload)
	}
	// Out flips the sign; id is stable across value edits (keyed on content, not amount).
	out := in
	out.Direction = "out"
	co := out.toChange("H")
	if co.Kind != canonical.TxKindTransferOut || co.NetAmount.InexactFloat64() >= 0 {
		t.Errorf("transfer_out should be negative, got kind=%q net=%v", co.Kind, co.NetAmount)
	}
	edited := in
	edited.Value = 99999
	if edited.toChange("H").TransactionExternalID != ch.TransactionExternalID {
		t.Error("editing value must not change the synthetic id (so re-load updates in place)")
	}
}

func TestApplyTransferLedger(t *testing.T) {
	ctx := context.Background()
	db, err := gold.OpenFresh(filepath.Join(t.TempDir(), "gold.db"))
	if err != nil {
		t.Fatalf("gold.OpenFresh: %v", err)
	}
	defer db.Close()

	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer tx.Rollback()

	nick, usd := "Brokerage", "USD"
	if err := gold.NewWriter(tx).UpsertAccounts(ctx, []canonical.AccountChange{{
		SilverSourceID: "brokerco", AccountExternalID: "HASH1", AccountKind: canonical.AccountKindBrokerage,
		Nickname: &nick, BaseCurrency: &usd, FirstSeenAt: 1000, LastSeenAt: 2000,
	}}); err != nil {
		t.Fatalf("seed account: %v", err)
	}

	entries := []TransferEntry{
		{SilverSourceID: "brokerco", Account: "HASH1", OccurredAt: 1609372800, Direction: "in", Value: 12000, Currency: "USD", Quantity: 100, Instrument: "VTI"},
		{SilverSourceID: "brokerco", Account: "Brokerage", OccurredAt: 1625011200, Direction: "out", Value: 3000, Currency: "USD", Quantity: 20, Instrument: "VTI"}, // by nickname
	}
	n, err := applyTransferLedger(ctx, tx, "brokerco", entries)
	if err != nil {
		t.Fatalf("applyTransferLedger: %v", err)
	}
	if n != 2 {
		t.Fatalf("inserted %d, want 2", n)
	}
	// Both resolved onto the same account; ids carry the ledger prefix.
	var cnt int
	if err := tx.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM transactions WHERE silver_source_id='brokerco' AND account_external_id='HASH1' AND transaction_external_id LIKE ?`,
		canonical.LedgerTransferIDPrefix+"%").Scan(&cnt); err != nil {
		t.Fatal(err)
	}
	if cnt != 2 {
		t.Errorf("ledger transactions on HASH1 = %d, want 2 (nickname resolved)", cnt)
	}

	// Idempotent re-apply: replaces rather than duplicates.
	if _, err := applyTransferLedger(ctx, tx, "brokerco", entries); err != nil {
		t.Fatal(err)
	}
	if err := tx.QueryRowContext(ctx, `SELECT COUNT(*) FROM transactions WHERE transaction_external_id LIKE ?`, canonical.LedgerTransferIDPrefix+"%").Scan(&cnt); err != nil {
		t.Fatal(err)
	}
	if cnt != 2 {
		t.Errorf("after re-apply count = %d, want 2 (no duplicates)", cnt)
	}

	// Unknown account is a clear error.
	if _, err := applyTransferLedger(ctx, tx, "brokerco", []TransferEntry{
		{SilverSourceID: "brokerco", Account: "Nope", OccurredAt: 1609372800, Direction: "in", Value: 1, Currency: "USD"},
	}); err == nil {
		t.Error("unknown account should error")
	}

	// Empty ledger clears the source's prior ledger rows.
	if _, err := applyTransferLedger(ctx, tx, "brokerco", nil); err != nil {
		t.Fatal(err)
	}
	if err := tx.QueryRowContext(ctx, `SELECT COUNT(*) FROM transactions WHERE transaction_external_id LIKE ?`, canonical.LedgerTransferIDPrefix+"%").Scan(&cnt); err != nil {
		t.Fatal(err)
	}
	if cnt != 0 {
		t.Errorf("empty ledger should clear prior rows, got %d", cnt)
	}
}
