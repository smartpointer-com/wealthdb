package ubs

import (
	"cmp"
	"context"
	"database/sql"
	"encoding/json"
	"maps"
	"slices"
	"sort"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// snapshotsForOverlap emits dimensions (portfolios, accounts,
// instruments) from web's live snapshots inside the window, with
// each row filtered to snapshot_at < PSN-start for its banking
// relationship. Positions and cash flow through PSN's snapshot
// stream instead; the orchestrator wraps PSN with a fold stream
// that injects web's per-(date, key) payload into PSN's rows.
//
// This split keeps PSN's faithful safekeeping / portfolio
// structure (web silver flattens all securities under one
// PrtflId) while still preserving web-only
// fields like cost_price inside `payload.web`. Web's instrument
// descriptions are a strict upgrade over PSN's InstrNm.LngNm-
// English (which is colon-formatted and less user-readable), so
// they're emitted here and let the per-column upsert guard pick
// the latest snapshot's name.
//
// Historical PDF snapshots are handled by snapshotsHistorical
// (historical.go); transactions are handled by transactions
// (web_ledger.go).
func (r *webReader) snapshotsForOverlap(
	ctx context.Context,
	w canonical.Window,
	cutoffByWebRel map[string]int64,
	psnTaxPair map[string]taxPair,
) (silver.SnapshotStream, error) {
	if !w.HasChanges {
		return silver.NewSnapshotStream(nil), nil
	}
	times, err := silver.SnapshotTimesOf(ctx, r.db, w, nil, "dump_runs")
	if err != nil {
		return nil, err
	}
	byTime := silver.NewBatches(times)

	// Dimensions only — portfolios, accounts, instruments. Positions / cash
	// come from the PSN side (with web payload folded in by the orchestrator).
	if err := r.appendWebPortfolios(ctx, w, byTime, cutoffByWebRel); err != nil {
		return nil, err
	}
	if err := r.appendWebAccounts(ctx, w, byTime, cutoffByWebRel); err != nil {
		return nil, err
	}
	if err := r.appendWebInstruments(ctx, w, byTime, psnTaxPair); err != nil {
		return nil, err
	}

	// Mortgages: unique to the web side — PSN doesn't carry them
	// at all. They flow through regardless of the PSN cutoff. This
	// stream emits the account and the instrument of each row; the
	// fold stream adds the position, a negative-value liability
	// holding, on the PSN batches (psnWebFold).
	if err := r.appendWebMortgages(ctx, w, byTime); err != nil {
		return nil, err
	}

	// Cards: web-only for the same reason as mortgages — PSN carries
	// none — so they too flow through regardless of the PSN cutoff. The
	// roster gives the current balance; the invoices give the history,
	// at the billing dates the bank drew them on rather than at the
	// dates a run happened to fetch them, so appendCardStatementBalances
	// may add batch times of its own.
	if err := r.appendWebCards(ctx, w, byTime); err != nil {
		return nil, err
	}
	if err := r.appendCardStatementBalances(ctx, w, byTime); err != nil {
		return nil, err
	}

	// Every batch time streams, including a period end the statement
	// balances above added that was not a dump time.
	batches := slices.DeleteFunc(byTime.Sorted(), func(b canonical.SnapshotBatch) bool {
		return len(b.Portfolios)+len(b.Accounts)+len(b.Instruments)+
			len(b.Positions)+len(b.CashBalances) == 0
	})
	return silver.NewSnapshotStream(batches), nil
}

// appendWebInstruments emits one InstrumentChange per (snapshot,
// ISIN) in the window using the web positions.description as the
// instrument's user-facing Name. ISINs that appear multiple
// times in the same snapshot (cross-portfolio holdings) coalesce
// to one emission with the description from the first row seen —
// the descriptions don't vary by portfolio.
//
// psnTaxPair maps ISIN → PSN's CFI/UAC-derived (asset_class, vehicle)
// pair. Web doesn't know an instrument's taxonomy (no CFI), and a
// naive (other, other) emission would overwrite PSN's specific pair
// via the per-column upsert guard (web's last_seen_at is typically
// later than PSN's). Stamping PSN's pair keeps the cross-source upsert
// idempotent on asset_class / vehicle while letting web win on Name.
// ISINs PSN has never seen fall back to the description-template
// classifier, then (other, other) (webTaxonomyPair).
func (r *webReader) appendWebInstruments(ctx context.Context, w canonical.Window, byTime map[int64]*canonical.SnapshotBatch, psnTaxPair map[string]taxPair) error {
	const q = `
SELECT snapshot_at, instrument_isin, currency_iso, description
  FROM positions
 WHERE instrument_isin IS NOT NULL
   AND snapshot_at BETWEEN ? AND ?
 GROUP BY snapshot_at, instrument_isin`
	return silver.ScanRows(ctx, r.db, "appendWebInstruments", q, func(rows *sql.Rows) error {
		var (
			snap        int64
			isin        string
			ccy         string
			description sql.NullString
		)
		if err := rows.Scan(&snap, &isin, &ccy, &description); err != nil {
			return err
		}
		batch, ok := byTime[snap]
		if !ok {
			return nil
		}
		acNew, vehicle := webTaxonomyPair(psnTaxPair, isin, description.String)
		isinCopy := isin
		// UBS web descriptions encode the listing ticker in
		// trailing parens — e.g. "Reg.shs Example AG
		// (XMPL)". Extract it and surface as the instrument's
		// Symbol so dividend / coupon transactions joined by
		// ISIN get a populated symbol column. Descriptions
		// without a trailing (TICKER) (ETFs identified only by
		// long-form name) keep Symbol nil.
		symbol := tickerFromDescription(description.String)
		batch.Instruments = append(batch.Instruments, canonical.InstrumentChange{
			InstrumentExternalID: isin,
			AssetClass:           acNew,
			Vehicle:              vehicle,
			ISIN:                 &isinCopy,
			Symbol:               symbol,
			Name:                 silver.StrPtrIfNonEmpty(description.String),
			Currency:             silver.StrPtrIfNonEmpty(ccy),
			FirstSeenAt:          snap,
			LastSeenAt:           snap,
		})
		return nil
	}, w.Start, w.End)
}

// appendWebPortfolios projects web silver portfolios into
// PortfolioChange. Cutoff applies via banking_relationship_id.
func (r *webReader) appendWebPortfolios(ctx context.Context, w canonical.Window, byTime map[int64]*canonical.SnapshotBatch, cutoff map[string]int64) error {
	const q = `
SELECT snapshot_at, portfolio_external_id, banking_relationship_id,
       description, payload
  FROM portfolios
 WHERE snapshot_at BETWEEN ? AND ?`
	return silver.ScanRows(ctx, r.db, "appendWebPortfolios", q, func(rows *sql.Rows) error {
		var (
			snap               int64
			extID, payload     string
			relID, description sql.NullString
		)
		if err := rows.Scan(&snap, &extID, &relID, &description, &payload); err != nil {
			return err
		}
		if relID.Valid {
			if cut := cutoff[relID.String]; cut > 0 && snap >= cut {
				return nil
			}
		}
		batch, ok := byTime[snap]
		if !ok {
			return nil
		}
		batch.Portfolios = append(batch.Portfolios, canonical.PortfolioChange{
			PortfolioExternalID: extID,
			DisplayName:         silver.StrPtrIfNonEmpty(description.String),
			RelationshipID:      silver.StrPtrIfNonEmpty(relID.String),
			FirstSeenAt:         snap,
			LastSeenAt:          snap,
			Payload:             json.RawMessage(payload),
		})
		return nil
	}, w.Start, w.End)
}

// appendWebAccounts projects web silver accounts (cash and
// safekeeping; the schema's CHECK constraint already excludes
// card accounts). Cutoff applies via banking_relationship_id.
func (r *webReader) appendWebAccounts(ctx context.Context, w canonical.Window, byTime map[int64]*canonical.SnapshotBatch, cutoff map[string]int64) error {
	const q = `
SELECT snapshot_at, account_external_id, kind, currency_iso,
       banking_relationship_id, portfolio_external_id,
       description, payload
  FROM accounts
 WHERE snapshot_at BETWEEN ? AND ?`
	return silver.ScanRows(ctx, r.db, "appendWebAccounts", q, func(rows *sql.Rows) error {
		var (
			snap                                 int64
			extID, kind, payload                 string
			ccy, relID, portfolioID, description sql.NullString
		)
		if err := rows.Scan(&snap, &extID, &kind, &ccy, &relID, &portfolioID, &description, &payload); err != nil {
			return err
		}
		if relID.Valid {
			if cut := cutoff[relID.String]; cut > 0 && snap >= cut {
				return nil
			}
		}
		batch, ok := byTime[snap]
		if !ok {
			return nil
		}
		var ak canonical.AccountKind
		switch kind {
		case "cash":
			ak = canonical.AccountKindCash
		case "safekeeping":
			ak = canonical.AccountKindSafekeeping
		default:
			ak = canonical.AccountKindOther
		}
		batch.Accounts = append(batch.Accounts, canonical.AccountChange{
			AccountExternalID:   extID,
			AccountKind:         ak,
			DisplayName:         silver.StrPtrIfNonEmpty(description.String),
			BaseCurrency:        silver.StrPtrIfNonEmpty(ccy.String),
			RelationshipID:      silver.StrPtrIfNonEmpty(relID.String),
			PortfolioExternalID: silver.StrPtrIfNonEmpty(portfolioID.String),
			FirstSeenAt:         snap,
			LastSeenAt:          snap,
			Payload:             json.RawMessage(payload),
		})
		return nil
	}, w.Start, w.End)
}

// appendWebMortgages projects ubs-web silver `mortgages` rows
// into two canonical changes per row:
//
//   - AccountChange{Kind: mortgage} — one liability account
//   - InstrumentChange{AssetClass: real_estate, Vehicle: mortgage} —
//     a synthetic instrument keyed by the same external ID (UBS
//     doesn't expose a separate instrument-level identity for
//     mortgages)
//
// The position is not emitted here: the fold stream adds it on the
// PSN batches (psnWebFold), with the outstanding balance, already
// negative in the silver row, as its market value.
//
// No PSN cutoff: PSN doesn't surface mortgages at all, so every web
// snapshot's mortgage rows pass through. A silver without the
// `mortgages` table emits none.
func (r *webReader) appendWebMortgages(ctx context.Context,
	w canonical.Window,
	byTime map[int64]*canonical.SnapshotBatch) error {
	ok, err := r.hasTable(ctx, "mortgages")
	if err != nil {
		return err
	}
	if !ok {
		return nil
	}
	const q = `
SELECT snapshot_at, account_external_id, banking_relationship_id,
       portfolio_external_id, currency_iso, description, payload
  FROM mortgages
 WHERE snapshot_at BETWEEN ? AND ?`
	return silver.ScanRows(ctx, r.db, "appendWebMortgages", q, func(rows *sql.Rows) error {
		var (
			snap                      int64
			extID, currency, payload  string
			relID, portfolioID, descr sql.NullString
		)
		if err := rows.Scan(&snap, &extID, &relID, &portfolioID,
			&currency, &descr, &payload); err != nil {
			return err
		}
		batch, ok := byTime[snap]
		if !ok {
			return nil
		}
		// Dimensions only: the balance and terms stay inside payload, and
		// mortgage Positions are injected by the psn-web fold stream, NOT
		// emitted here. Emitting a Position at the web dump's snapshot_at
		// would create a mortgage-only gold snapshot at that time. It would
		// report the mortgage alone, the one account still reporting there,
		// so gold's per-account reading would end every other UBS account
		// last observed beside the mortgage (DESIGN.md §10.7). The fold
		// stream injects mortgages only into PSN batches that already carry
		// Positions, keeping snapshot times aligned.
		batch.Accounts = append(batch.Accounts, canonical.AccountChange{
			AccountExternalID:   extID,
			AccountKind:         canonical.AccountKindMortgage,
			TaxWrapper:          relationshipTaxWrapper(),
			DisplayName:         silver.StrPtrIfNonEmpty(descr.String),
			BaseCurrency:        silver.StrPtrIfNonEmpty(currency),
			RelationshipID:      silver.StrPtrIfNonEmpty(relID.String),
			PortfolioExternalID: silver.StrPtrIfNonEmpty(portfolioID.String),
			FirstSeenAt:         snap,
			LastSeenAt:          snap,
			Payload:             json.RawMessage(payload),
		})
		batch.Instruments = append(batch.Instruments, canonical.InstrumentChange{
			InstrumentExternalID: extID,
			AssetClass:           canonical.AssetClassRealEstate,
			Vehicle:              canonical.VehicleMortgage,
			Name:                 silver.StrPtrIfNonEmpty(descr.String),
			Currency:             silver.StrPtrIfNonEmpty(currency),
			FirstSeenAt:          snap,
			LastSeenAt:           snap,
		})
		return nil
	}, w.Start, w.End)
}

// webMortgages is what the fold stream (psnWebFold) reads of the live
// mortgages, which PSN does not carry: each mortgage's position as each
// dump states it, and the dumps that are evidence about it.
type webMortgages struct {
	// series is each mortgage, in account order.
	series []mortgageSeries
	// psnDays are the PSN holdings days in time order. A repaid
	// mortgage's zero row goes on the first of them at or after the
	// first evidence dump that leaves it out.
	psnDays []int64
}

// mortgageSeries is one mortgage over the dumps that are evidence about
// it (mortgageRow.evidencedBy), in time order. byDump is its position at
// each dump that lists it, a template with no SnapshotAt. last[i] is the
// index of the newest evidence dump at or before evidence[i] that lists
// it, -1 for none.
type mortgageSeries struct {
	evidence []int64
	byDump   map[int64]canonical.PositionChange
	last     []int
}

func (m webMortgages) any() bool { return len(m.series) > 0 }

// at returns the mortgage positions of a PSN batch at snap.
//
// Each mortgage reads the newest dump at or before snap that is evidence
// about it. A batch before the first such dump reads the first: no
// earlier dump states a figure. A mortgage that dump lists takes its
// principal. A mortgage it leaves out, which an earlier evidence dump
// listed, is repaid. It takes one row of zero value, on the first PSN
// holdings day at or after the first evidence dump that leaves it out,
// which ends it in gold (docs/DESIGN.md §10.7). It has no row on any
// other day, and neither has a mortgage no evidence dump up to the
// batch's has listed.
func (m webMortgages) at(snap int64) []canonical.PositionChange {
	var out []canonical.PositionChange
	for _, s := range m.series {
		i := max(sort.Search(len(s.evidence), func(i int) bool { return s.evidence[i] > snap })-1, 0)
		j := s.last[i]
		if j < 0 {
			continue
		}
		p := s.byDump[s.evidence[j]]
		if j < i {
			if m.firstPSNDayFrom(s.evidence[j+1]) != snap {
				continue
			}
			zero := canonical.NewDecimalFromInt(0)
			p.MarketValue, p.Payload = &zero, silver.ClosureMarkerPayload
		}
		p.SnapshotAt = snap
		out = append(out, p)
	}
	return out
}

// firstPSNDayFrom is the first PSN holdings day at or after t, -1 for
// none.
func (m webMortgages) firstPSNDayFrom(t int64) int64 {
	if k := sort.Search(len(m.psnDays), func(k int) bool { return m.psnDays[k] >= t }); k < len(m.psnDays) {
		return m.psnDays[k]
	}
	return -1
}

// mortgageRow is one `mortgages` row: the mortgage, the dump, the
// banking relationship and portfolio it states, and its position.
type mortgageRow struct {
	account, rel, portfolio string
	at                      int64
	position                canonical.PositionChange
}

// evidencedBy reports whether a dump that holds row r is evidence about
// mortgage m: it read the mortgages of m's banking relationship, so a
// mortgage of it that the dump leaves out is repaid. A dump that read
// another view, or positions alone, says nothing of m. The two compare
// by banking relationship where both state one, else by portfolio where
// both state one. A mortgage that states neither takes any row; one
// that states either takes no row it cannot compare.
func (m mortgageRow) evidencedBy(r mortgageRow) bool {
	switch {
	case m.rel != "" && r.rel != "":
		return m.rel == r.rel
	case m.portfolio != "" && r.portfolio != "":
		return m.portfolio == r.portfolio
	}
	return m.rel == "" && m.portfolio == ""
}

// mortgages reads the live mortgages for the fold stream (webMortgages),
// all but the PSN days: the whole table, unwindowed, so a batch reads
// the same dump whichever window a load covers. A mortgage is known by
// the relationship and portfolio its newest row states. A silver without
// the `mortgages` table has none.
func (r *webReader) mortgages(ctx context.Context) (webMortgages, error) {
	var out webMortgages
	ok, err := r.hasTable(ctx, "mortgages")
	if err != nil || !ok {
		return out, err
	}
	const q = `
SELECT account_external_id, snapshot_at, COALESCE(banking_relationship_id, ''),
       COALESCE(portfolio_external_id, ''), currency_iso, outstanding_balance, payload
  FROM mortgages
 ORDER BY account_external_id, snapshot_at`
	rows, err := silver.Query(ctx, r.db, "mortgages", q, func(rows *sql.Rows) (mortgageRow, error) {
		var (
			row               mortgageRow
			currency, payload string
			outstanding       *canonical.Decimal
		)
		if err := rows.Scan(&row.account, &row.at, &row.rel, &row.portfolio, &currency,
			silver.Dec(&outstanding, silver.DecFloat), &payload); err != nil {
			return row, err
		}
		idCopy := row.account
		row.position = canonical.PositionChange{
			AccountExternalID:    row.account,
			PositionKey:          row.account,
			InstrumentExternalID: &idCopy,
			AssetClass:           canonical.AssetClassRealEstate,
			Vehicle:              canonical.VehicleMortgage,
			Currency:             currency,
			MarketValue:          outstanding,
			Payload:              json.RawMessage(payload),
		}
		return row, nil
	})
	if err != nil {
		return out, err
	}
	byDump := map[int64][]mortgageRow{}
	for _, row := range rows {
		byDump[row.at] = append(byDump[row.at], row)
	}
	dumps := slices.Sorted(maps.Keys(byDump))
	for start := 0; start < len(rows); {
		end := start + 1
		for end < len(rows) && rows[end].account == rows[start].account {
			end++
		}
		var known mortgageRow
		s := mortgageSeries{byDump: map[int64]canonical.PositionChange{}}
		for _, row := range rows[start:end] {
			known.rel = cmp.Or(row.rel, known.rel)
			known.portfolio = cmp.Or(row.portfolio, known.portfolio)
			s.byDump[row.at] = row.position
		}
		j := -1
		for _, t := range dumps {
			_, listed := s.byDump[t]
			if !listed && !slices.ContainsFunc(byDump[t], known.evidencedBy) {
				continue
			}
			if listed {
				j = len(s.evidence)
			}
			s.evidence = append(s.evidence, t)
			s.last = append(s.last, j)
		}
		out.series = append(out.series, s)
		start = end
	}
	return out, nil
}

// buildMortgageAccountIndex maps a folded mortgage reference onto the account
// id gold holds the mortgage under.
//
// It reads the ids rather than composing them. The branch a stamp omits is
// knowable only from the account itself, and the two places silver records one
// — the live positions export and the maturity-notice PDFs — already agree on
// the spelling, deliberately (the collector re-pads the PDF form so the two
// are byte-equal). Looking the whole id up therefore guesses nothing: a stamp
// naming a mortgage silver has never seen resolves to nothing, which is the
// right answer and leaves the row exactly as it was.
func (r *webReader) buildMortgageAccountIndex(ctx context.Context) (map[string]string, error) {
	out := map[string]string{}
	for _, table := range []string{"mortgages", "historical_mortgages"} {
		ok, err := r.hasTable(ctx, table)
		if err != nil {
			return nil, err
		}
		if !ok {
			continue
		}
		if err := silver.ScanRows(ctx, r.db, "buildMortgageAccountIndex "+table,
			`SELECT DISTINCT account_external_id FROM `+table, func(rows *sql.Rows) error {
				var id string
				if err := rows.Scan(&id); err != nil {
					return err
				}
				if k := mortgageRefKey(id, true); k != "" {
					out[k] = id
				}
				return nil
			}); err != nil {
			return nil, err
		}
	}
	return out, nil
}

// looksLikeISIN: 12 chars, first two ASCII letters (country
// code), remaining 10 ASCII alphanumerics. Strict enough to
// reject "(SCMN)"-style ticker fragments while accepting every
// real ISIN.
func looksLikeISIN(s string) bool {
	if len(s) != 12 {
		return false
	}
	if !isASCIIAlpha(s[0]) || !isASCIIAlpha(s[1]) {
		return false
	}
	for i := 2; i < 12; i++ {
		c := s[i]
		if !isASCIIAlpha(c) && !(c >= '0' && c <= '9') {
			return false
		}
	}
	return true
}

func isASCIIAlpha(c byte) bool {
	return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z')
}
