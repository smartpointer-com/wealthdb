package relevate

import (
	"cmp"
	"context"
	"database/sql"
	"encoding/json"
	"log"
	"slices"

	"github.com/shopspring/decimal"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

func (c *Connection) Snapshots(ctx context.Context, w canonical.Window) (silver.SnapshotStream, error) {
	if !w.HasChanges {
		return silver.NewSnapshotStream(nil), nil
	}
	// Live and historical times merge: a Quartalsbericht date that also
	// has a live dump_run gets one batch, populated by both readers.
	histTimes, err := c.historicalSnapshotTimes(ctx, w)
	if err != nil {
		return nil, err
	}
	times, err := c.snapshotTimesInWindow(ctx, w, histTimes)
	if err != nil {
		return nil, err
	}
	byTime := silver.NewBatches(times)
	if err := c.appendAccounts(ctx, w, byTime); err != nil {
		return nil, err
	}
	if err := c.appendInstruments(ctx, byTime); err != nil {
		return nil, err
	}
	// Cash + positions share a SQL pass: the per-fund market
	// values are derived from each account's securities_balance,
	// so both are read side-by-side per account.
	if err := c.appendPositionsAndCash(ctx, w, byTime); err != nil {
		return nil, err
	}
	// Historical projection from the Quartalsbericht PDFs (silver
	// migration 0002). A silver older than migration 0002 states none;
	// the load names the missing tables (silver.ProbeOptional).
	if err := c.appendHistoricalPositions(ctx, w, byTime); err != nil {
		return nil, err
	}
	if err := c.appendHistoricalCash(ctx, w, byTime); err != nil {
		return nil, err
	}

	return byTime.Stream(), nil
}

// snapshotTimesInWindow unions dump_runs with the content
// tables, plus the extra (historical) times. dump_runs is the
// live-time signal but the content tables drive the batch
// dispatch, so a content row whose snapshot_at differs from its
// dump_run's still gets a batch.
func (c *Connection) snapshotTimesInWindow(ctx context.Context, w canonical.Window, extra []int64) ([]int64, error) {
	return silver.SnapshotTimesOf(ctx, c.db, w, extra,
		"dump_runs", "accounts", "positions", "cash_balances")
}

func (c *Connection) appendAccounts(ctx context.Context, w canonical.Window, byTime map[int64]*canonical.SnapshotBatch) error {
	// Every account is vested_benefits and automated; the package
	// doc gives the mapping.
	const q = `
SELECT snapshot_at, account_external_id, currency_code,
       COALESCE(name, ''),
       COALESCE(product_name, ''),
       payload
  FROM accounts
 WHERE snapshot_at BETWEEN ? AND ?`
	wrapper := canonical.TaxWrapperVestedBenefits
	if err := silver.ScanRows(ctx, c.db, "appendAccounts", q, func(rows *sql.Rows) error {
		var (
			snap                                    int64
			extID, currency, name, product, payload string
		)
		if err := rows.Scan(&snap, &extID, &currency, &name, &product, &payload); err != nil {
			return err
		}
		batch, ok := byTime[snap]
		if !ok {
			return nil
		}
		w := wrapper
		style := canonical.ManagementStyleAutomated
		ccy := currency
		change := canonical.AccountChange{
			AccountExternalID: extID,
			AccountKind:       canonical.AccountKindBrokerage,
			BaseCurrency:      &ccy,
			TaxWrapper:        &w,
			ManagementStyle:   &style,
			FirstSeenAt:       snap,
			LastSeenAt:        snap,
			Payload:           json.RawMessage(payload),
		}
		// Relevate's per-account `name` is the foundation-
		// assigned label (typically the strategy name or a
		// customer-set nickname); use it as DisplayName.
		// product_name ("PensFree" / "Independent") goes to
		// AccountCategory so the strategy family is queryable
		// without parsing the payload.
		if name != "" {
			change.DisplayName = &name
		}
		if product != "" {
			change.AccountCategory = &product
		}
		batch.Accounts = append(batch.Accounts, change)
		return nil
	}, w.Start, w.End); err != nil {
		return err
	}
	return nil
}

func (c *Connection) appendInstruments(ctx context.Context, byTime map[int64]*canonical.SnapshotBatch) error {
	// Relevate's instruments table has no snapshot_at; the most-
	// recent observation is all there is. Emit each instrument
	// against every snapshot in the window so the gold per-column
	// upsert sees consistent data — the loader-side LEAST/GREATEST
	// on first_seen_at / last_seen_at dedups them.
	const q = `
SELECT instrument_external_id,
       COALESCE(isin, ''),
       COALESCE(name, ''),
       COALESCE(asset_class, ''),
       first_seen_at, last_seen_at, payload
  FROM instruments`
	ccy := "CHF"
	instruments, err := silver.Query(ctx, c.db, "appendInstruments", q, func(rows *sql.Rows) (rec canonical.InstrumentChange, err error) {
		var (
			extID, isin, name, rawClass string
			firstSeen, lastSeen         int64
			payload                     string
		)
		if err := rows.Scan(&extID, &isin, &name, &rawClass, &firstSeen, &lastSeen, &payload); err != nil {
			return rec, err
		}
		acNew, veh := taxonomyFor(rawClass, name)
		change := canonical.InstrumentChange{
			InstrumentExternalID: instrumentKey(extID, isin),
			AssetClass:           acNew,
			Vehicle:              veh,
			Currency:             &ccy,
			FirstSeenAt:          firstSeen,
			LastSeenAt:           lastSeen,
			Payload:              json.RawMessage(payload),
		}
		if isin != "" {
			change.ISIN = &isin
			change.Symbol = &isin
		}
		if name != "" {
			change.Name = &name
		}
		return change, nil
	})
	if err != nil {
		return err
	}
	// Emit once per snapshot batch.
	for _, batch := range byTime {
		batch.Instruments = append(batch.Instruments, instruments...)
	}
	return nil
}

// appendPositionsAndCash emits the per-account cash_balance row
// (liquid cash awaiting investment, from silver's `cash` kind)
// and derives per-fund positions by multiplying each fund's
// allocation by the account's securities_balance.
//
// See package doc for why derivation: silver carries target
// allocations, not held quantities. The aggregate
// `securities_balance` from silver equals the sum of the
// derived per-fund market values exactly.
//
// A run that states a securities total above zero and no fund for the
// account (its fund list failed to download) gets one unitemized
// position at that total (appendUnitemized), so the account keeps its
// worth rather than reading as sold.
func (c *Connection) appendPositionsAndCash(ctx context.Context, w canonical.Window, byTime map[int64]*canonical.SnapshotBatch) error {
	// Pull each account's `cash` (liquid) and `securities`
	// (aggregate fund market value) balances in one pivot.
	const balQ = `
SELECT snapshot_at, account_external_id, currency,
       MAX(CASE WHEN balance_kind = 'cash'       THEN amount END) AS cash_amount,
       MAX(CASE WHEN balance_kind = 'securities' THEN amount END) AS securities_amount
  FROM cash_balances
 WHERE snapshot_at BETWEEN ? AND ?
 GROUP BY snapshot_at, account_external_id, currency`
	securitiesByAcct := make(map[acctAt]acctBal)
	if err := silver.ScanRows(ctx, c.db, "appendPositionsAndCash (balances)", balQ, func(rows *sql.Rows) error {
		var (
			snap                   int64
			acct, ccy              string
			cashAmt, securitiesAmt sql.NullFloat64
		)
		if err := rows.Scan(&snap, &acct, &ccy, &cashAmt, &securitiesAmt); err != nil {
			return err
		}
		batch, ok := byTime[snap]
		if !ok {
			return nil
		}
		if cashAmt.Valid {
			amt := decimal.NewFromFloat(cashAmt.Float64)
			batch.CashBalances = append(batch.CashBalances, canonical.CashBalanceChange{
				SnapshotAt:        snap,
				AccountExternalID: acct,
				Currency:          ccy,
				BalanceKind:       canonical.BalanceKindCurrent,
				Amount:            canonical.Decimal(amt),
			})
		}
		if securitiesAmt.Valid {
			securitiesByAcct[acctAt{snap, acct}] = acctBal{
				currency:   ccy,
				securities: decimal.NewFromFloat(securitiesAmt.Float64),
			}
		}
		return nil
	}, w.Start, w.End); err != nil {
		return err
	}

	// Now walk positions; per row, derive market value =
	// securities_balance * allocation.
	itemized := map[acctAt]bool{}
	const posQ = `
SELECT snapshot_at, account_external_id,
       instrument_external_id,
       COALESCE(isin, ''),
       COALESCE(asset_class, ''),
       COALESCE(instrument_name, ''),
       allocation
  FROM positions
 WHERE snapshot_at BETWEEN ? AND ?`
	if err := silver.ScanRows(ctx, c.db, "appendPositionsAndCash (positions)", posQ, func(prows *sql.Rows) error {
		var (
			snap                              int64
			acct, extID, isin, rawClass, name string
			allocation                        sql.NullFloat64
		)
		if err := prows.Scan(&snap, &acct, &extID, &isin, &rawClass, &name, &allocation); err != nil {
			return err
		}
		batch, ok := byTime[snap]
		if !ok {
			return nil
		}
		key := instrumentKey(extID, isin)
		acNew, veh := taxonomyFor(rawClass, name)
		change := canonical.PositionChange{
			SnapshotAt:           snap,
			AccountExternalID:    acct,
			PositionKey:          key,
			InstrumentExternalID: &key,
			AssetClass:           acNew,
			Vehicle:              veh,
		}
		itemized[acctAt{snap, acct}] = true
		if bal, ok := securitiesByAcct[acctAt{snap, acct}]; ok {
			change.Currency = bal.currency
			if allocation.Valid {
				alloc := decimal.NewFromFloat(allocation.Float64)
				mv := canonical.Decimal(bal.securities.Mul(alloc))
				change.MarketValue = &mv
			}
		}
		batch.Positions = append(batch.Positions, change)
		return nil
	}, w.Start, w.End); err != nil {
		return err
	}
	appendUnitemized(byTime, securitiesByAcct, itemized)
	return nil
}

// acctAt is an account at one run.
type acctAt struct {
	snap int64
	acct string
}

// acctBal is an account's securities total at one run.
type acctBal struct {
	currency   string
	securities decimal.Decimal
}

// unitemizedKey is the position key, and the instrument, of an account's
// securities total at a run that lists none of its funds.
const unitemizedKey = "relevate:unitemized"

// appendUnitemized adds one (multi_asset, fund) position, worth the
// stated securities total, for each account a run states a total above
// zero for and no fund. Its payload says the holdings are not itemized.
// The next run that lists the funds replaces it, as any run replaces
// the account's positions whole.
func appendUnitemized(byTime map[int64]*canonical.SnapshotBatch, totals map[acctAt]acctBal, itemized map[acctAt]bool) {
	var missing []acctAt
	for at, bal := range totals {
		if !itemized[at] && bal.securities.IsPositive() {
			missing = append(missing, at)
		}
	}
	if len(missing) == 0 {
		return
	}
	slices.SortFunc(missing, func(a, b acctAt) int {
		return cmp.Or(cmp.Compare(a.snap, b.snap), cmp.Compare(a.acct, b.acct))
	})
	name := "Unitemized holdings"
	withInstrument := map[int64]bool{}
	for _, at := range missing {
		batch, ok := byTime[at.snap]
		if !ok {
			continue
		}
		bal := totals[at]
		key := unitemizedKey
		value := canonical.Decimal(bal.securities)
		batch.Positions = append(batch.Positions, canonical.PositionChange{
			SnapshotAt:           at.snap,
			AccountExternalID:    at.acct,
			PositionKey:          key,
			InstrumentExternalID: &key,
			AssetClass:           canonical.AssetClassMultiAsset,
			Vehicle:              canonical.VehicleFund,
			Currency:             bal.currency,
			MarketValue:          &value,
			Payload:              json.RawMessage(`{"basis":"unitemized"}`),
		})
		if !withInstrument[at.snap] {
			withInstrument[at.snap] = true
			batch.Instruments = append(batch.Instruments, canonical.InstrumentChange{
				InstrumentExternalID: key,
				AssetClass:           canonical.AssetClassMultiAsset,
				Vehicle:              canonical.VehicleFund,
				Name:                 &name,
				FirstSeenAt:          at.snap,
				LastSeenAt:           at.snap,
				Payload:              json.RawMessage(`{}`),
			})
		}
	}
	log.Printf("relevate adapter: %d account run(s) state a securities total and no fund; each counts at that total as one unitemized position", len(missing))
}

// instrumentKey is the identity a security keeps across feeds: its
// ISIN, which the statements name it by too (historical.go), else the
// site's own id, a row number that changes with the site's format.
func instrumentKey(extID, isin string) string {
	if isin != "" {
		return isin
	}
	return extID
}
