package erstebankat

import (
	"strings"
	"unicode"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/bank"
)

// checkingTypes are the George transaction types (`txType`) of a checking
// row whose direction is its sign: a card payment, an ATM withdrawal, a
// direct debit (CASHCOLLECTION), a standing order, a transfer entered by
// hand or by the bank (MANUAL, OTHER).
var checkingTypes = map[string]bool{
	"ATM": true, "CASHCOLLECTION": true, "MANUAL": true, "OTHER": true,
	"POSPAYMENT": true, "STANDINGORDER": true,
}

// closingType is the George transaction type of an account closing
// (checkingTxKind).
const closingType = "BANKFEE"

// txKind kinds a ledger row. Money out is negative on both ledgers, as in
// gold, so every amount keeps George's sign: resign is false. A card row's
// kind follows that sign, so forcing the kind's canonical sign would change
// nothing. A type the rules do not know falls back by the sign of the
// amount, so the row still counts in cash flow and spending, and the raw
// type stays in the payload. Only an account closing's kind reads its
// text, so no other row decodes its payload for it.
func txKind(r bank.Row, card bool) (kind canonical.TxKind, known, resign bool) {
	if card {
		kind, known = cardTxKind(r.Kind, merchant(r.Payload), r.Amount)
	} else {
		text := ""
		if r.Kind == closingType {
			text = r.Description + " " + memo(r.Payload)
		}
		kind, known = checkingTxKind(r.Kind, text, r.Amount)
	}
	return kind, known, false
}

// checkingTxKind maps a checking row and reports whether its type was
// recognized. An unrecognized type is a withdrawal or a deposit by its
// sign.
//
// BANKFEE is the account-closing entry (Abschluss), which carries the
// account fee, the interest either way, and the capital-gains tax withheld
// on credit interest, as a row each or as one row that lists them. A row
// that names one part takes its kind: KESt (Kapitalertragsteuer) is the
// tax, Zins the interest, and anything else a fee. A row that names more
// than one part books their sum, so its sign sets the kind: interest when
// it credits the account (interest net of the tax), a fee when it charges
// it.
func checkingTxKind(txType, text string, amt canonical.Decimal) (canonical.TxKind, bool) {
	if txType == closingType {
		tax, interest, fee := closingParts(text)
		switch n := btoi(tax) + btoi(interest) + btoi(fee); {
		case n > 1 && amt.IsNegative():
			return canonical.TxKindFee, true
		case n > 1, interest:
			return canonical.TxKindInterest, true
		case tax:
			return canonical.TxKindTax, true
		default:
			return canonical.TxKindFee, true
		}
	}
	known := checkingTypes[txType]
	if amt.IsNegative() {
		return canonical.TxKindWithdrawal, known
	}
	return canonical.TxKindDeposit, known
}

// closingParts says which parts of an account closing a text names: the
// tax (KESt), interest (a word with Zins, but not the Zinsen of "KESt auf
// Zinsen", which the tax is levied on), and the account fee
// (Kontoführung, Entgelt, Spesen, Gebühr).
func closingParts(text string) (tax, interest, fee bool) {
	words := strings.FieldsFunc(strings.ToUpper(text), func(r rune) bool {
		return !unicode.IsLetter(r)
	})
	for i, w := range words {
		switch {
		case strings.HasPrefix(w, "KEST"):
			tax = true
		case strings.Contains(w, "ZINS"):
			levied := i >= 2 && words[i-1] == "AUF" && strings.HasPrefix(words[i-2], "KEST")
			interest = interest || !levied
		case strings.HasPrefix(w, "KONTOFÜHRUNG"), strings.HasPrefix(w, "ENTGELT"),
			strings.HasPrefix(w, "SPESEN"), strings.HasPrefix(w, "GEBÜHR"):
			fee = true
		}
	}
	return tax, interest, fee
}

func btoi(b bool) int {
	if b {
		return 1
	}
	return 0
}

// cardTxKind maps a card row and reports whether its type was recognized.
// George books every card row as CREDITCARD, so the kind comes from the
// row's shape: a charge is a purchase, a credit from a merchant (it carries
// the merchant category code) a refund, and a credit with no merchant the
// repayment of the card. A row of another type is a purchase or a card
// payment by its sign.
func cardTxKind(txType string, merchant bool, amt canonical.Decimal) (canonical.TxKind, bool) {
	known := txType == "CREDITCARD"
	switch {
	case amt.IsNegative():
		return canonical.TxKindPurchase, known
	case merchant && known:
		return canonical.TxKindRefund, true
	default:
		return canonical.TxKindCardPayment, known
	}
}
