package ubs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"slices"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// This file implements silver.Connection on the orchestrator
// *Connection by delegating to the configured subsources.
//
// Single-subsource case: thin passthrough. Both-subsources case:
// the streams compose as follows.
//
//   Snapshots
//     - Historical PDF stream (web.snapshotsHistorical) for dates
//       pre-dating live coverage, with the FX forwards the netbanking
//       ledger's swaps imply before the PSN feed states any
//       (swaps.go).
//     - Live web stream (web.snapshotsForOverlap) emits dimensions
//       only — filtered to snapshot_at < PSN-start per banking
//       relationship.
//     - PSN stream (psn.Snapshots) emits all dimensions plus the
//       positions / cash facts. The orchestrator wraps it in a
//       fold stream that injects web's per-(date, ISIN) position
//       payload under `payload.web` so web-only fields (cost_price,
//       lending_value, market_value_base) stay queryable through
//       PSN's faithful safekeeping + portfolio identity, and states
//       the row's Rating under the rating key.
//     - A paid-in fold (paidInFold) over the merged stream sets the
//       basis of a private-markets fund's units, which neither feed
//       states, from the capital calls web reads.
//
//   Realized lots (RealizedLots, realized.go) come from web alone.
//
//   Transactions
//     - Which record of a booking gold keeps is one ordered table of
//       rules over both silvers (reconcile.go), decided before any
//       stream emits. One of its rules is the hard cut at PSN-start
//       per relationship, on the accounts the MT940 feed speaks for
//       (psnCut). The cut sits at the first PSN dump,
//       whose MT940 statements reach back over the days before it, so
//       a later rule drops the web copy of a booking the feed already
//       holds, found by the bank's own number for the entry. An
//       account the feed is not delivered for is the web side's on
//       every day; what the feed says about such an account from the
//       other side of a movement is booked on it by the PSN stream
//       (conversionMirrors, corporateActionCashLegs).
//     - The other rules collapse a booking that two records hold. A
//       statement movement printed whole beside its split legs is
//       dropped, and so is an advice the ledger holds. A statement
//       reconstruction whose account, value day, signed amount and
//       currency match an export or feed record is dropped, and its
//       narrative is carried onto the record that kept the booking;
//       so is an export row a confirmation's cash leg records. Inside
//       PSN, the MT515 confirmation keeps a trade and the MT940 cash
//       leg settling it drops. One booking, one row.
//     - The PSN stream is wrapped in a text fold
//       (psnWebTextFold) that fills a narrative column the
//       MT940 feed left as a bare code from the account-statement
//       export's record of the same entry, matched on the bank's own
//       transaction number. It moves no row and no number: the hard
//       cut still decides which side emits, and amounts, dates, kinds
//       and ids are untouched.

// feeds are the configured readers, PSN first. The report feed states
// the securities and the web feed the cash accounts: the source is
// observed only as far as both are.
func (c *Connection) feeds() silver.Feeds {
	f := silver.Feeds{Kind: "ubs"}
	if c.psn != nil {
		f.List = append(f.List, silver.Feed{Name: "psn", Status: c.psn.Status, ChangeWindow: c.psn.ChangeWindow})
	}
	if c.web != nil {
		f.List = append(f.List, silver.Feed{Name: "web", Status: c.web.Status, ChangeWindow: c.web.ChangeWindow})
	}
	return f
}

// Status merges the per-subsource Status (silver.Feeds).
func (c *Connection) Status(ctx context.Context) (canonical.Status, error) {
	return c.feeds().Status(ctx)
}

// ChangeWindow merges the per-subsource windows past sinceN
// (silver.Feeds).
func (c *Connection) ChangeWindow(ctx context.Context, sinceN int64) (canonical.Window, error) {
	return c.feeds().ChangeWindow(ctx, sinceN)
}

// inferredForwards reads the forwards the PSN feed does not state yet,
// from the swaps the netbanking ledger books, each ended by the feed's
// first forward day. Without both feeds it carries the source alone.
func (c *Connection) inferredForwards(ctx context.Context) (inferredForwards, error) {
	f := inferredForwards{source: c.source}
	if c.web == nil || c.psn == nil {
		return f, nil
	}
	var err error
	if f.until, err = c.psn.firstForwardDay(ctx); err != nil {
		return inferredForwards{}, err
	}
	if f.swaps, err = c.web.inferredSwaps(ctx, f.until); err != nil {
		return inferredForwards{}, err
	}
	roster, err := c.psn.roster(ctx)
	if err != nil {
		return inferredForwards{}, err
	}
	f.portfolioOf = roster.portfolioByCashAccount()
	return f, nil
}

