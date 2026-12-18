package schwab

import (
	"encoding/json"
	"regexp"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
)

// webKind maps a web row's kind to the canonical one. A word it does not
// know is TxKindOther. The api side's mapping is in kindmap.go.
//
// A reinvested dividend is two rows: the dividend and the purchase. A
// legacy statement files both under "Reinvest", and the row's own words
// say which it is (dividendForReinvest).
//
// The four option words are plain buys and sells, and so is a short sale.
//
// A statement prints the tax withheld from a dividend under "Dividend",
// with the action "NRATax". It is a tax row.
//
// A corporate action keeps the source's sign, because its cash can go
// either way.
//
// "Transfer Out" covers a delivery of securities and a payment of cash.
// The payload says which; cash books as a withdrawal, so that the
// spending reports see it.
//
// "MoneyLink Transfer", "Transfer" and a funds journal state no
// direction, so the amount's sign gives it. Whether such a move stays in
// the household is for gold to decide.
//
// A share journal, and a row without an amount, stay a journal.
//
// "Adjustment" and "Distribution" stay TxKindOther: neither word says
// whether the row moves cash or shares, or which way.
func webKind(s, action string, netAmount *canonical.Decimal, description *string, payload string) canonical.TxKind {
	switch s {
	case "Reinvest", "Reinvest Shares", "Reinvestment":
		if dividendForReinvest(action, description) {
			return canonical.TxKindDividend
		}
		return canonical.TxKindBuy
	case "Buy", "Buy to Open", "Buy to Close", "Purchase":
		return canonical.TxKindBuy
	case "Sell", "Sell to Open", "Sell to Close", "Sell Short", "Sale", "Redemption":
		return canonical.TxKindSell
	case "Cash Dividend", "Dividend", "Non-Qualified Div",
		"Qualified Dividend", "Reinvest Dividend",
		"Pr Yr Cash Div", "Special Dividend", "Special Qual Div":
		if withholdingAction.MatchString(action) {
			return canonical.TxKindTax
		}
		return canonical.TxKindDividend
	case "Bond Interest", "Credit Interest", "Interest",
		"Bank Interest", "Bank Interest Adj", "Margin Interest":
		return canonical.TxKindInterest
	case "Fee", "Service Fee", "ADR Mgmt Fee":
		return canonical.TxKindFee
	case "Foreign Tax Paid", "NRA Tax Adj", "Pr Yr NRA Tax", "Tax":
		return canonical.TxKindTax
	case "Deposit", "MoneyLink Deposit", "Funds Received", "Wire Received":
		return canonical.TxKindDeposit
	case "Withdrawal", "Wire Sent":
		return canonical.TxKindWithdrawal
	case "Transfer Out":
		// The third_party_distribution rows (INTEROP §8.2).
		if distributionIsCash(payload) {
			return canonical.TxKindWithdrawal
		}
		return canonical.TxKindTransferOut
	case "Transfer In":
		return canonical.TxKindTransferIn
	case "MoneyLink Transfer", "Transfer":
		return webTransferSide(netAmount)
	case "Security Transfer", "Journal", "Journaled Shares":
		return canonical.TxKindJournal
	case "Exchange", "Reorganized Issue", "Spin-off", "Spin-Off", "Merger",
		"Split", "Reverse Split", "Return Of Capital", "Cash In Lieu",
		"Litigation", "Unissued Rights Redemption":
		return canonical.TxKindCorporateAction
	case "Unknown":
		// The statement parser's catch-all holds option legs, ADR fees,
		// corporate actions and share journals. Its cash shapes are read
		// by the name the statement prints first (catchAllShapes); the
		// rest stays TxKindOther. A funds journal takes its direction
		// from the amount, as the undirected transfer words do.
		if description == nil {
			break
		}
		if fundsJournalDescription.MatchString(*description) {
			return webTransferSide(netAmount)
		}
		for _, shape := range catchAllShapes {
			if shape.name.MatchString(*description) {
				return shape.kind
			}
		}
	}
	return canonical.TxKindOther
}

// divForReinvest names the dividend side of a reinvestment: the legacy
// statements open the description with it, and the newer ones print it
// as the action, with or without its spaces.
var divForReinvest = regexp.MustCompile(`(?i)^Div\s*For\s*Reinvest`)

