package swissquote

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

func (c *Connection) Transactions(ctx context.Context, w canonical.Window) (silver.TransactionStream, error) {
	if !w.HasChanges {
		return silver.NewTransactionStream(canonical.TransactionBatch{}), nil
	}

	// CAST(net_amount AS VARCHAR) preserves precision on the way
	// out: SQLite stores it as REAL (IEEE 754 double), so it is read
	// as text for exact decimal arithmetic in canonical types. The
	// trade figures are read the same way where silver states them
	// (v6); an older silver's are read from the payload.
	q := `
SELECT account_external_id, occurred_at, transaction_type,
       isin, symbol, currency, CAST(net_amount AS VARCHAR), ` +
		silver.ColumnOr(c.schema.tradeFigures, "CAST(quantity AS VARCHAR)", "CAST(unit_price AS VARCHAR)") + `,
       payload
  FROM transactions
 WHERE occurred_at BETWEEN ? AND ?`

	out := canonical.TransactionBatch{}
	if err := silver.ScanRows(ctx, c.db, "swissquote Transactions", q, func(rows *sql.Rows) error {
		var (
			extID, txType, currency, payload string
			isin, symbol                     sql.NullString
			occurredAt                       int64
			netAmountStr                     string
			qty, price                       *canonical.Decimal
		)
		if err := rows.Scan(&extID, &occurredAt, &txType, &isin, &symbol, &currency, &netAmountStr,
			silver.Dec(&qty, silver.DecText), silver.Dec(&price, silver.DecText), &payload); err != nil {
			return fmt.Errorf("swissquote Transactions scan: %w", err)
		}
		netDec, err := canonical.NewDecimalFromString(netAmountStr)
		if err != nil {
			return fmt.Errorf("swissquote Transactions parse net_amount %q: %w", netAmountStr, err)
		}

		kind := kindFor(txType)
		tx := canonical.TransactionChange{
			TransactionExternalID: syntheticTxID(extID, occurredAt, txType,
				symbol.String, currency, netDec),
			OccurredAt:        occurredAt,
			AccountExternalID: extID,
			Kind:              kind,
			Currency:          currency,
			// The export's net amount is signed as the cash the
			// account gained, and gold keeps it as stated.
			NetAmount:   &netDec,
			Description: silver.StrPtrIfNonEmpty(narrative(txType, payload)),
			// The bank's own booking type, as UBS's rows carry theirs: a
			// row whose narrative is nothing more is filing-only, and a
			// rule can read it.
			ProviderCategory: silver.StrPtrIfNonEmpty(txType),
			Payload:          json.RawMessage(payload),
		}

		if isin.Valid && isin.String != "" {
			s := isin.String
			tx.InstrumentExternalID = &s
		} else if symbol.Valid && symbol.String != "" {
			// Fall back to symbol if ISIN is missing — Swissquote
			// often omits ISIN for cash-only rows; symbol is then
			// also empty, which means InstrumentExternalID stays
			// nil (cash event).
			s := symbol.String
			tx.InstrumentExternalID = &s
		}

		// A trade's quantity and price. A bond's price is in percent
		// of nominal, as printed: 101.25 for "101.25 %".
		if !c.schema.tradeFigures {
			qty, price = payloadTradeFields(payload)
		}
		tx.Quantity, tx.Price = qty, price

		out.Transactions = append(out.Transactions, tx)
		return nil
	}, w.Start, w.End); err != nil {
		return nil, err
	}
	distinctTxIDs(out.Transactions)
	return silver.NewTransactionStream(out), nil
}

// narrative is the row's narrative for gold: the booking type, which is
// the movement ("Custody Fees", "Dividend", "Payment"), then the
// security's name where the row names one — the fidelity adapter's
// action-then-security reading. The export carries nothing else a reader
// could use.
func narrative(txType, payload string) string {
	var p struct {
		Name string `json:"name"`
	}
	_ = json.Unmarshal([]byte(payload), &p)
	return strings.TrimSpace(strings.TrimSpace(txType) + " " + strings.TrimSpace(p.Name))
}

// payloadTradeFields reads a trade's quantity and unit price from the
// payload of a silver that predates their columns: the export's cells
// as printed, each nil where it states no number. A bond's price ends in
// " %" (percent of nominal); the sign is cut. A decimal comma reads as a
// point, as the loader reads it.
func payloadTradeFields(payload string) (quantity, price *canonical.Decimal) {
	var p struct {
		Quantity  json.RawMessage `json:"quantity"`
		UnitPrice json.RawMessage `json:"unit_price"`
	}
	if err := json.Unmarshal([]byte(payload), &p); err != nil {
		return nil, nil
	}
	return payloadFigure(p.Quantity), payloadFigure(p.UnitPrice)
}

// payloadFigure is one payload cell, a JSON number or string, as a
// decimal.
func payloadFigure(raw json.RawMessage) *canonical.Decimal {
	s := strings.TrimSpace(string(raw))
	if unquoted, err := strconv.Unquote(s); err == nil {
		s = unquoted
	}
	s = strings.TrimSpace(strings.TrimSuffix(strings.TrimSpace(s), "%"))
	d, err := canonical.NewDecimalFromString(strings.ReplaceAll(s, ",", "."))
	if err != nil {
		return nil
	}
	return &d
}