// Snapshots emits the merged stream described in the file header.
func (c *Connection) Snapshots(ctx context.Context, w canonical.Window) (silver.SnapshotStream, error) {
	var (
		webPosPayloads         map[webPosKey]string
		mortgages              webMortgages
		mortgageCutoff         int64
		cutoff                 map[string]int64
		psnTaxPair             map[string]taxPair
		safekeepingByPortfolio map[string]string
	)

	if c.web != nil && c.psn != nil {
		var err error
		webPosPayloads, err = c.web.positionPayloadByKey(ctx, w.Start, w.End)
		if err != nil {
			return nil, err
		}
		psnTaxPair, err = c.psn.taxPairByISIN(ctx)
		if err != nil {
			return nil, err
		}
		// The PSN stream states each mortgage from its first holdings
		// day (psnWebFold); the maturity notices stop there.
		psnDays, err := c.psn.holdingsDays(ctx)
		if err != nil {
			return nil, err
		}
		if len(psnDays) > 0 {
			mortgageCutoff = psnDays[0]
		}
		if mortgages, err = c.web.mortgages(ctx); err != nil {
			return nil, err
		}
		mortgages.psnDays = psnDays
		// Map web historical securities onto real PSN safekeeping
		// accounts (1:1 portfolios only) for cross-cutover account
		// continuity. nil when PSN absent → overlay fallback.
		safekeepingByPortfolio, err = c.psn.safekeepingByPortfolio(ctx)
		if err != nil {
			return nil, err
		}
	}
	forwards, err := c.inferredForwards(ctx)
	if err != nil {
		return nil, err
	}
	var portfolioCutoff, accountCutoff map[string]int64
	if c.web != nil {
		var err error
		cutoff, err = buildPSNStartByWebRel(ctx, c.psn, c.relationships)
		if err != nil {
			return nil, fmt.Errorf("ubs web cutoff: %w", err)
		}
		portfolioCutoff, accountCutoff, err = c.web.buildHistoricalCutoffs(ctx, cutoff, c.psn, c.relationships)
		if err != nil {
			return nil, fmt.Errorf("ubs web historical cutoff: %w", err)
		}
	}

	streams := make([]silver.SnapshotStream, 0, 3)
	if c.web != nil {
		hist, err := c.web.snapshotsHistorical(ctx, w, safekeepingByPortfolio, portfolioCutoff, accountCutoff, mortgageCutoff, psnTaxPair, forwards)
		if err != nil {
			return nil, fmt.Errorf("ubs web Snapshots (historical): %w", err)
		}
		streams = append(streams, hist)
		s, err := c.web.snapshotsForOverlap(ctx, w, cutoff, psnTaxPair)
		if err != nil {
			return nil, fmt.Errorf("ubs web Snapshots: %w", err)
		}
		streams = append(streams, s)
		reports, err := c.web.quarterlyReports(ctx, w)
		if err != nil {
			return nil, err
		}
		if b := reports.batches(); b != nil {
			streams = append(streams, silver.NewSnapshotStream(b))
		}
		capital, err := c.web.capitalAccounts(ctx, w)
		if err != nil {
			return nil, err
		}
		if len(capital) > 0 {
			streams = append(streams, silver.NewSnapshotStream([]canonical.SnapshotBatch{{CapitalAccounts: capital}}))
		}
	}
	if c.psn != nil {
		s, err := c.psn.Snapshots(ctx, w)
		if err != nil {
			return nil, fmt.Errorf("ubs psn Snapshots: %w", err)
		}
		// Drop PSN position rows dated outside the [first, last] window
		// of PSN's securities-holdings batches. PSN's cash + forward
		// feeds can bracket those batches — they begin a day or two
		// before the first MT535 snapshot, and after a nightly run they
		// can arrive before that day's holdings land. On such a day PSN
		// emits a holdings-less positions snapshot (forwards / mortgage
		// only). Gold reads each account at its own active snapshot, and
		// a later snapshot that reports every account still reporting
		// beside an account ends it (DESIGN.md §10.7). Such a snapshot
		// reports the overlay and mortgage accounts, the only ones still
		// reporting at its instant, so it would end every securities
		// account observed beside them: a one-day dip to ~0 at the
		// leading edge, or a collapse to forwards-only at the trailing
		// edge (a same-day nightly captured before that day's holdings).
		// Cash/dimensions still flow, so each securities account keeps
		// its nearest complete snapshot. The leading bound only bites
		// when web carries securities across the gap; the trailing bound
		// guards every configuration.
		first, last, ok, err := c.psn.holdingsSnapshotRange(ctx)
		if err != nil {
			return nil, fmt.Errorf("ubs psn holdings range: %w", err)
		}
		if ok {
			lower := int64(0)
			if c.web != nil {
				lower = first
			}
			s = silver.MapSnapshots(s, psnHoldingsGapFilter{firstHoldingsAt: lower, lastHoldingsAt: last}.apply)
		}
		if len(webPosPayloads) > 0 || mortgages.any() {
			s = silver.MapSnapshots(s, psnWebFold{webPos: webPosPayloads, mortgages: mortgages}.apply)
		}
		streams = append(streams, s)
	}
	merged := silver.NewConcatSnapshotStream(streams)
	if c.web == nil {
		return merged, nil
	}
	// A private-markets fund's units carry no stated cost on either
	// feed; the capital calls web reads supply their paid-in basis, on
	// whichever stream's era the position falls in (paid_in.go).
	paidIn, err := c.web.paidInByISIN(ctx, c.psn, safekeepingByPortfolio)
	if err != nil {
		_ = merged.Close()
		return nil, fmt.Errorf("ubs web paid-in basis: %w", err)
	}
	out := merged
	if len(paidIn) > 0 {
		out = silver.MapSnapshots(merged, paidInFold{series: paidIn}.apply)
	}
	// The netbanking's credit rates go on the balances already emitted
	// (rates.go), whichever stream emitted them.
	rates, err := c.web.creditRates(ctx)
	if err != nil {
		_ = out.Close()
		return nil, err
	}
	if len(rates) > 0 {
		out = &rateStampStream{inner: out, rates: rates}
	}
	return out, nil
}