// dividendForReinvest reports whether a reinvestment row is the dividend
// and not the purchase it pays for.
func dividendForReinvest(action string, description *string) bool {
	return divForReinvest.MatchString(action) ||
		description != nil && divForReinvest.MatchString(*description)
}

// withholdingAction is the action of a withholding row a statement
// prints in its "Dividend" category: "NRATax", or the words apart.
var withholdingAction = regexp.MustCompile(`(?i)^NRA\s*Tax`)

// fundsJournalDescription names the funds journal inside the statement
// parser's "Unknown" bucket. Anchored, because the word has to lead: a
// narrative merely mentioning a journal is not one.
var fundsJournalDescription = regexp.MustCompile(`^Journaled Funds\b`)

// catchAllShapes are the other cash shapes of the statement parser's
// "Unknown" bucket, by the name the statement prints first. A short sale
// is cash raised by selling what the account does not hold (a stock, or
// an option written) and a cover the cash spent closing it; the rest are
// a pass-through or borrow fee, a withholding or its reclaim, and a
// fund's capital-gain payout or a dividend's correction. Anchored like
// the journal above. Whatever else the bucket carries — a share
// journal, an in-kind transfer, a corporate action, an expiry — moves
// no cash of its own and stays TxKindOther.
var catchAllShapes = []struct {
	name *regexp.Regexp
	kind canonical.TxKind
}{
	{regexp.MustCompile(`^Short Sale\b`), canonical.TxKindSell},
	{regexp.MustCompile(`^Cover Short\b`), canonical.TxKindBuy},
	{regexp.MustCompile(`^(?:ADR Pass Thru Fee|Service Fee)\b`), canonical.TxKindFee},
	{regexp.MustCompile(`^(?:Foreign Tax Paid|Frgn Tax Reclaim|NRA Withholding)\b`), canonical.TxKindTax},
	{regexp.MustCompile(`^(?:Adjust Dividend|LT Cap Gain|Short Term Cap Gn)\b`), canonical.TxKindDividend},
}

// webTransferSide reads an external transfer's direction off its amount, and
// refuses to guess one for a row that carries none.
func webTransferSide(netAmount *canonical.Decimal) canonical.TxKind {
	switch {
	case netAmount == nil || netAmount.IsZero():
		return canonical.TxKindJournal
	case netAmount.IsNegative():
		return canonical.TxKindWithdrawal
	default:
		return canonical.TxKindDeposit
	}
}

// webSigned orients a web row's figure. The transaction history export
// states a signed amount, which is kept: a tax or a fee refunded is a
// credit, and the kind's sign would book it as a second charge.
//
// A statement and a distribution letter print most figures as magnitudes
// and leave the direction to the section or the word — a reinvestment, a
// distribution's market value — so the kind's canonical sign is applied.
// A minus printed on an inflow is the exception and is kept: the
// statements print one only on a correction (a dividend clawed back),
// which the canonical sign would book as a second dividend.
//
// The statement parser's "Unknown" bucket keeps its sign whole. Its rows
// carry the figure as printed, a debit in parentheses, and the kind a
// shape in it is read as does not state a direction the row lacks: a
// withholding reclaimed is a tax row with a credit.
func webSigned(source, silverKind string, kind canonical.TxKind, amount *canonical.Decimal) *canonical.Decimal {
	if source == sourceTxHistoryJSON || silverKind == "Unknown" {
		return amount
	}
	signed := canonical.ApplyCanonicalSign(kind, amount)
	if amount != nil && amount.IsNegative() && signed != nil && signed.IsPositive() {
		return amount
	}
	return signed
}

// distributionIsCash reports whether a third_party_distribution row is a cash
// transfer (payload.transfer_kind == "cash"). Cash transfers may overlap a
// statement cash debit and are deduped against it; securities transfers
// (transfer_kind == "securities") are new data and are left untouched.
func distributionIsCash(payload string) bool {
	var p struct {
		TransferKind string `json:"transfer_kind"`
	}
	if err := json.Unmarshal([]byte(payload), &p); err != nil {
		return false
	}
	return p.TransferKind == "cash"
}
