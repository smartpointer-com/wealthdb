package schwab

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// buildDescriptionToInstrumentKey scans silver positions and the
// instruments table for (description → preferredInstrumentKey)
// pairs. The key is what api positions register as the gold
// instrument_external_id (CUSIP when present, else symbol —
// matching preferredInstrumentKey). Used by the transactions
// builder as a fallback identity resolver for DIVIDEND_OR_INTEREST
// rows where the payload's transferItems leg is cash-only.
//
// Match is exact-after-normalization only (uppercase, strip
// non-alphanumerics, drop trailing " ETF"/" INC"/" CO"/" LTD"/
// " FUND"/" TRUST"). A description the positions state under two
// keys resolves to neither, whatever the instruments table says.
// Conservative: dividends whose description
// doesn't have a normalized-exact twin in positions land with
// no instrument link rather than risking a mismatch. Heavily
// truncated Schwab descriptions ("ISHARES TREASURY FLOATNGRATE
// BD ETF" vs "iShares Treasury Floating Rate Bond ETF") won't
// match — that's by design.
func (c *apiReader) buildDescriptionToInstrumentKey(ctx context.Context) (map[string]string, error) {
	out := map[string]string{}
	if err := c.scanPositionDescriptions(ctx, out); err != nil {
		return nil, err
	}
	if err := c.scanInstrumentDescriptions(ctx, out); err != nil {
		return nil, err
	}
	// Drop the ambiguity sentinels so the caller sees a clean map.
	for k, v := range out {
		if v == "" {
			delete(out, k)
		}
	}
	return out, nil
}

// scanPositionDescriptions records each position description's key,
// or the "" sentinel when two positions state it under different keys
// (possible across ticker reuse). Only the instrument is read: the
// columns of migration 0006 where silver has them, one row per
// instrument; an older silver's payloads otherwise.
func (c *apiReader) scanPositionDescriptions(ctx context.Context, out map[string]string) error {
	holding, err := c.holdingRead(ctx)
	if err != nil {
		return err
	}
	record := func(i schwabInstrument) {
		key := preferredInstrumentKey(i)
		if i.Description == "" || key == "" || isCashAssetType(i.AssetType) {
			return
		}
		norm := normalizeSchwabDescription(i.Description)
		if norm == "" {
			return
		}
		if existing, ok := out[norm]; ok && existing != key {
			out[norm] = "" // ambiguous; sentinel
			return
		}
		out[norm] = key
	}
	if holding.columns {
		const q = `
SELECT DISTINCT asset_type, cusip, symbol, description
  FROM positions
 WHERE description <> ''`
		return silver.ScanRows(ctx, c.db, "schwab descToInstrument positions", q, func(rows *sql.Rows) error {
			var assetType, cusip, symbol, description sql.NullString
			if err := rows.Scan(&assetType, &cusip, &symbol, &description); err != nil {
				return err
			}
			record(schwabInstrument{AssetType: assetType.String, CUSIP: cusip.String,
				Symbol: symbol.String, Description: description.String})
			return nil
		})
	}
	const q = `SELECT DISTINCT payload FROM positions`
	return silver.ScanRows(ctx, c.db, "schwab descToInstrument positions", q, func(rows *sql.Rows) error {
		var payload string
		if err := rows.Scan(&payload); err != nil {
			return err
		}
		if p, err := preV6Holding(payload); err == nil {
			record(p.Instrument)
		}
		return nil
	})
}

// scanInstrumentDescriptions adds the instruments table's descriptions
// the positions do not state, keyed by CUSIP else symbol. A symbol's
// newest row speaks for it. A description two symbols state under two
// keys (two share classes, whose class letter the normalization strips)
// gets the "" sentinel, as one the positions state under two keys does.
func (c *apiReader) scanInstrumentDescriptions(ctx context.Context, out map[string]string) error {
	s, err := c.schema(ctx)
	if err != nil || !s.instruments {
		return err
	}
	const q = `SELECT symbol, payload FROM instruments ORDER BY symbol, snapshot_at DESC`
	type source struct{ symbol, key string }
	added := map[string]source{} // description → the row that added it
	return silver.ScanRows(ctx, c.db, "schwab descToInstrument instruments", q, func(rows *sql.Rows) error {
		var sym, payload string
		if err := rows.Scan(&sym, &payload); err != nil {
			return err
		}
		var p struct {
			Description string `json:"description"`
			CUSIP       string `json:"cusip"`
		}
		_ = json.Unmarshal([]byte(payload), &p)
		if p.Description == "" {
			return nil
		}
		key := p.CUSIP
		if key == "" {
			key = sym
		}
		norm := normalizeSchwabDescription(p.Description)
		if norm == "" {
			return nil
		}
		if _, present := out[norm]; !present {
			out[norm], added[norm] = key, source{sym, key}
		} else if first, ok := added[norm]; ok && first.symbol != sym && first.key != key {
			out[norm] = "" // ambiguous; sentinel
		}
		return nil
	})
}

