package trumpaccount

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// The instant each kind of row is booked at: an order at its last fill, a
// transfer when it completed, a dividend when it was paid.
const (
	orderAt    = "COALESCE(last_transaction_at, updated_at, created_at)"
	transferAt = "COALESCE(completed_at, updated_at, created_at)"
	dividendAt = "COALESCE(paid_at, CAST(strftime('%s', payable_date) AS INTEGER))"
)

// The rows that book a transaction, which the clock's ledger ranges read
// too: an order that filled, a completed transfer, a paid dividend.
const (
	orderBooked    = "CAST(cumulative_quantity AS REAL) > 0"
	transferBooked = "state = 'completed'"
	dividendBooked = "state IN ('paid', 'reinvested') AND amount IS NOT NULL"
)

// Transactions yields the accounts' ledger:
//
//	an order that filled any quantity   buy (−) or sell (+), its fill
//	a completed transfer                deposit (+) or withdrawal (−)
//	a paid or reinvested dividend       dividend (+)
//
// An order's cash is what it filled for, its fees on top of a buy and
// out of a sale; a fill that states neither its notional nor its price
// keeps its kind and quantity with no amount. An order of another side,
// or a transfer that names no direction, is `other` with the raw row in
// its payload. An order that filled nothing, a transfer that has not
// completed and a dividend not yet paid moved no money and are left out.
// A transfer between two of the login's accounts is one transaction on
// each, its id suffixed with the account.
func (c *Connection) Transactions(ctx context.Context, w canonical.Window) (silver.TransactionStream, error) {
	if !w.HasChanges {
		return silver.NewTransactionStream(canonical.TransactionBatch{}), nil
	}
	var out canonical.TransactionBatch
	for _, read := range []func(context.Context, canonical.Window, *canonical.TransactionBatch) error{
		c.orders, c.transfers, c.dividends,
	} {
		if err := read(ctx, w, &out); err != nil {
			return nil, err
		}
	}
	return silver.NewTransactionStream(out), nil
}

func (c *Connection) orders(ctx context.Context, w canonical.Window, out *canonical.TransactionBatch) error {
	q := `
SELECT order_external_id, account_external_id, COALESCE(instrument_external_id, ''),
       COALESCE(side, ''), cumulative_quantity, average_price, executed_notional,
       fees, COALESCE(currency, '` + usd + `'), ` + orderAt + `, payload
  FROM orders
 WHERE ` + orderBooked + `
   AND ` + orderAt + ` BETWEEN ? AND ?`
	return silver.ScanRows(ctx, c.db, "trumpaccount orders", q, func(rows *sql.Rows) error {
		var (
			id, acct, inst, side, ccy, payload string
			at                                 int64
			qty, price, notional, fees         *canonical.Decimal
		)
		if err := rows.Scan(&id, &acct, &inst, &side,
			silver.Dec(&qty, silver.DecText), silver.Dec(&price, silver.DecText),
			silver.Dec(&notional, silver.DecText), silver.Dec(&fees, silver.DecText),
			&ccy, &at, &payload); err != nil {
			return err
		}
		tx := canonical.TransactionChange{
			TransactionExternalID: id,
			OccurredAt:            at,
			AccountExternalID:     acct,
			InstrumentExternalID:  silver.StrPtrIfNonEmpty(inst),
			Kind:                  canonical.TxKindOther,
			Currency:              ccy,
			Quantity:              qty,
			Price:                 price,
			Payload:               json.RawMessage(payload),
		}
		if notional == nil && price != nil {
			v := qty.Mul(*price)
			notional = &v
		}
		fee := canonical.NewDecimalFromInt(0)
		if fees != nil {
			fee = *fees
		}
		switch side {
		case "buy":
			tx.Kind = canonical.TxKindBuy
			if notional != nil {
				gross, net := notional.Neg(), notional.Add(fee).Neg()
				tx.GrossAmount, tx.NetAmount = &gross, &net
			}
		case "sell":
			sold := qty.Neg()
			tx.Kind, tx.Quantity = canonical.TxKindSell, &sold
			if notional != nil {
				net := notional.Sub(fee)
				tx.GrossAmount, tx.NetAmount = notional, &net
			}
		}
		out.Transactions = append(out.Transactions, tx)
		return nil
	}, w.Start, w.End)
}

