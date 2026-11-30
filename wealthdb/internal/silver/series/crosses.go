package series

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// The ECB states every currency against the euro. Gold converts a pair
// directly, else through CHF, else through USD (DESIGN.md §10.6), never
// through the euro, so an ecb silver alone would convert only to and
// from the euro. Beside each stored rate of a currency against the euro,
// the ecb kind therefore emits that currency against the US dollar on
// the same day, from the same fixing:
//
//	C per USD = C per EUR / USD per EUR
//
// Gold then converts any two of the ECB's currencies through USD, and
// the dollar's rates cancel: the result is the euro cross. Silver keeps
// what the ECB published; the crosses exist only in this projection.
const (
	ecbQuote   = "EUR"
	crossPivot = "USD"
	// crossPlaces are the decimal places of a cross: those of gold's
	// fx_rates.mid_rate, DECIMAL(20, 10).
	crossPlaces = 10
)

// crossStream passes on the batches of inner and adds, to each, the
// crosses of its rates against the euro.
type crossStream struct {
	inner silver.SnapshotStream
	db    *sql.DB
	span  canonical.Span
	// pivot is the dollar's rate against the euro by day, read on the
	// first Next for the window's days.
	pivot map[int64]canonical.Decimal
}

// withUSDCrosses adds to inner, the fx_rates stream of an ecb silver,
// each currency's rate against the dollar (crossStream).
func withUSDCrosses(db *sql.DB, w canonical.Window, inner silver.SnapshotStream) silver.SnapshotStream {
	if !w.HasChanges {
		return inner
	}
	return &crossStream{inner: inner, db: db, span: canonical.Span{Start: w.Start, End: w.End}}
}

func (s *crossStream) Close() error { return s.inner.Close() }

func (s *crossStream) Next(ctx context.Context) (canonical.SnapshotBatch, bool, error) {
	if s.pivot == nil {
		pivot, err := s.readPivot(ctx)
		if err != nil {
			return canonical.SnapshotBatch{}, false, err
		}
		s.pivot = pivot
	}
	b, more, err := s.inner.Next(ctx)
	if err != nil {
		return b, more, err
	}
	var crosses []canonical.FxRateChange
	for _, r := range b.FxRates {
		if r.QuoteCurrency != ecbQuote || r.BaseCurrency == crossPivot || r.BaseCurrency == ecbQuote {
			continue
		}
		usd, ok := s.pivot[r.SnapshotAt]
		if !ok {
			continue
		}
		payload, err := json.Marshal(struct {
			Through   string `json:"through"`
			PerEUR    string `json:"base_per_eur"`
			USDPerEUR string `json:"usd_per_eur"`
		}{ecbQuote, r.MidRate.String(), usd.String()})
		if err != nil {
			return b, more, fmt.Errorf("ecb cross payload: %w", err)
		}
		crosses = append(crosses, canonical.FxRateChange{
			SnapshotAt:    r.SnapshotAt,
			BaseCurrency:  r.BaseCurrency,
			QuoteCurrency: crossPivot,
			MidRate:       r.MidRate.DivRound(usd, crossPlaces),
			Payload:       payload,
		})
	}
	b.FxRates = append(b.FxRates, crosses...)
	return b, more, nil
}

// readPivot reads the dollar's rate against the euro on each day of the
// span. A rate that is no positive decimal is left out, and its day
// gets no crosses.
func (s *crossStream) readPivot(ctx context.Context) (map[int64]canonical.Decimal, error) {
	rows, err := s.db.QueryContext(ctx, `
SELECT snapshot_at, mid FROM `+silver.FxRatesTable+`
 WHERE base_currency_iso = ? AND quote_currency_iso = ?
   AND snapshot_at BETWEEN ? AND ?`, crossPivot, ecbQuote, s.span.Start, s.span.End)
	if err != nil {
		return nil, fmt.Errorf("ecb crosses: %w", err)
	}
	defer rows.Close()
	out := map[int64]canonical.Decimal{}
	for rows.Next() {
		var (
			day int64
			mid string
		)
		if err := rows.Scan(&day, &mid); err != nil {
			return nil, fmt.Errorf("ecb crosses scan: %w", err)
		}
		if d, err := canonical.NewDecimalFromString(mid); err == nil && d.IsPositive() {
			out[day] = d
		}
	}
	return out, rows.Err()
}
