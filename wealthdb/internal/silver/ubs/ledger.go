package ubs

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// The two cash rails, each read once per connection.
//
// The web ledger (the ubs-web transactions table) and the PSN events
// are read whole by most passes of a load: the folds, the offset veto,
// the dividend records, the corporate actions, the swaps and the
// streams. A connection serves one load over silvers that do not change
// under it, so each rail is read once, in the silver's own row order,
// and its payloads decoded once; every pass walks the rows. An absent
// rail has no rows.

// webRow is one row of the web ledger as every pass reads it: the
// columns, the payload decoded, and the kind and cash the booking type
// and the amount cells give it (webProjectedNet).
type webRow struct {
	webTxRow
	// pl is the payload decoded (decodeWebTxPayload); decoded is false
	// where it does not decode, and pl is then the zero value.
	pl      webTxPayload
	decoded bool
	// pdfBackfill is whether the row is read as a PDF backfill
	// (newWebRow).
	pdfBackfill bool
	// hint is what the kind is classified by (webKindHint); kind, net and
	// signed are webProjectedNet over it.
	hint   string
	kind   canonical.TxKind
	net    canonical.Decimal
	signed *canonical.Decimal
}

// newWebRow decodes and projects one row of the web ledger.
//
// It also says whether the row is read as a PDF backfill, and every pass
// reads that here, because the conservative rule it holds — AN
// UNDECODABLE PAYLOAD IS TREATED AS A BACKFILL — belongs in one place:
// re-spelled per pass it is one edit away from a pass that decodes,
// ignores the failure, and takes the permissive branch on the classifier
// that keeps owner capital from being fabricated.
func newWebRow(row webTxRow) webRow {
	out := webRow{webTxRow: row}
	out.pl, out.decoded = decodeWebTxPayload(row.payload)
	out.pdfBackfill = !out.decoded || isPDFCashBackfill(out.pl)
	statementEra := isStatementEraID(row.txID)
	export := exportCells(statementEra, row.payload)
	out.hint = webKindHint(row.descKind, row.counterparty, export)
	out.kind, out.net, out.signed = webProjectedNet(out.hint, statementEra, export, row.debit, row.credit)
	return out
}

// exportCells reports whether a row's amount cells are the export's,
// signed by the sheet: a row neither reconstructed from a statement nor
// read from a printed document, whose figures are as printed (an
// advice's among them). It reads the source marker off the raw payload,
// not the backfill flag: that flag also covers a payload that does not
// decode, which is conservative for the external gate but says nothing
// of how the cells are signed.
func exportCells(statementEra bool, payload string) bool {
	return !statementEra && !pdfSourced(payload)
}

// pdfSourced reports whether a raw payload carries the PDF archive's
// source marker (a statement or an advice, in either silver's spelling).
// It reads the text, so a payload that does not decode still says where
// it came from.
func pdfSourced(payload string) bool {
	return strings.Contains(payload, sourceStatementPDF) || strings.Contains(payload, sourceAdvicePDF)
}

// ledger is the web ledger, read on the first call; later calls return
// the same rows. A reader with no silver behind it has none.
func (r *webReader) ledger(ctx context.Context) ([]webRow, error) {
	if r == nil || r.db == nil {
		return nil, nil
	}
	return r.rows.Get(func() ([]webRow, error) { return r.readWeb(ctx) })
}

// readWeb is ledger's read.
func (r *webReader) readWeb(ctx context.Context) ([]webRow, error) {
	var out []webRow
	err := silver.ScanRows(ctx, r.db, "ubs-web ledger", `
SELECT transaction_external_id, value_date, booking_date, account_external_id, currency_iso,
       amount_debit, amount_credit, counterparty, description_kind, payload
  FROM transactions`, func(rows *sql.Rows) error {
		var row webTxRow
		if err := rows.Scan(&row.txID, &row.valueDate, &row.bookingDate, &row.account, &row.currency,
			&row.debit, &row.credit, &row.counterparty, &row.descKind, &row.payload); err != nil {
			return fmt.Errorf("ubs-web ledger scan: %w", err)
		}
		out = append(out, newWebRow(row))
		return nil
	})
	return out, err
}

// eachWebRow calls fn on each row of the web ledger, in the silver's
// row order.
func (r *webReader) eachWebRow(ctx context.Context, fn func(*webRow) error) error {
	rows, err := r.ledger(ctx)
	if err != nil {
		return err
	}
	for i := range rows {
		if err := fn(&rows[i]); err != nil {
			return err
		}
	}
	return nil
}

