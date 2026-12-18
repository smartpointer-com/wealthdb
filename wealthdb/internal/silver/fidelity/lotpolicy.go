package fidelity

import (
	"regexp"
	"strings"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/lots"
)

// lotPolicy is the lot policy of the fidelity kind, which also reads
// the svb statements (docs/LOTS.md §6). Fees unknown: the statements do
// not say whether commission is in an amount. Dated by settlement: a
// row's date is its settlement or effective date. What a row does to the
// lots, where its kind does not say, is its action (lotAction).
func lotPolicy() *lots.Policy {
	p := lots.TradingPolicy()
	p.DatedBySettlement = true
	return &p
}

// optionLeg matches the statements' option legs, "PUT (XYZ)" and "CALL
// (XYZ)", which name the underlying and nothing of the contract, so the
// adapter keys them on the stock.
var optionLeg = regexp.MustCompile(`\b(PUT|CALL) \(`)

// lotAction is what a row of kind with narrative description does to
// the lots of its instrument where its kind does not say it. An option
// leg is no event of the stock it is keyed on, whatever its kind: its
// contracts are not shares, and its cost is not theirs. A leg keyed on
// the contract's own symbol moves no lot either: contracts get none. A
// corporate action reads by the action its narrative opens with.
// Mergers, conversions, name changes, reverse splits, tenders for new
// shares and distributions of shares all pair their legs.
func lotAction(kind canonical.TxKind, description string) canonical.TxAction {
	d := strings.ToUpper(description)
	switch {
	case optionLeg.MatchString(d):
		return canonical.TxActionIgnore
	case kind != canonical.TxKindCorporateAction:
		return ""
	case strings.HasPrefix(d, "RETURN OF CAPITAL"):
		return canonical.TxActionReturnOfCapital
	case strings.HasPrefix(d, "IN LIEU OF"):
		return canonical.TxActionCashInLieu
	case strings.HasPrefix(d, "EXPIRED"):
		return canonical.TxActionExpiry
	}
	return canonical.TxActionReorganization
}

// cancelAction marks a trade's cancellation: "SELL CANCEL CANCELED TRADE
// AS OF 01-02-24 …". The export books it under the verb of the trade it
// cancels, for the opposite quantity and amount.
var cancelAction = regexp.MustCompile(`(?i)\bCANCEL(?:L?ED)?\b`)

// cancelAsOf is the day a cancellation names its trade by, printed
// 01-02-24 or Jan-02-2024.
var cancelAsOf = regexp.MustCompile(`(?i)\bAS OF (\d{2}-\d{2}-\d{2}|[A-Z]{3}-\d{2}-\d{4})\b`)

// isCancel reports whether tx cancels a trade.
func isCancel(tx *canonical.TransactionChange) bool {
	return (tx.Kind == canonical.TxKindBuy || tx.Kind == canonical.TxKindSell) &&
		tx.Description != nil && cancelAction.MatchString(*tx.Description)
}

// settleCancels states what a trade's cancellation does to the lots.
// Read by its kind it would be a second trade: a canceled sale a second
// disposal, a canceled purchase a second lot. A cancellation and the
// trade it names move no lot, so the trade's lot keeps its date and its
// basis. The trade it names is the one booked at or before it on the
// same account and security, under the same kind, for the opposite
// quantity and amount; where several are, the one on the day it names.
// Where no such trade is, or several remain, the cancellation moves the
// shares by its quantity's sign: back in after a sale, out after a
// purchase. A row an earlier rule already set aside, an option leg,
// stays aside.
func settleCancels(txs []canonical.TransactionChange) {
	paired := map[int]bool{}
	for ci := range txs {
		c := &txs[ci]
		if !isCancel(c) {
			continue
		}
		var named []int
		for i := range txs {
			if i != ci && !paired[i] && !isCancel(&txs[i]) && cancels(c, &txs[i]) {
				named = append(named, i)
			}
		}
		if day, ok := cancelDay(*c.Description); ok && len(named) > 1 {
			var on []int
			for _, i := range named {
				if txs[i].OccurredAt/86400 == day {
					on = append(on, i)
				}
			}
			if len(on) > 0 {
				named = on
			}
		}
		if len(named) == 1 {
			paired[named[0]] = true
			c.Action, txs[named[0]].Action = canonical.TxActionIgnore, canonical.TxActionIgnore
			continue
		}
		if c.Action != "" || c.Quantity == nil {
			continue
		}
		switch c.Quantity.Sign() {
		case 1:
			c.Action = canonical.TxActionIn
		case -1:
			c.Action = canonical.TxActionOut
		}
	}
}

// cancels reports whether c, a cancellation, can name t: the same
// account, security and kind, booked no later, for the opposite
// quantity and amount.
func cancels(c, t *canonical.TransactionChange) bool {
	return t.AccountExternalID == c.AccountExternalID && t.Kind == c.Kind &&
		t.InstrumentExternalID != nil && c.InstrumentExternalID != nil &&
		*t.InstrumentExternalID == *c.InstrumentExternalID &&
		t.OccurredAt <= c.OccurredAt &&
		opposite(t.Quantity, c.Quantity) && opposite(t.NetAmount, c.NetAmount)
}

// opposite reports whether a and b are both stated and sum to zero.
func opposite(a, b *canonical.Decimal) bool {
	return a != nil && b != nil && !a.IsZero() && a.Add(*b).IsZero()
}

// cancelDay is the UTC day, in days since the epoch, that a
// cancellation's Action names its trade by.
func cancelDay(action string) (int64, bool) {
	m := cancelAsOf.FindStringSubmatch(action)
	if m == nil {
		return 0, false
	}
	for _, layout := range []string{"01-02-06", "Jan-02-2006"} {
		if t, err := time.Parse(layout, m[1]); err == nil {
			return t.Unix() / 86400, true
		}
	}
	return 0, false
}
