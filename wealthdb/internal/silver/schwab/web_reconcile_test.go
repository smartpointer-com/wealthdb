package schwab

import (
	"context"
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
)

// wtx builds a parsed web transaction tagged with its sub-feed for the
// cross-feed dedup tests. id is the TransactionExternalID used to assert which
// rows survive; day is an epoch-day (stored as seconds on OccurredAt).
func wtx(id, source string, kind canonical.TxKind, acct string, day int64, amount float64) builtWebTx {
	d := canonical.NewDecimalFromFloat(amount)
	return builtWebTx{source: source, tx: canonical.TransactionChange{
		TransactionExternalID: id,
		OccurredAt:            day * 86400,
		AccountExternalID:     acct,
		Kind:                  kind,
		NetAmount:             &d,
	}}
}

func survivingIDs(rows []canonical.TransactionChange) map[string]bool {
	out := make(map[string]bool, len(rows))
	for _, r := range rows {
		out[r.TransactionExternalID] = true
	}
	return out
}

func builtIDs(rows []builtWebTx) map[string]bool {
	out := make(map[string]bool, len(rows))
	for _, r := range rows {
		out[r.tx.TransactionExternalID] = true
	}
	return out
}

// TestSpliceNonExternalToJSON pins the feed-authority splice: within the JSON
// export's per-account coverage span the JSON copy of a non-external row wins and
// the statement-PDF copy is dropped, while PDF rows outside the span survive as
// backfill, external flows are left for the no-loss dedup, and accounts with no
// JSON keep their PDF rows.
func TestSpliceNonExternalToJSON(t *testing.T) {
	const pdf, js = sourceStatementPDF, sourceTxHistoryJSON
	in := []builtWebTx{
		// JSON defines account A's coverage span [100, 200].
		wtx("jA-lo", js, canonical.TxKindBuy, "A", 100, -500),
		wtx("jA-hi", js, canonical.TxKindSell, "A", 200, 500),
		wtx("pA-before", pdf, canonical.TxKindBuy, "A", 50, -100),         // pre-span backfill → kept
		wtx("pA-in", pdf, canonical.TxKindBuy, "A", 150, -100),            // in span → dropped
		wtx("pA-onlo", pdf, canonical.TxKindDividend, "A", 100, 10),       // on boundary → dropped
		wtx("pA-after", pdf, canonical.TxKindBuy, "A", 250, -100),         // past span → kept
		wtx("pA-extin", pdf, canonical.TxKindWithdrawal, "A", 150, -1000), // external in span → kept (dedup handles it)
		wtx("pB", pdf, canonical.TxKindBuy, "B", 150, -100),               // account B has no JSON → kept
	}
	got := builtIDs(spliceNonExternalToJSON(in, nil))
	wantKept := []string{"jA-lo", "jA-hi", "pA-before", "pA-after", "pA-extin", "pB"}
	for _, id := range wantKept {
		if !got[id] {
			t.Errorf("%q should be kept; survivors = %v", id, got)
		}
	}
	for _, id := range []string{"pA-in", "pA-onlo"} {
		if got[id] {
			t.Errorf("%q should be dropped (JSON authoritative in span); survivors = %v", id, got)
		}
	}
	if len(got) != len(wantKept) {
		t.Errorf("kept %d rows, want %d: %v", len(got), len(wantKept), got)
	}
}

