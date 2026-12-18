package carta

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strconv"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// A fund reports its first NAV on its first capital-account statement, which
// can follow its first capital call by years. Until then the interest has no
// valuation of its own, and leaving it out of the portfolio would book every
// call as a loss in the period it was paid and the first NAV as a gain. So
// until a fund's first NAV the interest is carried at the capital paid in,
// less any capital paid back, and the first NAV then marks it. Its book value
// is the capital paid in, gross of any paid back, as on a NAV row.

// statesNAV is the filter of the fund_metrics rows that state a NAV. Only
// those value the fund: a row with commitment and calls alone neither ends
// the carry nor sets a value (capital.go reads every row).
const statesNAV = `net_asset_value IS NOT NULL AND net_asset_value <> ''`

// fundFlow is one fund cash event: positive for capital called, negative for
// capital distributed.
type fundFlow struct {
	at  int64
	net float64
}

// fundBook is one fund's cash events, oldest first, and the day of its first
// NAV.
type fundBook struct {
	ccy      string
	flows    []fundFlow
	firstNAV int64
	hasNAV   bool
}

// fundLedger maps a fund entity to its book.
type fundLedger map[int64]*fundBook

func (c *Connection) loadFundLedger(ctx context.Context) (fundLedger, error) {
	ledger := fundLedger{}
	if !c.schema.flowAt {
		return ledger, nil
	}
	if err := silver.ScanRows(ctx, c.db, "loadFundLedger", `
SELECT entity_external_id, flow_at, kind, amount, COALESCE(currency, 'USD')
  FROM cash_flows
 WHERE kind IN ('capital_call', 'distribution')
   AND flow_at IS NOT NULL AND amount IS NOT NULL`, func(rows *sql.Rows) error {
		var (
			eid, at   int64
			kind, ccy string
			amount    float64
		)
		if err := rows.Scan(&eid, &at, &kind, &amount, &ccy); err != nil {
			return err
		}
		if kind == "distribution" {
			amount = -amount
		}
		b, ok := ledger[eid]
		if !ok {
			b = &fundBook{ccy: normCcy(ccy)}
			ledger[eid] = b
		}
		b.flows = append(b.flows, fundFlow{at: at, net: amount})
		return nil
	}); err != nil {
		return nil, err
	}

	if err := silver.ScanRows(ctx, c.db, "loadFundLedger", `
SELECT entity_external_id, MIN(snapshot_at)
  FROM fund_metrics
 WHERE `+statesNAV+`
 GROUP BY entity_external_id`, func(navs *sql.Rows) error {
		var eid, at int64
		if err := navs.Scan(&eid, &at); err != nil {
			return err
		}
		if b, ok := ledger[eid]; ok {
			b.firstNAV, b.hasNAV = at, true
		}
		return nil
	}); err != nil {
		return nil, err
	}
	for _, b := range ledger {
		sort.SliceStable(b.flows, func(i, j int) bool { return b.flows[i].at < b.flows[j].at })
	}
	return ledger, nil
}

// carryDates are the days a carried value changes: every fund cash event
// before that fund's first NAV.
func (l fundLedger) carryDates() []int64 {
	var out []int64
	for _, b := range l {
		for _, f := range b.flows {
			if !b.hasNAV || f.at < b.firstNAV {
				out = append(out, f.at)
			}
		}
	}
	return out
}

// carryAt is the fund's carried value at t, capital paid in less capital paid
// back on or before t, and its book value, the capital paid in alone. False
// once the fund has a NAV on or before t, and when nothing is carried.
func (b *fundBook) carryAt(t int64) (value, called float64, ok bool) {
	if b.hasNAV && b.firstNAV <= t {
		return 0, 0, false
	}
	for _, f := range b.flows {
		if f.at > t {
			break
		}
		value += f.net
		if f.net > 0 {
			called += f.net
		}
	}
	value = math.Round(value*100) / 100
	called = math.Round(called*100) / 100
	return value, called, value > 0
}

// acquisitionDate is the day of the fund's first capital call, the day the
// interest was acquired, or nil when the ledger holds no call for it.
func (l fundLedger) acquisitionDate(eid int64) *time.Time {
	b, ok := l[eid]
	if !ok {
		return nil
	}
	for _, f := range b.flows {
		if f.net > 0 {
			return silver.DatePtrFromNullUnix(sql.NullInt64{Int64: f.at, Valid: true})
		}
	}
	return nil
}

// appendFundCarryAt adds the carried position of every fund that has no NAV
// on or before t. It runs after appendFundAt, whose NAV positions it never
// duplicates. Its book value is the capital called, less the basis
// distributed in kind by t (inKind).
func appendFundCarryAt(t int64, acct string, ledger fundLedger, inKind *silver.InKind, h *held) error {
	ids := make([]int64, 0, len(ledger))
	for eid := range ledger {
		ids = append(ids, eid)
	}
	sort.Slice(ids, func(i, j int) bool { return ids[i] < ids[j] })
	for _, eid := range ids {
		if _, placed := h.active[eid]; placed {
			continue
		}
		b := ledger[eid]
		v, called, ok := b.carryAt(t)
		if !ok {
			continue
		}
		carried, err := canonical.NewDecimalFromString(strconv.FormatFloat(v, 'f', 2, 64))
		if err != nil {
			return fmt.Errorf("appendFundCarryAt: %w", err)
		}
		book, err := canonical.NewDecimalFromString(strconv.FormatFloat(called, 'f', 2, 64))
		if err != nil {
			return fmt.Errorf("appendFundCarryAt: %w", err)
		}
		payload, err := json.Marshal(map[string]string{
			"valuation_basis": "called_capital",
			"called_capital":  carried.String(),
		})
		if err != nil {
			return err
		}
		reduced, basis, extra := inKind.BookValue(positionKey(eid), t, &book, fundCarryBasis)
		instKey := instrumentID(eid)
		pos := canonical.PositionChange{
			SnapshotAt:           t,
			AccountExternalID:    acct,
			PositionKey:          positionKey(eid),
			InstrumentExternalID: &instKey,
			AssetClass:           canonical.AssetClassPrivateEquity,
			Vehicle:              canonical.VehicleFund,
			Currency:             b.ccy,
			MarketValue:          &carried,
			AcquisitionDate:      ledger.acquisitionDate(eid),
			Payload:              silver.PayloadWith(string(payload), extra),
		}
		pos.SetBookValue(reduced, basis)
		h.place(eid, b.ccy, canonical.AssetClassPrivateEquity, canonical.VehicleFund, pos)
	}
	return nil
}