// feedRow is one event of the PSN silver as every pass reads it. A cash
// movement and a trade confirmation also carry their payload decoded
// (decode), and a cash movement the transaction the stream projects it
// to (project).
type feedRow struct {
	eventID, account, kind, payload string
	at                              int64
	currency                        sql.NullString

	// pl is a cash movement's payload decoded; decoded is false where it
	// does not decode. trade is a trade confirmation's payload decoded.
	// err is why the payload of either kind does not decode.
	pl      cashMovementPayload
	decoded bool
	trade   tradeConfirmationPayload
	err     error
	// void is whether a trade confirmation books nothing (voidTrades).
	void bool
	// tx is a cash movement as feedRow.transaction projects it;
	// projected is false where it projects to no transaction with an
	// amount.
	tx        canonical.TransactionChange
	projected bool
}

// psnFeed is the PSN events, in the silver's row order, and the cash
// movements among them.
type psnFeed struct {
	events []feedRow
	cash   []*feedRow
}

// feed is the PSN events, read on the first call; later calls return the
// same rows. A reader with no silver behind it has none.
func (r *psnReader) feed(ctx context.Context) (psnFeed, error) {
	if r == nil || r.db == nil {
		return psnFeed{}, nil
	}
	return r.events.Get(func() (psnFeed, error) { return r.readFeed(ctx) })
}

// readFeed is feed's read.
func (r *psnReader) readFeed(ctx context.Context) (psnFeed, error) {
	var out psnFeed
	err := silver.ScanRows(ctx, r.db, "ubs-psn events", `
SELECT event_external_id, timestamp, account_external_id, kind, currency_iso, payload
  FROM events`, func(rows *sql.Rows) error {
		var row feedRow
		if err := rows.Scan(&row.eventID, &row.at, &row.account, &row.kind, &row.currency, &row.payload); err != nil {
			return fmt.Errorf("ubs-psn events scan: %w", err)
		}
		row.decode()
		out.events = append(out.events, row)
		return nil
	})
	if err != nil {
		return psnFeed{}, err
	}
	for i := range out.events {
		if out.events[i].kind == "cash_movement" {
			out.cash = append(out.cash, &out.events[i])
		}
	}
	voidTrades(out.events)
	return out, nil
}

// decode decodes the payload of a cash movement or a trade confirmation,
// the two kinds the passes read, and projects a cash movement.
func (row *feedRow) decode() {
	switch row.kind {
	case "cash_movement":
		row.err = json.Unmarshal([]byte(row.payload), &row.pl)
		row.decoded = row.err == nil
		row.tx, row.projected = row.projectCash()
	case "trade_confirmation":
		row.err = json.Unmarshal([]byte(row.payload), &row.trade)
	}
}

// projectCash is the cash movement as the transaction stream emits it
// (transaction), before any pass reclassifies it or books it at a
// gross. false for a payload that does not decode or states no amount.
func (row *feedRow) projectCash() (canonical.TransactionChange, bool) {
	if !row.decoded {
		return canonical.TransactionChange{}, false
	}
	tx, err := row.transaction(nil)
	if err != nil || tx.NetAmount == nil {
		return canonical.TransactionChange{}, false
	}
	return tx, true
}

// bookedAccount is the account a cash movement books on: the one its
// decoded payload names, else the event's.
func (row *feedRow) bookedAccount() string {
	if row.decoded && row.pl.Account != "" {
		return row.pl.Account
	}
	return row.account
}

// project is the cash movement as the transaction stream emits it, and
// its decoded payload. Every pass that keys on a feed line reads it
// here, so each reads the account, currency, kind and signed cash the
// stream emits. false where the line projects to no transaction.
func (row *feedRow) project() (canonical.TransactionChange, cashMovementPayload, bool) {
	if !row.projected {
		return canonical.TransactionChange{}, row.pl, false
	}
	return row.tx, row.pl, true
}

// dividendCredit is the row projected (project) where it is a dividend
// line that credits, marked `C`; false for any other line.
func (row *feedRow) dividendCredit() (canonical.TransactionChange, cashMovementPayload, bool) {
	tx, p, ok := row.project()
	if !ok || tx.Kind != canonical.TxKindDividend || p.CreditDebit != "C" {
		return canonical.TransactionChange{}, cashMovementPayload{}, false
	}
	return tx, p, true
}

// eachCashMovement calls fn on each cash movement of the feed, in the
// silver's row order.
func (r *psnReader) eachCashMovement(ctx context.Context, fn func(*feedRow) error) error {
	f, err := r.feed(ctx)
	if err != nil {
		return err
	}
	for _, row := range f.cash {
		if err := fn(row); err != nil {
			return err
		}
	}
	return nil
}