// TestDedupeCrossFeedExternalFlows pins the statement-PDF ↔ tx-history-JSON
// cross-feed dedup: external-flow twins (within ±3 days / 0.5% / $1) collapse to
// the JSON copy, while trades, beyond-tolerance flows, opposite signs, and
// feed-unique flows all pass through untouched.
func TestDedupeCrossFeedExternalFlows(t *testing.T) {
	const pdf, js = sourceStatementPDF, sourceTxHistoryJSON
	cases := []struct {
		name    string
		in      []builtWebTx
		wantIDs []string // surviving TransactionExternalIDs, any order
	}{
		{
			name: "exact cross-feed twin drops the PDF copy",
			in: []builtWebTx{
				wtx("j1", js, canonical.TxKindWithdrawal, "A", 100, -1000),
				wtx("p1", pdf, canonical.TxKindWithdrawal, "A", 100, -1000),
			},
			wantIDs: []string{"j1"},
		},
		{
			name: "settlement-date offset within the window still matches (PDF Withdrawal vs JSON Journal)",
			in: []builtWebTx{
				wtx("j1", js, canonical.TxKindJournal, "A", 97, -5000),
				wtx("p1", pdf, canonical.TxKindWithdrawal, "A", 100, -5000),
			},
			wantIDs: []string{"j1"},
		},
		{
			name: "date offset beyond the window keeps both",
			in: []builtWebTx{
				wtx("j1", js, canonical.TxKindWithdrawal, "A", 96, -5000),
				wtx("p1", pdf, canonical.TxKindWithdrawal, "A", 100, -5000),
			},
			wantIDs: []string{"j1", "p1"},
		},
		{
			name: "sub-dollar rounding within tolerance matches",
			in: []builtWebTx{
				wtx("j1", js, canonical.TxKindWithdrawal, "A", 100, -1000.49),
				wtx("p1", pdf, canonical.TxKindWithdrawal, "A", 100, -1000),
			},
			wantIDs: []string{"j1"},
		},
		{
			name: "amount beyond tolerance keeps both",
			in: []builtWebTx{
				wtx("j1", js, canonical.TxKindWithdrawal, "A", 100, -1100),
				wtx("p1", pdf, canonical.TxKindWithdrawal, "A", 100, -1000),
			},
			wantIDs: []string{"j1", "p1"},
		},
		{
			name: "opposite signs do not match",
			in: []builtWebTx{
				wtx("j1", js, canonical.TxKindDeposit, "A", 100, 1000),
				wtx("p1", pdf, canonical.TxKindWithdrawal, "A", 100, -1000),
			},
			wantIDs: []string{"j1", "p1"},
		},
		{
			name: "trades are never deduped",
			in: []builtWebTx{
				wtx("j1", js, canonical.TxKindBuy, "A", 100, -1000),
				wtx("p1", pdf, canonical.TxKindBuy, "A", 100, -1000),
			},
			wantIDs: []string{"j1", "p1"},
		},
		{
			name: "feed-unique PDF external flow is kept",
			in: []builtWebTx{
				wtx("p1", pdf, canonical.TxKindDeposit, "A", 100, 1000),
			},
			wantIDs: []string{"p1"},
		},
		{
			name: "one JSON twin consumes only one of two identical PDF legs",
			in: []builtWebTx{
				wtx("j1", js, canonical.TxKindWithdrawal, "A", 100, -1000),
				wtx("p1", pdf, canonical.TxKindWithdrawal, "A", 100, -1000),
				wtx("p2", pdf, canonical.TxKindWithdrawal, "A", 100, -1000),
			},
			wantIDs: []string{"j1", "p2"}, // p1 consumes the lone twin; p2 survives
		},
		{
			name: "different accounts do not match",
			in: []builtWebTx{
				wtx("j1", js, canonical.TxKindWithdrawal, "A", 100, -1000),
				wtx("p1", pdf, canonical.TxKindWithdrawal, "B", 100, -1000),
			},
			wantIDs: []string{"j1", "p1"},
		},
		{
			name: "nil-amount external flow is kept (no panic, no match)",
			in: []builtWebTx{
				{source: pdf, tx: canonical.TransactionChange{
					TransactionExternalID: "p1", OccurredAt: 100 * 86400,
					AccountExternalID: "A", Kind: canonical.TxKindDeposit, NetAmount: nil,
				}},
			},
			wantIDs: []string{"p1"},
		},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			got := survivingIDs(dedupeCrossFeedExternalFlows(c.in))
			if len(got) != len(c.wantIDs) {
				t.Fatalf("survivors = %v, want %v", got, c.wantIDs)
			}
			for _, id := range c.wantIDs {
				if !got[id] {
					t.Errorf("expected %q to survive; survivors = %v", id, got)
				}
			}
		})
	}
}

// The security alone cannot tell a dividend from the withholding taken
// from it, or an ADR's fee from either. The narrative leads with the
// movement the row states, then the security.
func TestWebNarrativeLeadsWithTheMovement(t *testing.T) {
	sec := "EXAMPLE FUND ETF"
	if got := webNarrative("NRA Tax Adj", &sec); got == nil || *got != "NRA Tax Adj EXAMPLE FUND ETF" {
		t.Errorf("movement and security = %v", got)
	}
	if got := webNarrative("", &sec); got == nil || *got != sec {
		t.Errorf("no movement = %v, want the security", got)
	}
	if got := webNarrative("Journal", nil); got == nil || *got != "Journal" {
		t.Errorf("a movement with no security = %v, want %q", got, "Journal")
	}
	if got := webNarrative("", nil); got != nil {
		t.Errorf("nothing stated = %q, want nil", *got)
	}
	lead := "Journaled Funds to account ...000"
	if got := webNarrative("Journaled Funds", &lead); got == nil || *got != lead {
		t.Errorf("a narrative already led by its movement = %v, want it unchanged", got)
	}
}

