package practice

import (
	"context"
	"database/sql"
	"encoding/json"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// Transactions yields the accounts' ledger in one batch, in the bank's
// order:
//
//	Deposit                deposit (+)
//	Payment                withdrawal (−)
//	Interest               interest, signed as stated
//	Transfer               transfer_in (+) or transfer_out (−), by its sign
//	Buy                    buy (−), with the fund, the units and the price
//	Dividend               dividend (+), with the fund
//
// Silver's amounts are signed from the account's side already. They still
// go through ApplyCanonicalSign as a guard. The bank charges no fee and
// withholds no tax, so the gross and the net amount are the same. A type
// the bank adds later is `other`, signed as stated, with the raw row in
// its payload.
func (c *Connection) Transactions(ctx context.Context, w canonical.Window) (silver.TransactionStream, error) {
	if !w.HasChanges {
		return silver.NewTransactionStream(canonical.TransactionBatch{}), nil
	}
	q := `
SELECT t.transaction_id, t.` + bookedAt + `, t.account_id, a.currency, t.type,
       t.description, COALESCE(t.payee, ''), COALESCE(t.category, ''), t.amount,
       COALESCE(t.security_id, ''), t.quantity, t.price, t.payload
  FROM transactions t
  JOIN accounts a ON a.account_id = t.account_id
 WHERE t.` + bookedAt + ` BETWEEN ? AND ?
 ORDER BY 2, t.transaction_id`
	var out canonical.TransactionBatch
	if err := silver.ScanRows(ctx, c.db, "practice transactions", q, func(rows *sql.Rows) error {
		var (
			id, acct, ccy, txType, description, payee string
			category, security, payload               string
			at                                        int64
			amount, quantity, price                   *canonical.Decimal
		)
		if err := rows.Scan(&id, &at, &acct, &ccy, &txType, &description, &payee, &category,
			silver.Dec(&amount, silver.DecText), &security,
			silver.Dec(&quantity, silver.DecText), silver.Dec(&price, silver.DecText), &payload); err != nil {
			return err
		}
		kind := txKindFor(txType, amount)
		signed := canonical.ApplyCanonicalSign(kind, amount)
		out.Transactions = append(out.Transactions, canonical.TransactionChange{
			TransactionExternalID: id,
			OccurredAt:            at,
			AccountExternalID:     acct,
			InstrumentExternalID:  silver.StrPtrIfNonEmpty(security),
			Kind:                  kind,
			Currency:              ccy,
			GrossAmount:           signed,
			NetAmount:             signed,
			Quantity:              quantity,
			Price:                 price,
			Description:           silver.StrPtrIfNonEmpty(description),
			Counterparty:          silver.StrPtrIfNonEmpty(payee),
			ProviderCategory:      silver.StrPtrIfNonEmpty(category),
			Payload:               json.RawMessage(payload),
		})
		return nil
	}, w.Start, w.End); err != nil {
		return nil, err
	}
	return silver.NewTransactionStream(out), nil
}