// Transactions emits each booking once. The web ledger speaks for a day
// before its relationship's PSN start, and for a day on which the MT940
// feed does not carry the account (psnCut). PSN speaks for the rest. The
// reconcile table (reconcile.go) drops the copies that remain.
func (c *Connection) Transactions(ctx context.Context, w canonical.Window) (silver.TransactionStream, error) {
	streams := make([]silver.TransactionStream, 0, 2)
	// Which record of a booking gold keeps is one decision over both
	// silvers (reconcile.go), taken before any pass emits.
	var rc *reconciliation
	if w.HasChanges {
		var err error
		if rc, err = reconcile(ctx, c.web, c.psn, c.relationships); err != nil {
			if c.web != nil {
				return nil, fmt.Errorf("ubs web Transactions: %w", err)
			}
			return nil, fmt.Errorf("ubs psn Transactions: %w", err)
		}
	}
	// The web side builds the same-day offset veto over both feeds and hands
	// back the PSN half, so a vetoed pair drops on both sides of the seam.
	hints := psnHints{rc: rc}
	if c.web != nil {
		s, h, err := c.web.transactions(ctx, w, c.psn, rc)
		if err != nil {
			return nil, fmt.Errorf("ubs web Transactions: %w", err)
		}
		hints = h
		streams = append(streams, s)
		// Cards are web-only and the PSN cut does not touch them: there
		// is no PSN row for the seam to arbitrate against. They ride as
		// their own stream so the cash path's cutoff, offset veto and
		// text fold — all of which are about reconciling two feeds —
		// stay off rows only one feed has.
		cards, err := c.web.cardTransactions(ctx, w)
		if err != nil {
			return nil, fmt.Errorf("ubs web card Transactions: %w", err)
		}
		if len(cards.Transactions) > 0 {
			streams = append(streams, silver.NewTransactionStream(cards))
		}
		// The managed portfolios' own trades, on the cash accounts that
		// settled them. Also its own stream, and for the stronger
		// reason: the cut decides which of two records of one booking
		// gold keeps, and this pass emits only where neither of the
		// other rails recorded the booking at all.
		portfolio, err := c.web.portfolioTransactions(ctx, w, c.psn, rc)
		if err != nil {
			return nil, fmt.Errorf("ubs web portfolio Transactions: %w", err)
		}
		if len(portfolio.Transactions) > 0 {
			streams = append(streams, silver.NewTransactionStream(portfolio))
		}
	}
	if c.psn != nil {
		s, err := c.psn.Transactions(ctx, w, hints)
		if err != nil {
			return nil, fmt.Errorf("ubs psn Transactions: %w", err)
		}
		if c.web != nil {
			texts, err := c.web.transactionTextByKey(ctx)
			if err != nil {
				return nil, fmt.Errorf("ubs web transaction text: %w", err)
			}
			if len(texts) > 0 {
				s = silver.MapTransactions(s, psnWebTextFold{texts: texts}.apply)
			}
		}
		// Outermost, so the export's own record of the entry — found by the
		// bank's number for it — fills a bare column first, and the dropped
		// statement copy only fills what is still bare after that.
		if rc != nil && len(rc.psnText) > 0 {
			s = silver.MapTransactions(s, psnStatementCarry{texts: rc.psnText}.apply)
		}
		streams = append(streams, s)
	}
	return silver.NewConcatTransactionStream(streams), nil
}