// TestWebSignedKeepsAMinusOnAnInflow: the web feeds print most figures
// as magnitudes, so the kind orients them — but a minus printed on an
// inflow is a correction and keeps its sign.
func TestWebSignedKeepsAMinusOnAnInflow(t *testing.T) {
	dec := func(s string) *canonical.Decimal {
		d, err := canonical.NewDecimalFromString(s)
		if err != nil {
			t.Fatal(err)
		}
		return &d
	}
	for _, c := range []struct {
		kind   canonical.TxKind
		amount string
		want   string
		why    string
	}{
		{canonical.TxKindDividend, "-3.00", "-3", "a clawed-back dividend nets against the dividend"},
		{canonical.TxKindDividend, "3.00", "3", "a dividend stays an inflow"},
		{canonical.TxKindBuy, "600.50", "-600.5", "a reinvestment printed as a magnitude is money out"},
		{canonical.TxKindTransferOut, "100.00", "-100", "a distribution's market value is money out"},
		{canonical.TxKindWithdrawal, "-50.00", "-50", "an outflow printed negative stays negative"},
	} {
		got := webSigned(sourceStatementPDF, "Dividend", c.kind, dec(c.amount))
		if got == nil || got.String() != c.want {
			t.Errorf("webSigned(%s, %s) = %v, want %s: %s", c.kind, c.amount, got, c.want, c.why)
		}
	}
	if webSigned(sourceStatementPDF, "Dividend", canonical.TxKindDividend, nil) != nil {
		t.Error("a row with no figure gained one")
	}
	// The statement parser's catch-all prints its own sign, and a shape
	// read out of it keeps that sign: a withholding reclaimed is a tax
	// row with a credit.
	if got := webSigned(sourceStatementPDF, "Unknown", canonical.TxKindTax, dec("14.50")); got == nil || got.String() != "14.5" {
		t.Errorf("a reclaimed withholding = %v, want 14.5", got)
	}
}

// The transaction history export states a signed amount, which is kept:
// a withholding returned or a fee refunded is a credit, and the kind's
// sign would book it as a second charge. A statement's figure of the
// same kind is a magnitude and takes the kind's sign.
func TestWebSignedKeepsTheExportsSign(t *testing.T) {
	dec := func(s string) *canonical.Decimal {
		d, err := canonical.NewDecimalFromString(s)
		if err != nil {
			t.Fatal(err)
		}
		return &d
	}
	for _, c := range []struct {
		source, silverKind string
		kind               canonical.TxKind
		amount, want       string
	}{
		{sourceTxHistoryJSON, "NRA Tax Adj", canonical.TxKindTax, "12.00", "12"},
		{sourceTxHistoryJSON, "NRA Tax Adj", canonical.TxKindTax, "-12.00", "-12"},
		{sourceTxHistoryJSON, "ADR Mgmt Fee", canonical.TxKindFee, "1.50", "1.5"},
		{sourceTxHistoryJSON, "Buy", canonical.TxKindBuy, "-600.50", "-600.5"},
		{sourceStatementPDF, "Tax", canonical.TxKindTax, "12.00", "-12"},
		{sourceThirdPartyDistribution, "Transfer Out", canonical.TxKindTransferOut, "100.00", "-100"},
	} {
		got := webSigned(c.source, c.silverKind, c.kind, dec(c.amount))
		if got == nil || got.String() != c.want {
			t.Errorf("webSigned(%s, %s, %s) = %v, want %s", c.source, c.silverKind, c.amount, got, c.want)
		}
	}
}

