package schwab

import (
	"regexp"
	"strings"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
)

// kindFor maps a Schwab transaction `type` (the value silver stores
// in the `kind` column) to a canonical TxKind. Sign-driven types
// (TRADE, ELECTRONIC_FUND) split on the net amount.
//
// A TRADE that moves no cash buys and sells nothing: Schwab books a
// "System transfer" that way, restating a holding at its cost while the
// shares stay put. It is other, which the lot engine leaves alone
// (lotpolicy.go). A TRADE whose security leg states a negative quantity
// is a sale whatever its net amount: a sale whose fees exceed its
// proceeds costs cash and still disposes of the shares.
//
// RECEIVE_AND_DELIVER carries a zero net amount, so it splits on the
// description and on the security leg's quantity (nil when the row
// has no security leg); settleDeliveries then refines it against the
// row's siblings.
//
// DIVIDEND_OR_INTEREST is split via the payload's `description`
// because the Schwab API ships only the cash leg on those rows —
// the transferItems' assetType is always CURRENCY, so the security
// kind (ETF dividend vs treasury coupon vs cash sweep) is only
// recoverable from the free-text description.
//
// JOURNAL splits on the description too: Schwab books withholding,
// depositary fees and cash in lieu as journals (journalShapes).
//
// Unrecognized types fall through to TxKindOther; the raw type is
// preserved in the transaction's payload.
//
// See docs/adapters/schwab.md §5.
func kindFor(rawType string, netAmount canonical.Decimal, quantity *canonical.Decimal, description string) canonical.TxKind {
	switch rawType {
	case "TRADE":
		// Schwab convention: buy → negative cash (money out), sell
		// → positive cash. The kind inverts it because gold's TxKind is
		// instrument-centric.
		switch {
		case netAmount.IsZero():
			return canonical.TxKindOther
		case quantity != nil && quantity.IsNegative():
			return canonical.TxKindSell
		case netAmount.IsNegative():
			return canonical.TxKindBuy
		}
		return canonical.TxKindSell

	case "JOURNAL":
		return journalKind(description, netAmount, quantity)

	case "DIVIDEND_OR_INTEREST":
		if isInterestDescription(description) {
			return canonical.TxKindInterest
		}
		return canonical.TxKindDividend

	case "WIRE_IN", "CASH_RECEIPT":
		return canonical.TxKindDeposit

	case "WIRE_OUT", "CASH_DISBURSEMENT":
		return canonical.TxKindWithdrawal

	case "ELECTRONIC_FUND":
		if netAmount.IsNegative() {
			return canonical.TxKindWithdrawal
		}
		return canonical.TxKindDeposit

	case "RECEIVE_AND_DELIVER":
		if isCorporateActionDescription(description) {
			return canonical.TxKindCorporateAction
		}
		if quantity != nil && quantity.IsNegative() {
			return canonical.TxKindTransferOut
		}
		return canonical.TxKindTransferIn

	default:
		// Includes SMA_ADJUSTMENT, MEMORANDUM, MONEY_MARKET, and
		// anything new Schwab adds without an adapter update.
		return canonical.TxKindOther
	}
}

// journalShapes are the cash rows Schwab books as a JOURNAL that move no
// money between accounts, by the words their description holds. Schwab
// spells them as the transaction history and the statements do (webKind,
// catchAllShapes), or in full:
//
//   - tax withheld from a non-resident's dividend ("NRA Tax Adj",
//     "NRA Withholding"), its adjustment for a prior year ("Pr Yr NRA
//     Tax") and a foreign tax ("Foreign Tax Paid") are tax;
//   - a depositary's fee on an ADR ("ADR Mgmt Fee", "ADR Pass Thru Fee")
//     is a fee;
//   - cash paid in lieu of a fractional share is a corporate action, as
//     the web feed and the other adapters book it. The lot engine reads
//     it as cash in lieu (lotpolicy.go).
//
// The API's sign stays on each.
var journalShapes = []struct {
	words *regexp.Regexp
	kind  canonical.TxKind
}{
	{regexp.MustCompile(`(?i)\bNRA\b|\bNON-?RESIDENT\b|\bWITHHOLDING\b|\bFOREIGN TAX\b|\bFRGN TAX\b|\bPR(?:IOR)? (?:YR|YEAR)\b.*\bTAX\b`),
		canonical.TxKindTax},
	{regexp.MustCompile(`(?i)\b(?:ADR|DEPOSITARY)\b.*\bFEES?\b`), canonical.TxKindFee},
	{cashInLieu, canonical.TxKindCorporateAction},
}