// psnWebTextFold fills the narrative columns the MT940 feed left
// as a bare code from the account-statement export's record of the
// same entry.
//
// Both feeds carry the same bookings across the seam, and the hard cut
// gives the MT940 row to gold. What that row says is often the bank's
// code and nothing more: the :86: narrative reduces to a
// cash-withdrawal or dividend code, the :61: type code is the provider
// category, and MT940 carries no structured payee — the bank's own name
// on a charge code is the one the adapter asserts. The export's
// row for the same entry names the payee, the printed booking type and
// the instrument. Keyed on the bank's own number for the entry — the
// export's "Transaction no.", which the :61: line repeats as its bank
// reference, paired with the account so the two legs of an
// inter-account transfer stay apart — the text moves onto the row that
// is missing it and nothing else moves: the amount, the value date,
// the kind and the id are the MT940 row's, byte for byte.
//
// The payer's message does not travel with it. It is the payer's own
// words about the entry rather than the bank's record of whom it paid,
// and the columns this fills are the ones a narrative is read from.
//
// One number can name several export rows, a payment and the bank's
// charge on it among them. A feed row then takes the text of the export
// row of its own signed amount (webTxTexts.of).
//
// A row whose payload carries no bank reference — every feed but the
// cash movements — is passed through untouched, as is one no export
// row matches.
type psnWebTextFold struct {
	texts map[webTxTextKey]webTxTexts
}

func (s psnWebTextFold) apply(batch *canonical.TransactionBatch) {
	for i := range batch.Transactions {
		t := &batch.Transactions[i]
		var p cashMovementPayload
		if err := json.Unmarshal(t.Payload, &p); err != nil || p.BankRef == "" {
			continue
		}
		if web, ok := s.texts[webTxTextKey{account: t.AccountExternalID, txnNo: p.BankRef}].of(t.NetAmount); ok {
			web.fill(t)
		}
	}
}

// psnStatementCarry is the PSN half of the text a dropped copy leaves
// (reconcile.go): it carries the narrative of a statement reconstruction
// the web side dropped onto the MT940 row that kept the booking, and that
// of an export row onto the confirmation's cash leg that kept it.
//
// The three eras of the cash ledger overlap in time and share no id, so an
// entry printed on a statement and also carried by the feed reaches gold
// twice unless something matches them on the booking itself — account,
// value day, signed amount, currency (bookingKey). The machine-readable
// record survives; this is what stops the table from also losing what the
// printed one said. Per column and only downward (richerText), exactly as
// the export-side fold above: a column that is empty or a bare code takes
// the statement's value, a column that already says something keeps it.
//
// Keyed on the surviving row's id, decided where both silvers are in
// hand, so nothing is re-matched here. No row is added or dropped
// by this stream, and the amount, the value date, the kind and the id are
// the surviving row's, byte for byte.
type psnStatementCarry struct {
	texts map[string]webTxText
}

func (s psnStatementCarry) apply(batch *canonical.TransactionBatch) {
	for i := range batch.Transactions {
		t := &batch.Transactions[i]
		if alt, ok := s.texts[t.TransactionExternalID]; ok {
			alt.fill(t)
		}
	}
}

// psnWebFold folds web's
// per-(UTC date, ISIN) position payload into PSN's position rows.
// PSN keeps identity (safekeeping accounts, faithful portfolios,
// parsed MT535 values); web's CSV row is preserved under the
// "web" key inside the row's payload so cost_price / lending_
// value / market_value_base remain queryable, and the row's Rating
// is the position's grade (foldWebPayloadAsWebKey).
//
// The stream also states the web-only mortgage positions, which PSN
// does not surface, on each PSN batch: each as the newest dump at or
// before the batch that is evidence about it states it
// (webMortgages.at), so a mortgage reports in every PSN snapshot. A
// PSN snapshot without it would report every account the mortgage was
// last observed beside, and gold's per-account reading would end the
// mortgage there (DESIGN.md §10.7).
type psnWebFold struct {
	webPos    map[webPosKey]string
	mortgages webMortgages
}