// normalizeSchwabDescription folds the formatting differences
// between Schwab's various description surfaces (statements,
// transaction-history JSON, positions API) so an exact-equal
// comparison works between, say, "EXAMPLE TOTAL STOCK ETF"
// and "Example Total Stock".
//
//   - Uppercase the entire string.
//   - Strip everything that's not an ASCII letter or digit
//     (whitespace, ampersands, punctuation, parens).
//   - Strip common asset-class / type suffixes so they don't
//     perturb the match: ETF, FUND, TRUST, INC, CO, LTD,
//     CORP, COMPANY, CLA to CLD, CLASSA to CLASSD.
//
// Empty input returns "". The function is symmetric — the
// caller normalizes both sides before comparing.
func normalizeSchwabDescription(s string) string {
	// Word-level cleanup before the squash. Schwab's positions
	// payload abbreviates "Class A" to "A" (no "CLASS" word), the
	// instruments table follows suit, but the dividend payload
	// description sometimes spells it out ("META PLATFORMS INC
	// CLASS A"). Dropping the word "CLASS" up front aligns both
	// surfaces. Same trick for "SERIES" (preferred-stock series).
	s = strings.ToUpper(s)
	s = strings.ReplaceAll(s, " CLASS ", " ")
	s = strings.ReplaceAll(s, " SERIES ", " ")
	var b strings.Builder
	b.Grow(len(s))
	for i := 0; i < len(s); i++ {
		c := s[i]
		switch {
		case c >= 'A' && c <= 'Z':
			b.WriteByte(c)
		case c >= '0' && c <= '9':
			b.WriteByte(c)
		}
	}
	norm := b.String()
	// Iterate until no more suffixes peel — handles compound
	// trailers like "INCCLASSA" → strip CLASSA, then INC.
	for {
		before := norm
		for _, suffix := range []string{
			"COMPANY", "TRUST", "CORP", "FUND", "ETF", "INC",
			"LTD", "CO",
			"CLASSA", "CLASSB", "CLASSC", "CLASSD",
			"CLA", "CLB", "CLC", "CLD",
		} {
			norm = strings.TrimSuffix(norm, suffix)
		}
		if norm == before {
			break
		}
	}
	return norm
}

func (c *apiReader) Transactions(ctx context.Context, w canonical.Window) (silver.TransactionStream, error) {
	if !w.HasChanges {
		return silver.NewTransactionStream(canonical.TransactionBatch{}), nil
	}

	// Build a (normalized description → instrument key) lookup
	// from silver positions and instruments. Schwab API dividend
	// payloads only carry the security name as free text (no
	// CUSIP / symbol leg), so this is the only path for getting
	// a symbol on dividend rows where the same name has been
	// seen on a position previously held in the silver source.
	descToInstrument, err := c.buildDescriptionToInstrumentKey(ctx)
	if err != nil {
		return nil, err
	}
	bonds, err := c.readHeldBonds(ctx)
	if err != nil {
		return nil, err
	}

	const q = `
SELECT activity_id, timestamp, account_external_id, kind, payload
  FROM transactions
 WHERE timestamp BETWEEN ? AND ?`

	out := canonical.TransactionBatch{}
	var deliveries []int
	if err := silver.ScanRows(ctx, c.db, "Transactions query", q, func(rows *sql.Rows) error {
		var (
			activityID, extID, kind, payload string
			occurredAt                       int64
		)
		if err := rows.Scan(&activityID, &occurredAt, &extID, &kind, &payload); err != nil {
			return fmt.Errorf("Transactions scan: %w", err)
		}

		tx, err := buildTransaction(activityID, occurredAt, extID, kind, payload)
		if err != nil {
			return fmt.Errorf("Transactions row (activity_id=%s): %w", activityID, err)
		}
		// If buildTransaction didn't land an instrument link (typical
		// for DIVIDEND_OR_INTEREST where transferItems is cash-only),
		// fall back to a description match against silver positions.
		if tx.InstrumentExternalID == nil && tx.Description != nil {
			if key, ok := descToInstrument[normalizeSchwabDescription(*tx.Description)]; ok {
				k := key
				tx.InstrumentExternalID = &k
			}
		}
		// A Treasury's coupon reaches the API as the account's interest,
		// cash-only: the description names the bond by its coupon and
		// maturity.
		if tx.InstrumentExternalID == nil && tx.Kind == canonical.TxKindInterest && tx.Description != nil {
			if key, ok := bondPaying(bonds[extID], *tx.Description); ok {
				tx.InstrumentExternalID = &key
			}
		}
		if kind == "RECEIVE_AND_DELIVER" {
			deliveries = append(deliveries, len(out.Transactions))
		}
		out.Transactions = append(out.Transactions, tx)
		return nil
	}, w.Start, w.End); err != nil {
		return nil, err
	}
	settleDeliveries(out.Transactions, deliveries)
	setLotActions(out.Transactions)
	return silver.NewTransactionStream(out), nil
}