func (c *Connection) transfers(ctx context.Context, w canonical.Window, out *canonical.TransactionBatch) error {
	q := `
SELECT transfer_external_id, account_external_id, COALESCE(flow, ''),
       amount, net_amount, COALESCE(currency, '` + usd + `'), ` + transferAt + `,
       COALESCE(transfer_type, ''), COALESCE(contribution_direction, ''), tax_year,
       payload,
       (SELECT COUNT(*) FROM transfers legs
         WHERE legs.transfer_external_id = transfers.transfer_external_id)
  FROM transfers
 WHERE ` + transferBooked + `
   AND ` + transferAt + ` BETWEEN ? AND ?`
	return silver.ScanRows(ctx, c.db, "trumpaccount transfers", q, func(rows *sql.Rows) error {
		var (
			id, acct, flow, ccy, transferType, direction, payload string
			at, legs                                              int64
			amount, net                                           *canonical.Decimal
			taxYear                                               sql.NullInt64
		)
		if err := rows.Scan(&id, &acct, &flow,
			silver.Dec(&amount, silver.DecText), silver.Dec(&net, silver.DecText),
			&ccy, &at, &transferType, &direction, &taxYear, &payload, &legs); err != nil {
			return err
		}
		if legs > 1 {
			id += ":" + acct
		}
		kind := canonical.TxKindOther
		switch flow {
		case "in":
			kind = canonical.TxKindDeposit
		case "out":
			kind = canonical.TxKindWithdrawal
		}
		if net == nil {
			net = amount
		}
		out.Transactions = append(out.Transactions, canonical.TransactionChange{
			TransactionExternalID: id,
			OccurredAt:            at,
			AccountExternalID:     acct,
			Kind:                  kind,
			Currency:              ccy,
			GrossAmount:           amount,
			NetAmount:             net,
			Description:           describeTransfer(direction, taxYear),
			ProviderCategory:      silver.StrPtrIfNonEmpty(transferType),
			Payload:               json.RawMessage(payload),
		})
		return nil
	}, w.Start, w.End)
}

// describeTransfer reads a transfer's contribution direction as words,
// with the tax year it counts towards: `CONTRIBUTION` in 2026 is
// "Contribution for tax year 2026". The transfer's own description stays
// in the payload, since it may hold the child's name.
func describeTransfer(direction string, taxYear sql.NullInt64) *string {
	if direction == "" {
		return nil
	}
	words := strings.ToLower(strings.ReplaceAll(direction, "_", " "))
	d := strings.ToUpper(words[:1]) + words[1:]
	if taxYear.Valid {
		d += fmt.Sprintf(" for tax year %d", taxYear.Int64)
	}
	return &d
}

func (c *Connection) dividends(ctx context.Context, w canonical.Window, out *canonical.TransactionBatch) error {
	q := `
SELECT dividend_external_id, account_external_id, COALESCE(instrument_external_id, ''),
       amount, withholding, ` + dividendAt + `, payload
  FROM dividends
 WHERE ` + dividendBooked + `
   AND ` + dividendAt + ` BETWEEN ? AND ?`
	return silver.ScanRows(ctx, c.db, "trumpaccount dividends", q, func(rows *sql.Rows) error {
		var (
			id, acct, inst, payload string
			at                      int64
			amount, withheld        *canonical.Decimal
		)
		if err := rows.Scan(&id, &acct, &inst,
			silver.Dec(&amount, silver.DecText), silver.Dec(&withheld, silver.DecText),
			&at, &payload); err != nil {
			return err
		}
		net := *amount
		if withheld != nil {
			net = net.Sub(*withheld)
		}
		out.Transactions = append(out.Transactions, canonical.TransactionChange{
			TransactionExternalID: id,
			OccurredAt:            at,
			AccountExternalID:     acct,
			InstrumentExternalID:  silver.StrPtrIfNonEmpty(inst),
			Kind:                  canonical.TxKindDividend,
			Currency:              usd,
			GrossAmount:           amount,
			NetAmount:             &net,
			Payload:               json.RawMessage(payload),
		})
		return nil
	}, w.Start, w.End)
}
