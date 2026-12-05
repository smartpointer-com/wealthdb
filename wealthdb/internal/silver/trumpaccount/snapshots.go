package trumpaccount

import (
	"context"
	"database/sql"
	"encoding/json"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

func (c *Connection) Snapshots(ctx context.Context, w canonical.Window) (silver.SnapshotStream, error) {
	if !w.HasChanges {
		return silver.NewSnapshotStream(nil), nil
	}
	times, err := silver.SnapshotTimesOf(ctx, c.db, w, nil, "dump_runs", "accounts", "positions")
	if err != nil {
		return nil, err
	}
	byTime := silver.NewBatches(times)
	for _, step := range []func(context.Context, canonical.Window, silver.Batches) error{
		c.appendAccounts, c.appendInstruments, c.appendHoldings,
	} {
		if err := step(ctx, w, byTime); err != nil {
			return nil, err
		}
	}
	return byTime.Stream(), nil
}

// appendAccounts emits one AccountChange per account per run.
func (c *Connection) appendAccounts(ctx context.Context, w canonical.Window, byTime silver.Batches) error {
	const q = `
SELECT snapshot_at, account_external_id, COALESCE(brokerage_account_type, ''),
       COALESCE(nickname, ''), payload
  FROM accounts
 WHERE snapshot_at BETWEEN ? AND ?`
	return silver.ScanRows(ctx, c.db, "trumpaccount accounts", q, func(rows *sql.Rows) error {
		var (
			snap                                 int64
			acct, accountType, nickname, payload string
		)
		if err := rows.Scan(&snap, &acct, &accountType, &nickname, &payload); err != nil {
			return err
		}
		batch, ok := byTime[snap]
		if !ok {
			return nil
		}
		wrapper := taxWrapperFor(accountType)
		style := canonical.ManagementStyleAutomated
		ccy, name := usd, displayName
		batch.Accounts = append(batch.Accounts, canonical.AccountChange{
			AccountExternalID: acct,
			AccountKind:       canonical.AccountKindBrokerage,
			DisplayName:       &name,
			Nickname:          silver.StrPtrIfNonEmpty(nickname),
			BaseCurrency:      &ccy,
			AccountCategory:   silver.StrPtrIfNonEmpty(accountType),
			TaxWrapper:        &wrapper,
			ManagementStyle:   &style,
			FirstSeenAt:       snap,
			LastSeenAt:        snap,
			Payload:           json.RawMessage(payload),
		})
		return nil
	}, w.Start, w.End)
}

// appendInstruments emits every instrument against every batch, as silver
// keeps one row per instrument. Gold's upsert and its first and last seen
// bounds merge the copies. An instrument a position, an order or a
// dividend names that no run's instrument listing read is emitted with
// what silver knows of it, its symbol at most, so no reference dangles.
func (c *Connection) appendInstruments(ctx context.Context, _ canonical.Window, byTime silver.Batches) error {
	const q = `
SELECT instrument_external_id, COALESCE(symbol, ''), COALESCE(name, ''),
       COALESCE(instrument_type, ''), first_seen_at, last_seen_at, payload
  FROM instruments`
	var instruments []canonical.InstrumentChange
	if err := silver.ScanRows(ctx, c.db, "trumpaccount instruments", q, func(rows *sql.Rows) error {
		var (
			id, symbol, name, kind, payload string
			firstSeen, lastSeen             int64
		)
		if err := rows.Scan(&id, &symbol, &name, &kind, &firstSeen, &lastSeen, &payload); err != nil {
			return err
		}
		class, vehicle := taxonomyFor(kind, name)
		ccy := usd
		instruments = append(instruments, canonical.InstrumentChange{
			InstrumentExternalID: id,
			AssetClass:           class,
			Vehicle:              vehicle,
			Symbol:               silver.StrPtrIfNonEmpty(symbol),
			Name:                 silver.StrPtrIfNonEmpty(name),
			Currency:             &ccy,
			FirstSeenAt:          firstSeen,
			LastSeenAt:           lastSeen,
			Payload:              json.RawMessage(payload),
		})
		return nil
	}); err != nil {
		return err
	}
	const unlisted = `
SELECT instrument_external_id, MAX(COALESCE(symbol, ''))
  FROM (SELECT instrument_external_id, symbol FROM positions
        UNION ALL SELECT instrument_external_id, NULL FROM orders
        UNION ALL SELECT instrument_external_id, NULL FROM dividends)
 WHERE instrument_external_id IS NOT NULL
   AND instrument_external_id NOT IN (SELECT instrument_external_id FROM instruments)
 GROUP BY instrument_external_id`
	var missing [][2]string
	if err := silver.ScanRows(ctx, c.db, "trumpaccount unlisted instruments", unlisted, func(rows *sql.Rows) error {
		var id, symbol string
		if err := rows.Scan(&id, &symbol); err != nil {
			return err
		}
		missing = append(missing, [2]string{id, symbol})
		return nil
	}); err != nil {
		return err
	}
	for snap, batch := range byTime {
		batch.Instruments = append(batch.Instruments, instruments...)
		for _, m := range missing {
			class, vehicle := taxonomyFor("", "")
			ccy := usd
			batch.Instruments = append(batch.Instruments, canonical.InstrumentChange{
				InstrumentExternalID: m[0],
				AssetClass:           class,
				Vehicle:              vehicle,
				Symbol:               silver.StrPtrIfNonEmpty(m[1]),
				Currency:             &ccy,
				FirstSeenAt:          snap,
				LastSeenAt:           snap,
			})
		}
	}
	return nil
}

// holdings is one run's holdings of one account, as appendHoldings reads
// them.
type holdings struct {
	mark      accountMark
	read      bool
	positions []canonical.PositionChange
}

// appendHoldings emits each run's holdings of each account: its
// positions, valued by the account's value (marks.go), and its cash.
// They are emitted together or not at all. A run that did not read the
// account's positions, or could not value them, emits neither, and gold
// carries the account's last holdings. Its cash alone would read as the
// whole account, and end the positions of an account a sibling's
// holdings re-cover (docs/DESIGN.md §10.7). The cost is bookValue's.
func (c *Connection) appendHoldings(ctx context.Context, w canonical.Window, byTime silver.Batches) error {
	moves, err := c.accountMoves(ctx)
	if err != nil {
		return err
	}
	const q = `
SELECT a.snapshot_at, a.account_external_id, a.positions_read, a.portfolio_cash,
       v.value, COALESCE(v.valued_at, 0), v.last_bar_value, COALESCE(v.last_bar_at, 0),
       p.instrument_external_id, COALESCE(i.instrument_type, ''), COALESCE(i.name, ''),
       p.quantity, p.clearing_cost_basis, p.clearing_running_quantity,
       p.average_buy_price, p.payload
  FROM accounts a
  LEFT JOIN account_values v
         ON v.snapshot_at = a.snapshot_at AND v.account_external_id = a.account_external_id
  LEFT JOIN positions p
         ON p.snapshot_at = a.snapshot_at AND p.account_external_id = a.account_external_id
  LEFT JOIN instruments i ON i.instrument_external_id = p.instrument_external_id
 WHERE a.snapshot_at BETWEEN ? AND ?
 ORDER BY a.snapshot_at, a.account_external_id, p.instrument_external_id`
	var (
		h       holdings
		started bool
	)
	flush := func() {
		if !started || !h.read {
			return
		}
		positions, ok := h.mark.value(h.positions)
		batch, inWindow := byTime[h.mark.snapshotAt]
		if !ok || !inWindow {
			return
		}
		batch.Positions = append(batch.Positions, positions...)
		batch.CashBalances = append(batch.CashBalances, canonical.CashBalanceChange{
			SnapshotAt:        h.mark.snapshotAt,
			AccountExternalID: h.mark.account,
			Currency:          usd,
			BalanceKind:       canonical.BalanceKindCurrent,
			Amount:            *h.mark.cash,
		})
	}
	if err := silver.ScanRows(ctx, c.db, "trumpaccount holdings", q, func(rows *sql.Rows) error {
		var (
			snap, read, valuedAt, barAt    int64
			acct, kind, name               string
			inst, payload                  sql.NullString
			cash, total, bar               *canonical.Decimal
			qty, basis, basisQty, avgPrice *canonical.Decimal
		)
		if err := rows.Scan(&snap, &acct, &read, silver.Dec(&cash, silver.DecText),
			silver.Dec(&total, silver.DecText), &valuedAt, silver.Dec(&bar, silver.DecText), &barAt,
			&inst, &kind, &name,
			silver.Dec(&qty, silver.DecText), silver.Dec(&basis, silver.DecText),
			silver.Dec(&basisQty, silver.DecText), silver.Dec(&avgPrice, silver.DecText),
			&payload); err != nil {
			return err
		}
		if !started || snap != h.mark.snapshotAt || acct != h.mark.account {
			flush()
			started = true
			h = holdings{read: read != 0, mark: accountMark{
				snapshotAt: snap, account: acct, total: total, valuedAt: valuedAt,
				barValue: bar, barAt: barAt, cash: cash,
			}.atLastBar(moves)}
		}
		if !inst.Valid {
			return nil
		}
		id := inst.String
		class, vehicle := taxonomyFor(kind, name)
		p := canonical.PositionChange{
			SnapshotAt:           snap,
			AccountExternalID:    acct,
			PositionKey:          id,
			InstrumentExternalID: &id,
			AssetClass:           class,
			Vehicle:              vehicle,
			Currency:             usd,
			Quantity:             qty,
			Payload:              json.RawMessage(payload.String),
		}
		if book, stamp := bookValue(qty, basis, basisQty, avgPrice); book != nil {
			p.SetBookValue(book, stamp)
		}
		h.positions = append(h.positions, p)
		return nil
	}, w.Start, w.End); err != nil {
		return err
	}
	flush()
	return nil
}

// bookValue is a position's cost, with its stamp: the clearing cost basis
// it states, where the quantity that basis is for is the quantity held;
// else the quantity at the average buy price. Nil where neither is known.
func bookValue(qty, basis, basisQty, avgPrice *canonical.Decimal) (*canonical.Decimal, canonical.Basis) {
	if basis != nil && qty != nil && basisQty != nil && basisQty.Equal(*qty) {
		return basis, statedBasis
	}
	if qty != nil && avgPrice != nil {
		v := qty.Mul(*avgPrice)
		return &v, derivedBasis
	}
	return nil, canonical.Basis{}
}
