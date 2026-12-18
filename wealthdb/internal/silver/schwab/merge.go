package schwab

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"slices"
	"strings"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// Connection orchestrates the Schwab subsources: api, web or both.
//
// Composition rules (api + web configured):
//
//	Snapshots
//	  - Live positions, cash balances, fx rates, and instrument
//	    dimensions come from api.
//	  - Web emits AccountChange rows (rewritten to api hashValue)
//	    so its `nickname` flows into gold via per-column upsert.
//	  - Web's historical position snapshots (with their open
//	    lots) and historical cash balances stream alongside
//	    api's live ones — different
//	    snapshot timestamps (statement period-ends vs live dump
//	    times) so they coexist under the gold PK.
//
//	Transactions
//	  - Hard cut at per-account api-coverage-start
//	    (apiCoverageStart), by day. Web emits only the days
//	    before the start's (webCutoff), api the rows from the
//	    start on. INTEROP §2 documents why a per-row merge
//	    across the boundary isn't safe.
//
//	RealizedLots
//	  - Web only: the year-end documents' lots, every tax year,
//	    with no cut at the api's coverage start (realized.go).
//
// Web alone (no api configured): the web silver's statement-date
// positions, cash balances and lots, every transaction with no cut,
// and the year-end lots, each account keyed by its full account
// number (webOnlyBridge). No live positions: those are the api's.
//
// Account identity: web stores the 3-to-5-digit account suffix;
// api stores Schwab's opaque hashValue. The orchestrator builds
// a suffix → hashValue bridge by exact digits-only equality when
// web's payload carries the full account number, else by matching
// the suffix against the trailing digits of every api
// accountNumber. A web account that states a full number never
// bridges to an api account whose full number differs. Ambiguity in
// either tier raises a clear error rather than silently mismapping.
type Connection struct {
	api *apiReader
	web *webReader

	// bridge resolves the web account_external_id (suffix) to the
	// gold account id: the api hashValue, or with web alone the full
	// account number. Built on the first Snapshots/Transactions call.
	bridge silver.Lazy[map[string]string]

	// apiStartByHash caches where each api account's history
	// begins (apiCoverageStart) for the transactions splice. Built on
	// first use, as bridge is.
	apiStartByHash silver.Lazy[map[string]int64]

	// symbolToCUSIP resolves a ticker (the schwab-web silver's
	// instrument_key) to the matching CUSIP (the schwab-api
	// silver's preferredInstrumentKey). Lets web transactions
	// land their InstrumentExternalID on the same gold
	// instruments row the api side registered — so the symbol /
	// name / asset_class columns populate via the LEFT JOIN
	// without a second instrument-emit on the web side.
	symbolToCUSIP silver.Lazy[map[string]string]
}

// Close releases both readers. Safe to call multiple times, and on a
// Connection Open is still assembling.
func (c *Connection) Close() error {
	var apiErr, webErr error
	if c.api != nil {
		apiErr = c.api.Close()
		c.api = nil
	}
	if c.web != nil {
		webErr = c.web.Close()
		c.web = nil
	}
	return errors.Join(apiErr, webErr)
}