// The words of the statement parsers and of the export that webKind
// reads by more than the kind: a reinvestment's dividend side, the
// withholding a statement prints under "Dividend", the corporate actions
// in the statements' spelling, and a short sale.
func TestWebKindReadsTheRowsOwnWords(t *testing.T) {
	in, out := canonical.NewDecimalFromInt(50), canonical.NewDecimalFromInt(-50)
	for _, c := range []struct {
		kind, action, description string
		amount                    *canonical.Decimal
		want                      canonical.TxKind
	}{
		// A legacy statement files both sides of a reinvestment under
		// "Reinvest"; the description leads with the phrase, a footnote
		// letter glued to it or not.
		{"Reinvest", "Reinvest", "Div For Reinvest EXAMPLE FUND: XMPL", &in, canonical.TxKindDividend},
		{"Reinvest", "Reinvest", "Div For ReinvestX EXAMPLE FUND: XMPL", &in, canonical.TxKindDividend},
		{"Reinvest", "Reinvest", "Reinvested Shares EXAMPLE FUND: XMPL", &out, canonical.TxKindBuy},
		{"Reinvest", "Reinvest", "Reinvestment Adjustment EXAMPLE FUND: XMPL", &out, canonical.TxKindBuy},
		// The newer statements print the phrase as the action.
		{"Reinvestment", "DivForReinvest", "EXAMPLE FUND", &in, canonical.TxKindDividend},
		{"Reinvestment", "ReinvestedShares", "EXAMPLE FUND", &out, canonical.TxKindBuy},
		{"Reinvest Shares", "Reinvest Shares", "EXAMPLE FUND", &out, canonical.TxKindBuy},
		// Withholding under the dividend category.
		{"Dividend", "NRATax", "EXAMPLE FUND", &out, canonical.TxKindTax},
		{"Dividend", "NRA Tax", "EXAMPLE FUND", &out, canonical.TxKindTax},
		{"Dividend", "CashDividend", "EXAMPLE FUND", &in, canonical.TxKindDividend},
		{"Dividend", "Dividend", "Cash Dividend EXAMPLE FUND: XMPL", &in, canonical.TxKindDividend},
		// Corporate actions as the statements spell them.
		{"Spin-Off", "Spin-Off", "Spin-Off EXAMPLE INC", nil, canonical.TxKindCorporateAction},
		{"Spin-off", "Spin-off", "EXAMPLE INC", nil, canonical.TxKindCorporateAction},
		{"Merger", "Merger", "Merger EXAMPLE INC", &in, canonical.TxKindCorporateAction},
		{"Sell Short", "Sell Short", "EXAMPLE INC", &in, canonical.TxKindSell},
	} {
		if got := webKind(c.kind, c.action, c.amount, &c.description, ""); got != c.want {
			t.Errorf("webKind(%q, action %q, %q) = %q, want %q", c.kind, c.action, c.description, got, c.want)
		}
	}
}

// Every kind word the statement parsers of the schwab-web collector
// write (stmt_legacy.py's phrases, stmt_2025.py's categories) has a
// canonical kind, but for the two that state neither an asset nor a
// direction and the catch-all, which reads by description.
func TestWebKindCoversTheStatementVocabulary(t *testing.T) {
	mayFallThrough := map[string]bool{"Adjustment": true, "Distribution": true, "Unknown": true}
	in := canonical.NewDecimalFromInt(50)
	for _, word := range []string{
		"Reinvest", "Reinvestment", "Dividend", "Interest", "Split", "Deposit", "Withdrawal",
		"Transfer", "Journal", "Spin-Off", "Merger", "Tax", "Purchase", "Sale", "Redemption",
		"Distribution", "Exchange", "Adjustment", "Fee", "Unknown",
	} {
		got := webKind(word, "", &in, nil, "")
		if (got == canonical.TxKindOther) != mayFallThrough[word] {
			t.Errorf("webKind(%q) = %q; falls through = %v, want %v", word, got,
				got == canonical.TxKindOther, mayFallThrough[word])
		}
	}
}

// A statement or an export loaded late adds rows dated before the
// watermark. The web window with changes reaches the first transaction,
// so the load re-emits them. The 1099-B rows still widen nothing.
func TestWebChangeWindowReachesALateRow(t *testing.T) {
	f := newMergedFixture(t)
	early, late, dump1, dump2 := utcDay("2019-05-01"), utcDay("2021-03-03"), utcDay("2024-01-10"), utcDay("2024-02-10")
	if _, err := f.web.Exec(`
        INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES (?3, 1, '/x/1'), (?4, 1, '/x/2');
        INSERT INTO transactions(activity_id, timestamp, account_external_id, kind, instrument_key,
            source, source_sha256, payload, amount) VALUES
            ('LATE',  ?2, '5678', 'Buy',  'VTI', 'statement_pdf', 'sha-s', '{"amount":-100}', '-100'),
            ('F-OLD', ?1, '5678', 'Sale', NULL,  'form_1099b',    'sha-f', '{"tax_year":2019}', NULL);
    `, early, late, dump1, dump2); err != nil {
		t.Fatalf("seed: %v", err)
	}
	w, err := (&webReader{db: f.web}).ChangeWindow(context.Background(), dump1)
	if err != nil {
		t.Fatal(err)
	}
	if !w.HasChanges || w.Start != late || w.End != dump2 {
		t.Errorf("window = %+v, want [%d, %d]: from the first ledger row to the new dump", w, late, dump2)
	}
}

