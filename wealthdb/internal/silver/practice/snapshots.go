package practice

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// Snapshots yields one batch per day silver states, at the day's last
// second: the accounts, the funds, each account's cash and each
// position.
func (c *Connection) Snapshots(ctx context.Context, w canonical.Window) (silver.SnapshotStream, error) {
	if !w.HasChanges {
		return silver.NewSnapshotStream(nil), nil
	}
	q := fmt.Sprintf(`
SELECT %[1]s FROM balances WHERE %[1]s BETWEEN ?1 AND ?2
UNION ALL SELECT %[1]s FROM positions WHERE %[1]s BETWEEN ?1 AND ?2`, closeAt)
	times, err := silver.SnapshotTimes(ctx, c.db, w, nil, q, w.Start, w.End)
	if err != nil {
		return nil, err
	}
	byTime := silver.NewBatches(times)
	for _, step := range []func(context.Context, canonical.Window, silver.Batches) error{
		c.appendAccounts, c.appendInstruments, c.appendBalances, c.appendPositions,
	} {
		if err := step(ctx, w, byTime); err != nil {
			return nil, err
		}
	}
	return byTime.Stream(), nil
}

// appendAccounts emits every account against every batch, as silver
// keeps one row per account. Gold's upsert and its first and last seen
// bounds merge the copies.
func (c *Connection) appendAccounts(ctx context.Context, _ canonical.Window, byTime silver.Batches) error {
	const q = `SELECT account_id, name, type, currency, payload FROM accounts`
	return silver.ScanRows(ctx, c.db, "practice accounts", q, func(rows *sql.Rows) error {
		var id, name, accountType, ccy, payload string
		if err := rows.Scan(&id, &name, &accountType, &ccy, &payload); err != nil {
			return err
		}
		wrapper, style := canonical.TaxWrapperTaxablePersonal, canonical.ManagementStyleSelfDirected
		for snap, batch := range byTime {
			batch.Accounts = append(batch.Accounts, canonical.AccountChange{
				AccountExternalID: id,
				AccountKind:       accountKindFor(accountType),
				DisplayName:       &name,
				BaseCurrency:      &ccy,
				AccountCategory:   &accountType,
				TaxWrapper:        &wrapper,
				ManagementStyle:   &style,
				FirstSeenAt:       snap,
				LastSeenAt:        snap,
				Payload:           json.RawMessage(payload),
			})
		}
		return nil
	})
}

// appendInstruments emits every fund against every batch, as silver
// keeps one row per fund. A fund is in the currency of the account that
// holds it.
func (c *Connection) appendInstruments(ctx context.Context, _ canonical.Window, byTime silver.Batches) error {
	const q = `
SELECT s.security_id, s.name, s.type,
       COALESCE((SELECT a.currency FROM positions p JOIN accounts a ON a.account_id = p.account_id
                  WHERE p.security_id = s.security_id LIMIT 1), ''),
       s.payload
  FROM securities s`
	return silver.ScanRows(ctx, c.db, "practice securities", q, func(rows *sql.Rows) error {
		var id, name, fundType, ccy, payload string
		if err := rows.Scan(&id, &name, &fundType, &ccy, &payload); err != nil {
			return err
		}
		class, vehicle := taxonomyFor(fundType)
		for snap, batch := range byTime {
			batch.Instruments = append(batch.Instruments, canonical.InstrumentChange{
				InstrumentExternalID: id,
				AssetClass:           class,
				Vehicle:              vehicle,
				Symbol:               &id,
				Name:                 &name,
				Currency:             silver.StrPtrIfNonEmpty(ccy),
				FirstSeenAt:          snap,
				LastSeenAt:           snap,
				Payload:              json.RawMessage(payload),
			})
		}
		return nil
	})
}

// appendBalances emits each account's cash at each day's close.
func (c *Connection) appendBalances(ctx context.Context, w canonical.Window, byTime silver.Batches) error {
	q := `
SELECT b.` + closeAt + `, b.account_id, a.currency, b.balance, b.payload
  FROM balances b JOIN accounts a ON a.account_id = b.account_id
 WHERE b.` + closeAt + ` BETWEEN ? AND ?`
	return silver.ScanRows(ctx, c.db, "practice balances", q, func(rows *sql.Rows) error {
		var (
			snap               int64
			acct, ccy, payload string
			amount             *canonical.Decimal
		)
		if err := rows.Scan(&snap, &acct, &ccy, silver.Dec(&amount, silver.DecText), &payload); err != nil {
			return err
		}
		if amount == nil {
			return fmt.Errorf("account %s: a balance that is no number", acct)
		}
		batch := byTime.At(snap)
		batch.CashBalances = append(batch.CashBalances,
			silver.CashBalance(snap, acct, ccy, canonical.BalanceKindClosing, *amount, payload))
		return nil
	}, w.Start, w.End)
}

// appendPositions emits each fund an account holds at each day's close:
// the units, their value at the day's price, and the cost the bank
// states for them.
func (c *Connection) appendPositions(ctx context.Context, w canonical.Window, byTime silver.Batches) error {
	q := `
SELECT p.` + closeAt + `, p.account_id, p.security_id, COALESCE(s.type, ''), a.currency,
       p.quantity, p.market_value, p.cost_basis, p.payload
  FROM positions p
  JOIN accounts a ON a.account_id = p.account_id
  LEFT JOIN securities s ON s.security_id = p.security_id
 WHERE p.` + closeAt + ` BETWEEN ? AND ?`
	return silver.ScanRows(ctx, c.db, "practice positions", q, func(rows *sql.Rows) error {
		var (
			snap                              int64
			acct, id, fundType, ccy, payload  string
			quantity, marketValue, statedCost *canonical.Decimal
		)
		if err := rows.Scan(&snap, &acct, &id, &fundType, &ccy,
			silver.Dec(&quantity, silver.DecText), silver.Dec(&marketValue, silver.DecText),
			silver.Dec(&statedCost, silver.DecText), &payload); err != nil {
			return err
		}
		class, vehicle := taxonomyFor(fundType)
		position := canonical.PositionChange{
			SnapshotAt:           snap,
			AccountExternalID:    acct,
			PositionKey:          id,
			InstrumentExternalID: &id,
			AssetClass:           class,
			Vehicle:              vehicle,
			Currency:             ccy,
			Quantity:             quantity,
			MarketValue:          marketValue,
			Payload:              json.RawMessage(payload),
		}
		position.SetBookValue(statedCost, statedBasis)
		batch := byTime.At(snap)
		batch.Positions = append(batch.Positions, position)
		return nil
	}, w.Start, w.End)
}