// feeds are the configured subsources, api first. Each reads every
// account of the source: it is observed through the later of the two.
func (c *Connection) feeds() silver.Feeds {
	f := silver.Feeds{Kind: "schwab", Whole: true}
	if c.api != nil {
		f.List = append(f.List, silver.Feed{Name: "api", Status: c.api.Status, ChangeWindow: c.api.ChangeWindow})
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

// Snapshots emits the merged stream. When only api is configured,
// the orchestrator is a thin passthrough.
func (c *Connection) Snapshots(ctx context.Context, w canonical.Window) (silver.SnapshotStream, error) {
	if c.web == nil {
		// api-only — thin passthrough.
		return c.api.Snapshots(ctx, w)
	}
	bridge, err := c.ensureBridge(ctx)
	if err != nil {
		return nil, err
	}

	streams := make([]silver.SnapshotStream, 0, 3)

	hist, err := c.web.snapshotsHistorical(ctx, w, bridge, c.api == nil)
	if err != nil {
		return nil, fmt.Errorf("schwab web Snapshots (historical): %w", err)
	}
	streams = append(streams, hist)
	// api's Snapshots also surfaces accounts. The per-column upsert in
	// gold merges web's nickname (emitted below) with api's other
	// account columns.
	if c.api != nil {
		s, err := c.api.Snapshots(ctx, w)
		if err != nil {
			return nil, fmt.Errorf("schwab api Snapshots: %w", err)
		}
		streams = append(streams, s)
	}
	dims, err := c.snapshotsWebDimensions(ctx, w, bridge)
	if err != nil {
		return nil, fmt.Errorf("schwab web Snapshots (dimensions): %w", err)
	}
	streams = append(streams, dims)
	return silver.NewConcatSnapshotStream(streams), nil
}

// snapshotsWebDimensions emits only the AccountChange rows from
// the web side (with bridged ids). The web silver carries no live
// positions or cash; those come from api.
func (c *Connection) snapshotsWebDimensions(
	ctx context.Context,
	w canonical.Window,
	bridge map[string]string,
) (silver.SnapshotStream, error) {
	if !w.HasChanges {
		return silver.NewSnapshotStream(nil), nil
	}
	times, err := dumpTimesInWindow(ctx, c.web.db, w)
	if err != nil {
		return nil, fmt.Errorf("schwab web: %w", err)
	}
	byTime := silver.NewBatches(times)
	if err := c.web.snapshotsDimensions(ctx, w, byTime, bridge, c.api == nil); err != nil {
		return nil, err
	}
	batches := slices.DeleteFunc(byTime.Sorted(), func(b canonical.SnapshotBatch) bool {
		return len(b.Accounts) == 0
	})
	return silver.NewSnapshotStream(batches), nil
}

// Transactions emits the api transactions alone when web is not
// configured. With both, each account's history splits at its
// api-coverage-start: web emits the rows of the days before its day
// (webCutoff), api the rows from it on. With web alone, every web row
// is emitted, with no cut.
func (c *Connection) Transactions(ctx context.Context, w canonical.Window) (silver.TransactionStream, error) {
	if c.web == nil {
		return c.api.Transactions(ctx, w)
	}
	bridge, err := c.ensureBridge(ctx)
	if err != nil {
		return nil, err
	}
	apiStart, err := c.ensureAPIStart(ctx)
	if err != nil {
		return nil, err
	}
	symbolBridge, err := c.ensureSymbolBridge(ctx)
	if err != nil {
		return nil, err
	}

	streams := make([]silver.TransactionStream, 0, 2)
	webTxs, err := c.web.transactionsBeforeAPIStart(ctx, w, bridge, apiStart, symbolBridge)
	if err != nil {
		return nil, fmt.Errorf("schwab web Transactions: %w", err)
	}
	streams = append(streams, webTxs)
	if c.api != nil {
		s, err := c.api.Transactions(ctx, w)
		if err != nil {
			return nil, fmt.Errorf("schwab api Transactions: %w", err)
		}
		streams = append(streams, silver.MapTransactions(s, apiFromCoverageStart(apiStart)))
	}
	return silver.NewConcatTransactionStream(streams), nil
}

// apiFromCoverageStart drops the api rows dated before their account's
// coverage start: the strays apiCoverageStart set aside, whose period
// the web side books. Where an account has no strays its start is its
// first row, so nothing is dropped.
func apiFromCoverageStart(start map[string]int64) func(*canonical.TransactionBatch) {
	return func(b *canonical.TransactionBatch) {
		b.Transactions = slices.DeleteFunc(b.Transactions, func(tx canonical.TransactionChange) bool {
			at, ok := start[tx.AccountExternalID]
			return ok && tx.OccurredAt < at
		})
	}
}

// ensureBridge builds the web suffix → account id map on first use and
// caches the result. The id is the api hashValue, or with web alone the
// full account number. Returns the cached value on
// subsequent calls; returns the cached error if the build failed.
func (c *Connection) ensureBridge(ctx context.Context) (map[string]string, error) {
	return c.bridge.Get(func() (map[string]string, error) {
		switch {
		case c.web == nil:
			return map[string]string{}, nil
		case c.api == nil:
			return webOnlyBridge(ctx, c.web.db)
		}
		return buildAccountBridge(ctx, c.api.db, c.web.db)
	})
}

// ensureSymbolBridge builds the web ticker → api CUSIP map on
// first use and caches the result.
func (c *Connection) ensureSymbolBridge(ctx context.Context) (map[string]string, error) {
	return c.symbolToCUSIP.Get(func() (map[string]string, error) {
		if c.api == nil {
			// Web alone: no CUSIPs to resolve a ticker to, so a web row
			// keeps its own key, as the historical positions do.
			return map[string]string{}, nil
		}
		return c.api.symbolToCUSIPBridge(ctx)
	})
}

// symbolToCUSIPBridge scans schwab-api silver positions for
// (symbol, cusip) pairs: in the columns of migration 0006, or in the
// payload of an older silver (holdingRead). When a symbol maps
// unambiguously to one CUSIP, it's added to the bridge. Symbol→CUSIP
// conflicts (the same ticker reused by Schwab for different securities
// over time, which is rare but possible) are skipped — the web side
// then falls back to the ticker, leaving the symbol column
// blank rather than mismapping.
func (c *apiReader) symbolToCUSIPBridge(ctx context.Context) (map[string]string, error) {
	holding, err := c.holdingRead(ctx)
	if err != nil {
		return nil, err
	}
	pair := `symbol AS sym, cusip`
	if !holding.columns {
		pair = `json_extract(payload,'$.instrument.symbol') AS sym,
                json_extract(payload,'$.instrument.cusip')  AS cusip`
	}
	q := `
SELECT DISTINCT ` + pair + `
  FROM positions
 WHERE sym  IS NOT NULL AND sym  != ''
   AND cusip IS NOT NULL AND cusip != ''`
	candidates := map[string]map[string]struct{}{}
	if err := silver.ScanRows(ctx, c.db, "schwab symbol bridge", q, func(rows *sql.Rows) error {
		var sym, cusip string
		if err := rows.Scan(&sym, &cusip); err != nil {
			return err
		}
		if candidates[sym] == nil {
			candidates[sym] = map[string]struct{}{}
		}
		candidates[sym][cusip] = struct{}{}
		return nil
	}); err != nil {
		return nil, err
	}
	out := make(map[string]string, len(candidates))
	for sym, cusips := range candidates {
		if len(cusips) == 1 {
			for c := range cusips {
				out[sym] = c
			}
		}
	}
	return out, nil
}

// webInstrument is the gold instrument id of a web-side key: the api
// CUSIP when the bridge knows the ticker, so the row lands on the
// instruments row the api side registered (and its symbol, name and
// asset class join in), else the key as stored. A CUSIP or an option
// contract passes through unchanged.
func webInstrument(key string, symbolToCUSIP map[string]string) string {
	if cusip, ok := symbolToCUSIP[key]; ok {
		return cusip
	}
	return key
}

// buildAccountBridge reads (hashValue, accountNumber) from api
// and account suffixes from web, then resolves each web account
// in two tiers:
//
//  1. Exact — when the web payload carries a non-empty
//     `account_number_full` (the number as printed on statement
//     PDFs, e.g. "1234-5678"), both sides are reduced to their
//     digit sequences and compared for equality. The UI suffix
//     is by construction the trailing digits of the account
//     number, so a full number that doesn't end in the
//     account's own suffix can only be a mis-parsed statement
//     header and fails loudly. Two api accounts can't share a
//     full number, but the case is guarded with the same loud
//     failure as the suffix tier. A full number matching no api
//     account falls through to the suffix tier.
//  2. Suffix — the web suffix is matched against the trailing
//     digits of the api accountNumbers. Fails loudly on
//     ambiguity. Where the web side states a full number, an api
//     number is the same account's only if one of the two is the
//     tail of the other (a print that drops leading digits). Any
//     other api number is a known, different account and is
//     skipped, whatever its last digits.
//
// Uses the latest snapshot per account on the api side so a
// closed account that no longer appears in the most-recent dump
// still participates if it was historically present; on the web
// side every account ever seen participates, with the newest
// non-empty `account_number_full` winning.
func buildAccountBridge(ctx context.Context, api, web *sql.DB) (map[string]string, error) {
	const qAPI = `
SELECT a.account_external_id, a.account_number
  FROM accounts a
  JOIN (SELECT account_external_id, MAX(snapshot_at) AS s
          FROM accounts GROUP BY account_external_id) m
    ON a.account_external_id = m.account_external_id
   AND a.snapshot_at = m.s
 WHERE a.account_number IS NOT NULL`
	apiAccts := make(map[string]string) // hashValue → accountNumber
	if err := silver.ScanRows(ctx, api, "schwab bridge api scan", qAPI, func(rows *sql.Rows) error {
		var hash, num string
		if err := rows.Scan(&hash, &num); err != nil {
			return err
		}
		apiAccts[hash] = num
		return nil
	}); err != nil {
		return nil, err
	}

	suffixes, fulls, err := webFullNumbers(ctx, web)
	if err != nil {
		return nil, err
	}

	bridge := make(map[string]string, len(suffixes))
	for _, suffix := range suffixes {
		full := digitsOnly(fulls[suffix])
		if full != "" {
			// A full number that doesn't end in the account's
			// own suffix can only be a mis-parsed statement
			// header; refuse rather than rebridge the account's
			// history onto the wrong api hashValue.
			if !strings.HasSuffix(full, digitsOnly(suffix)) {
				return nil, fmt.Errorf("schwab bridge: full account number for web suffix %q does not end in that suffix (suspect statement parse); refusing to bridge", suffix)
			}
			var matches []string
			for hash, num := range apiAccts {
				if digitsOnly(num) == full {
					matches = append(matches, hash)
				}
			}
			if len(matches) == 1 {
				bridge[suffix] = matches[0]
				continue
			}
			if len(matches) > 1 {
				return nil, fmt.Errorf("schwab bridge: web account number for suffix %q matches %d api accounts, so the web account cannot be bridged", suffix, len(matches))
			}
			// No exact counterpart — fall through to the suffix
			// heuristic.
		}
		var matches []string
		for hash, num := range apiAccts {
			if d := digitsOnly(num); full != "" && !strings.HasSuffix(d, full) && !strings.HasSuffix(full, d) {
				continue // a known, different number
			}
			if strings.HasSuffix(num, suffix) {
				matches = append(matches, hash)
			}
		}
		switch len(matches) {
		case 0:
			// Web-only account (e.g. closed or web-only-enrolled).
			// Skip silently — rows referencing this suffix will be
			// dropped by the readers' bridge lookup, with no orphan
			// gold rows.
		case 1:
			bridge[suffix] = matches[0]
		default:
			return nil, fmt.Errorf("schwab bridge: web suffix %q matches %d api accounts, so the web account cannot be bridged", suffix, len(matches))
		}
	}
	return bridge, nil
}

// webOnlyBridge maps each web suffix to its full account number, the
// account's id when the web silver is configured alone. The newest
// non-empty `account_number_full` wins, as in buildAccountBridge, and a
// full number that does not end in its suffix is refused for the same
// reason. A suffix with no full number has no id to key it by, so it
// fails the load rather than reaching gold under its last digits.
func webOnlyBridge(ctx context.Context, web *sql.DB) (map[string]string, error) {
	suffixes, fulls, err := webFullNumbers(ctx, web)
	if err != nil {
		return nil, err
	}
	bridge := make(map[string]string, len(suffixes))
	for _, suffix := range slices.Sorted(slices.Values(suffixes)) {
		number := digitsOnly(fulls[suffix])
		switch {
		case number == "":
			return nil, fmt.Errorf("schwab: web account %q states no full account number, so it has no id without the api silver", suffix)
		case !strings.HasSuffix(number, digitsOnly(suffix)):
			return nil, fmt.Errorf("schwab: full account number for web suffix %q does not end in that suffix (suspect statement parse)", suffix)
		}
		bridge[suffix] = number
	}
	return bridge, nil
}

// webFullNumbers reads every account the web silver has seen, in the
// order it first appears, and the full account number each states: the
// newest non-empty `account_number_full`, empty where none states one.
// Both bridges read it, so they agree on which number an account has.
func webFullNumbers(ctx context.Context, web *sql.DB) ([]string, map[string]string, error) {
	var suffixes []string
	fulls := map[string]string{}
	if err := silver.ScanRows(ctx, web, "schwab bridge web scan", `
SELECT account_external_id,
       COALESCE(json_extract(payload, '$.account_number_full'), '')
  FROM accounts
 ORDER BY snapshot_at, rowid`, func(rows *sql.Rows) error {
		var suffix, full string
		if err := rows.Scan(&suffix, &full); err != nil {
			return err
		}
		if _, seen := fulls[suffix]; !seen {
			suffixes = append(suffixes, suffix)
			fulls[suffix] = full
		} else if full != "" {
			fulls[suffix] = full
		}
		return nil
	}); err != nil {
		return nil, nil, err
	}
	return suffixes, fulls, nil
}

// digitsOnly reduces an account number to its digit sequence,
// dropping separators and whitespace ("1234-5678" → "12345678")
// so numbers compare equal regardless of print formatting.
func digitsOnly(s string) string {
	var b strings.Builder
	for _, r := range s {
		if '0' <= r && r <= '9' {
			b.WriteByte(byte(r))
		}
	}
	return b.String()
}

// ensureAPIStart caches, per api account hash, where the api history
// begins (apiCoverageStart). Web transactions from that instant's day
// on are dropped (webCutoff; the api side covers them); web
// transactions before it are the backfill, and api rows before the
// instant are dropped in their favor.
//
// Accounts with no api transactions at all (start absent from the
// map) get NO web-side filter — web rows pass through unfiltered.
func (c *Connection) ensureAPIStart(ctx context.Context) (map[string]int64, error) {
	return c.apiStartByHash.Get(func() (map[string]int64, error) {
		out := map[string]int64{}
		if c.api == nil {
			return out, nil // web alone: no cut
		}
		apiTimes, err := accountTimestamps(ctx, c.api.db, nil)
		if err != nil {
			return nil, fmt.Errorf("schwab apiStartByHash: %w", err)
		}
		webTimes := map[string][]int64{}
		if c.web != nil {
			bridge, err := c.ensureBridge(ctx)
			if err != nil {
				return nil, err
			}
			if webTimes, err = accountTimestamps(ctx, c.web.db, bridge); err != nil {
				return nil, fmt.Errorf("schwab apiStartByHash: %w", err)
			}
		}
		for hash, times := range apiTimes {
			out[hash] = apiCoverageStart(times, webTimes[hash])
		}
		return out, nil
	})
}

// accountTimestamps reads every transaction timestamp of a silver,
// ascending per account. With a bridge the web suffixes are translated
// to api hashes and an unbridged account is skipped.
func accountTimestamps(ctx context.Context, db *sql.DB, bridge map[string]string) (map[string][]int64, error) {
	out := map[string][]int64{}
	if err := silver.ScanRows(ctx, db, "", `
SELECT account_external_id, timestamp
  FROM transactions
 ORDER BY account_external_id, timestamp`, func(rows *sql.Rows) error {
		var account string
		var ts int64
		if err := rows.Scan(&account, &ts); err != nil {
			return err
		}
		if bridge != nil {
			hash, ok := bridge[account]
			if !ok {
				return nil
			}
			account = hash
		}
		out[account] = append(out[account], ts)
		return nil
	}); err != nil {
		return nil, err
	}
	// Several web suffixes can bridge to one hash; each arrived sorted
	// on its own.
	for account := range out {
		slices.Sort(out[account])
	}
	return out, nil
}

// apiStrayGap is how long an api account can fall silent after its
// first rows before those rows are suspected of predating its history.
const apiStrayGap = 30 * 86400

// apiCoverageStart returns where an api account's history begins,
// given its api and web transaction timestamps, both ascending.
//
// Normally that is its first row. The api can also return a row from
// well before its history proper — one trade from months earlier, then
// silence until the account's rows begin in earnest — and taken as the
// start, that stray hides every web row in between, which the api does
// not have. So a leading row followed by more than apiStrayGap of api
// silence, during which the web books the account as active, is a
// stray, and the history starts at the next row. The web's activity is
// the evidence: an account that was simply quiet shows none, and keeps
// its first row as its start. The evidence stops at the start of the
// next row's day, because the web stamps a row at midnight: its copy of
// that very row would otherwise count as activity in the silence.
func apiCoverageStart(api, web []int64) int64 {
	i := 0
	for i+1 < len(api) && api[i+1]-api[i] > apiStrayGap &&
		anyBetween(web, api[i], webCutoff(api[i+1])) {
		i++
	}
	return api[i]
}

// webCutoff is the first instant the web side leaves to the api: the
// start of the UTC day an account's api history begins on. The web
// stamps a row at midnight and the api at its real instant, so a cut at
// the instant itself would pass the web's copy of every api row of that
// day. The api download asks for whole days, so it holds all of the day.
func webCutoff(apiStart int64) int64 {
	return apiStart - apiStart%86400
}

// anyBetween reports whether a sorted slice holds a value strictly
// between lo and hi.
func anyBetween(sorted []int64, lo, hi int64) bool {
	j, _ := slices.BinarySearch(sorted, lo+1)
	return j < len(sorted) && sorted[j] < hi
}