// cashInLieu matches the description of cash paid in lieu of a
// fractional share.
var cashInLieu = regexp.MustCompile(`(?i)\bIN LIEU\b`)

// cashMovement matches the words a JOURNAL that moves cash between
// accounts carries: a sweep to or from the bank, a transfer of funds
// between account types, a journal to or from another account, or an
// account number behind TO, FR or FRM. "FUNDS" is plural only: a
// security's name can end in "FUND".
var cashMovement = regexp.MustCompile(
	`(?i)\b(?:SWEEP|TRF|TRANSFER|XFER|JOURNAL|JOURNALED|JRNL|FUNDS|MONEYLINK|ACH)\b` +
		`|\b(?:TO|FRM?|FROM) ?\d{4,}`)

// depositaryReceipt matches a security name that marks a depositary
// receipt. "DEPOSITARY SHARES" alone is a domestic preferred share and
// does not.
var depositaryReceipt = regexp.MustCompile(
	`(?i)\b(?:ADRS?|ADS|F?(?:UN)?SPONSORED|DEPOSITARY RECEIPTS?)\b`)

// journalKind maps a JOURNAL by its description (journalShapes) first.
//
// The API also books a non-resident's withholding and a depositary's fee
// as a JOURNAL that names only the security: cash alone, with no
// security leg and no word that says which it is. Such a row, a cash
// JOURNAL that moves an amount and whose description names no move of
// cash (cashMovement), is a fee when the security is a depositary
// receipt and a tax otherwise. That reads a receipt's foreign tax as a
// fee; both are charges, and a refund of either keeps its positive sign.
//
// Any other JOURNAL, an internal move of cash or shares, is a journal.
func journalKind(description string, netAmount canonical.Decimal, quantity *canonical.Decimal) canonical.TxKind {
	for _, s := range journalShapes {
		if s.words.MatchString(description) {
			return s.kind
		}
	}
	if quantity == nil && !netAmount.IsZero() && strings.TrimSpace(description) != "" &&
		!cashMovement.MatchString(description) {
		if depositaryReceipt.MatchString(description) {
			return canonical.TxKindFee
		}
		return canonical.TxKindTax
	}
	return canonical.TxKindJournal
}

// corporateActionMarker matches the wording Schwab gives a
// RECEIVE_AND_DELIVER row that books a corporate action rather than a
// delivery: "REVERSE SPLIT EFF", "FORWARD SPLIT WITH STOCK SPLIT
// SHARES", "MANDATORY MERGER EFF", "Removed due to Expiration", and
// the like. Schwab splices the marker onto the security name, often
// with no space ("…INC XXXREVERSE SPLIT EFF"), so it is matched as a
// trailing word rather than a whole one.
var corporateActionMarker = regexp.MustCompile(
	`(?i)(SPLIT|MERGER|EXPIRATION|SPIN[ -]?OFF|NAME CHANGE)\b`)

func isCorporateActionDescription(d string) bool {
	return corporateActionMarker.MatchString(d)
}