func (s psnWebFold) apply(batch *canonical.SnapshotBatch) {
	for i := range batch.Positions {
		p := &batch.Positions[i]
		key := webPosKey{utcDate: utcDay(p.SnapshotAt), isin: p.PositionKey}
		if webPayload, ok := s.webPos[key]; ok {
			p.Payload = foldWebPayloadAsWebKey(p.Payload, webPayload)
		}
	}
	// Only inject mortgages into batches that already carry
	// Positions. A mortgage-only snapshot would report the
	// mortgage alone, the one account still reporting at its
	// instant, so gold's per-account reading would end every
	// account last observed beside the mortgage (DESIGN.md
	// §10.7). Cash-only / fx-only PSN batches are skipped for the
	// same reason.
	if len(batch.Positions) > 0 {
		batch.Positions = append(batch.Positions, s.mortgages.at(batch.Positions[0].SnapshotAt)...)
	}
}

// foldWebPayloadAsWebKey injects the web JSON under the "web" key
// of a PSN-owned canonical row (the base row here is owned by PSN).
// The web row's Rating column is the position's grade: it is stated
// under canonical.PayloadRatingSP as well, where the row states one and
// the base row states no grade under that key itself.
func foldWebPayloadAsWebKey(base json.RawMessage, web string) json.RawMessage {
	if web == "" {
		return base
	}
	var row map[string]json.RawMessage
	rating, rated := json.RawMessage(nil), false
	if json.Unmarshal([]byte(web), &row) == nil {
		rating, rated = row["Rating"]
		rated = rated && string(rating) != "null"
	}
	alone := func() json.RawMessage {
		if rated {
			return json.RawMessage(`{"` + canonical.PayloadRatingSP + `":` + string(rating) + `,"web":` + web + `}`)
		}
		return json.RawMessage(`{"web":` + web + `}`)
	}
	baseTrim := bytes.TrimSpace(base)
	if len(baseTrim) == 0 || baseTrim[0] != '{' {
		return alone()
	}
	var m map[string]json.RawMessage
	if err := json.Unmarshal(baseTrim, &m); err != nil {
		return alone()
	}
	m["web"] = json.RawMessage(web)
	if _, own := m[canonical.PayloadRatingSP]; rated && !own {
		m[canonical.PayloadRatingSP] = rating
	}
	out, err := json.Marshal(m)
	if err != nil {
		return baseTrim
	}
	return out
}

// psnHoldingsGapFilter drops the PSN PositionChanges whose SnapshotAt falls
// outside the [firstHoldingsAt, lastHoldingsAt] window of PSN's MT535
// holdings batches. PSN's cash and forward-contract feeds can bracket
// holdings: they go live a day or two before the first batch, and after
// a nightly run they can arrive before that day's holdings land. On
// those bracket days PSN emits a positions snapshot (forwards only, no
// securities). It reports the overlay accounts, the only ones still
// reporting at its instant, so gold's per-account reading would end
// every securities account observed beside them (DESIGN.md §10.7) — a
// one-day dip to ~0 before holdings begin, or a collapse to
// forwards/mortgage-only when a same-day nightly is captured before
// that day's holdings. Both edges are suppressed here, so each
// securities account keeps its nearest complete snapshot. A forward's
// instrument and composition (the only compositions PSN states) go
// with its position. Cash balances and
// the other dimensions in the same batches pass through untouched,
// so PSN cash still flows. Running BEFORE psnWebFold means an
// emptied bracket-day batch carries no positions, so the fold won't
// anchor a mortgage onto it either (matching the rule that no snapshot
// holds a mortgage alone). lastHoldingsAt == 0 means no upper bound.
type psnHoldingsGapFilter struct {
	firstHoldingsAt int64
	lastHoldingsAt  int64
}

func (s psnHoldingsGapFilter) apply(batch *canonical.SnapshotBatch) {
	in := func(at int64) bool {
		return at >= s.firstHoldingsAt && (s.lastHoldingsAt == 0 || at <= s.lastHoldingsAt)
	}
	batch.Positions = slices.DeleteFunc(batch.Positions, func(p canonical.PositionChange) bool { return !in(p.SnapshotAt) })
	// A forward's instrument and legs go with its position, so no
	// composition describes the holding of another day. The PSN stream
	// states no other composition.
	batch.Instruments = slices.DeleteFunc(batch.Instruments, func(i canonical.InstrumentChange) bool {
		return i.Vehicle == canonical.VehicleForward && !in(i.FirstSeenAt)
	})
	batch.FundCompositions = slices.DeleteFunc(batch.FundCompositions,
		func(c canonical.FundCompositionChange) bool { return !in(c.AsOf) })
	batch.FundLines = slices.DeleteFunc(batch.FundLines, func(l canonical.FundLineChange) bool { return !in(l.AsOf) })
}