// TestSpliceSpanReachesPastTheAPICutoff: the api cutoff drops the JSON
// export's later rows, so the span has to be told where the export ends.
// A trade's statement copy, dated by settlement a day after its JSON
// copy, then falls inside the span instead of just past it.
func TestSpliceSpanReachesPastTheAPICutoff(t *testing.T) {
	const pdf, js = sourceStatementPDF, sourceTxHistoryJSON
	in := []builtWebTx{
		wtx("j-trade", js, canonical.TxKindBuy, "A", 100, -500),
		wtx("p-settle", pdf, canonical.TxKindBuy, "A", 101, -500),
	}
	if got := builtIDs(spliceNonExternalToJSON(in, nil)); !got["p-settle"] {
		t.Fatalf("without the export's end the settle-dated copy is past the span and kept: %v", got)
	}
	got := builtIDs(spliceNonExternalToJSON(in, map[string]int64{"A": 120}))
	if got["p-settle"] || !got["j-trade"] {
		t.Errorf("with the export reaching day 120 the statement copy should go: %v", got)
	}
}

// The web change number is the one ChangeWindow advances to: a statement
// period end later than every dump and transaction widens the snapshot
// range but leaves the change number, so the silver reads as up to date
// once loaded.
func TestWebChangeNumberIgnoresHistoricalPeriodEnds(t *testing.T) {
	f := newMergedFixture(t)
	dump, periodEnd := utcDay("2024-01-10"), utcDay("2024-01-31")
	if _, err := f.web.Exec(`
        INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES (?1, 1, '/x/1');
        INSERT INTO historical_cash_balances(period_end, period_start, account_external_id, currency_iso,
                                             opening_balance, closing_balance, source_sha256, payload) VALUES
            (?2, ?1, '5678', 'USD', 1, 2, 'sha-s', '{}');
    `, dump, periodEnd); err != nil {
		t.Fatalf("seed: %v", err)
	}
	r := &webReader{db: f.web}
	ctx := context.Background()

	s, err := r.Status(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if s.LatestSnapshotAt != periodEnd {
		t.Errorf("LatestSnapshotAt = %d, want the period end %d", s.LatestSnapshotAt, periodEnd)
	}
	w, err := r.ChangeWindow(ctx, -1)
	if err != nil {
		t.Fatal(err)
	}
	if s.LatestChangeNumber != w.NewChangeNumber || w.NewChangeNumber != dump {
		t.Errorf("change number = %d, window advances to %d; want both the dump %d",
			s.LatestChangeNumber, w.NewChangeNumber, dump)
	}
}

// The web window starts at the earliest of the new dumps and the new
// transactions, whichever of the two comes first.
func TestWebChangeWindowStartsAtTheEarliestNewRow(t *testing.T) {
	f := newMergedFixture(t)
	dump, trade := utcDay("2024-01-10"), utcDay("2024-01-20")
	if _, err := f.web.Exec(`
        INSERT INTO dump_runs(snapshot_at, silver_schema_version, run_dir) VALUES (?1, 1, '/x/1');
        INSERT INTO transactions(activity_id, timestamp, account_external_id, kind, instrument_key,
            source, source_sha256, payload, amount) VALUES
            ('T1', ?2, '5678', 'Buy', 'VTI', 'statement_pdf', 'sha-s', '{"amount":-100}', '-100');
    `, dump, trade); err != nil {
		t.Fatalf("seed: %v", err)
	}
	w, err := (&webReader{db: f.web}).ChangeWindow(context.Background(), -1)
	if err != nil {
		t.Fatal(err)
	}
	if !w.HasChanges || w.Start != dump || w.End != trade {
		t.Errorf("window = %+v, want [%d, %d] with changes", w, dump, trade)
	}
}