// settleDeliveries refines the kinds of the RECEIVE_AND_DELIVER rows
// at idx against their siblings: the rows of the same account booked
// at the same instant, which is how Schwab books the legs of one
// event.
//
//   - A corporate action removes the old shares on a row carrying the
//     marker and books the new shares on a row carrying only the
//     security name. Every row of a group that holds a marked row is
//     therefore a corporate action.
//   - Otherwise, legs of one instrument whose quantities cancel move
//     shares between the account's cash and margin sub-accounts. They
//     are a journal, not a delivery.
//
// What remains keeps the per-row kind: a delivery in or out by the
// sign of its quantity.
//
// buildTransaction leaves a delivery's gross amount as Schwab states
// it, and each is signed here once its kind is settled. Signed for the
// per-row kind first, a row re-typed to a kind with no fixed sign
// would keep the transfer's sign rather than Schwab's.
func settleDeliveries(txs []canonical.TransactionChange, idx []int) {
	type groupKey struct {
		account string
		at      int64
	}
	groups := map[groupKey][]int{}
	for _, i := range idx {
		k := groupKey{txs[i].AccountExternalID, txs[i].OccurredAt}
		groups[k] = append(groups[k], i)
	}
	for _, g := range groups {
		corporate := false
		for _, i := range g {
			corporate = corporate || txs[i].Kind == canonical.TxKindCorporateAction
		}
		if corporate {
			for _, i := range g {
				txs[i].Kind = canonical.TxKindCorporateAction
			}
			continue
		}
		net := map[string]canonical.Decimal{}
		for _, i := range g {
			if t := txs[i]; t.InstrumentExternalID != nil && t.Quantity != nil {
				net[*t.InstrumentExternalID] = net[*t.InstrumentExternalID].Add(*t.Quantity)
			}
		}
		for _, i := range g {
			t := txs[i]
			if t.InstrumentExternalID == nil || t.Quantity == nil {
				continue
			}
			if n, ok := net[*t.InstrumentExternalID]; ok && n.IsZero() {
				txs[i].Kind = canonical.TxKindJournal
			}
		}
	}
	for _, i := range idx {
		txs[i].GrossAmount = canonical.ApplyCanonicalSign(txs[i].Kind, txs[i].GrossAmount)
	}
}

// isInterestDescription returns true when a DIVIDEND_OR_INTEREST
// payload's description identifies it as interest rather than a
// security dividend. Two families to catch:
//
//   - Cash-sweep interest: "BANK INT 010100-020100 SCHWAB BANK",
//     "SCHWAB1 INT 01/01-02/01", "INTEREST 01/01THRU 02/01",
//     "MARGIN INTEREST ...". These have stable, distinctive
//     prefixes — the leading token is what Schwab assigns and
//     never overlaps with a security name.
//
//   - Treasury coupon payments: descriptions like
//     "US TREASU NT 9.999%01/99UST NOTE DUE 01/15/99" or
//     "US TREASURY 9.999%01/99UST BOND DUE 01/15/99". The Schwab
//     API drops the instrument leg for DIVIDEND_OR_INTEREST so
//     assetType=TREASURY isn't available; the match falls back to
//     description substrings ("UST NOTE", "UST BOND") that only
//     appear in Treasury holdings.
//
// Anything else (ETF / equity dividends) returns false.
func isInterestDescription(d string) bool {
	if d == "" {
		return false
	}
	u := strings.ToUpper(d)

	switch {
	case strings.HasPrefix(u, "BANK INT "):
		return true
	case strings.HasPrefix(u, "SCHWAB1 INT "):
		return true
	case strings.HasPrefix(u, "MARGIN INTEREST "):
		return true
	case strings.HasPrefix(u, "INTEREST "):
		// Plain "INTEREST <date-range>" — covers margin-interest
		// rows that Schwab labels without the "MARGIN" prefix.
		return true
	case strings.HasPrefix(u, "CREDIT INTEREST "):
		return true
	case strings.HasPrefix(u, "BOND INTEREST "):
		return true
	}

	// Treasury coupons: the description splices the security name
	// twice, with "UST NOTE DUE" or "UST BOND DUE" appearing as a
	// substring. Distinctive enough that an equity dividend won't
	// trip it.
	if strings.Contains(u, "UST NOTE") || strings.Contains(u, "UST BOND") {
		return true
	}
	return false
}