// schwabTransferItem is one leg of a transaction's transferItems
// array.
type schwabTransferItem struct {
	Instrument schwabInstrument   `json:"instrument"`
	Amount     canonical.Decimal  `json:"amount"`
	Cost       *canonical.Decimal `json:"cost"`
	Price      *canonical.Decimal `json:"price"`
}

// schwabTxPayload covers the fields buildTransaction reads from a
// transactions row's payload.
type schwabTxPayload struct {
	NetAmount     *canonical.Decimal   `json:"netAmount"`
	Description   string               `json:"description"`
	TransferItems []schwabTransferItem `json:"transferItems"`
}

func buildTransaction(activityID string, occurredAt int64, extID, silverKind, payload string) (canonical.TransactionChange, error) {
	var tp schwabTxPayload
	if err := json.Unmarshal([]byte(payload), &tp); err != nil {
		return canonical.TransactionChange{}, fmt.Errorf("payload unmarshal: %w", err)
	}

	netAmount := canonical.Decimal{}
	if tp.NetAmount != nil {
		netAmount = *tp.NetAmount
	}

	// For trades and deliveries, surface the instrument leg's quantity,
	// price, and instrument identity. Pick the leg whose instrument is
	// not a cash placeholder (CURRENCY/CASH_EQUIVALENT).
	leg, hasLeg := pickInstrumentLeg(tp.TransferItems)
	var legQty *canonical.Decimal
	if hasLeg {
		legQty = &leg.Amount
	}
	kind := kindFor(silverKind, netAmount, legQty, tp.Description)

	// netAmount is kept as signed, never forced to the kind's canonical
	// sign. The API signs it from the account's side (a buy negative, a
	// sale positive), so a row that disagrees with its kind is a
	// correction — a dividend clawed back — and forcing the sign would
	// book it as a second dividend (canonical/sign.go).
	tx := canonical.TransactionChange{
		TransactionExternalID: activityID,
		OccurredAt:            occurredAt,
		AccountExternalID:     extID,
		Kind:                  kind,
		Currency:              "USD", // Schwab retail is USD-only.
		NetAmount:             tp.NetAmount,
		Description:           silver.StrPtrIfNonEmpty(tp.Description),
		Payload:               json.RawMessage(payload),
	}

	if hasLeg {
		key := preferredInstrumentKey(leg.Instrument)
		if key != "" {
			tx.InstrumentExternalID = &key
		}
		qty := leg.Amount
		tx.Quantity = &qty
		tx.Price = leg.Price
		// A delivery's cost is signed by settleDeliveries, once its
		// kind is settled against its siblings.
		tx.GrossAmount = leg.Cost
		if silverKind != "RECEIVE_AND_DELIVER" {
			tx.GrossAmount = canonical.ApplyCanonicalSign(kind, leg.Cost)
		}
	}
	return tx, nil
}

// pickInstrumentLeg returns the first non-cash transfer item, if
// any. Schwab puts the cash leg alongside the instrument leg for
// trades; the instrument leg is the one carrying the security.
func pickInstrumentLeg(items []schwabTransferItem) (schwabTransferItem, bool) {
	for _, it := range items {
		if isCashAssetType(it.Instrument.AssetType) {
			continue
		}
		if it.Instrument.AssetType == "" && it.Instrument.CUSIP == "" && it.Instrument.Symbol == "" {
			continue
		}
		return it, true
	}
	return schwabTransferItem{}, false
}

// preferredInstrumentKey returns CUSIP if present, else symbol.
// Mirrors silver-schwab's `instrument_key` PK choice.
func preferredInstrumentKey(i schwabInstrument) string {
	if i.CUSIP != "" {
		return i.CUSIP
	}
	return i.Symbol
}
