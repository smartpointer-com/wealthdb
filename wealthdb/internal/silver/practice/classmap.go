package practice

import "github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"

// The bank's two account types.
const (
	typeChecking   = "Checking"
	typeInvestment = "Investment"
)

// typeTransfer is the bank's word for money moved between its own two
// accounts. The amount's sign is the direction.
const typeTransfer = "Transfer"

// statedBasis stamps the cost the bank states for the units held: their
// average cost. The bank charges no purchase fee (docs/DESIGN.md §7.4).
var statedBasis = canonical.Basis{
	Origin: canonical.BasisStated, Method: canonical.BasisMethodAverage, Fees: canonical.BasisFeesNone,
}

// accountKindFor maps the bank's account type to the account kind. A
// type other than the two falls through to other.
func accountKindFor(accountType string) canonical.AccountKind {
	switch accountType {
	case typeChecking:
		return canonical.AccountKindCash
	case typeInvestment:
		return canonical.AccountKindBrokerage
	}
	return canonical.AccountKindOther
}

// fundTaxonomy is the exposure of each kind of fund the bank names;
// every one is a fund (taxonomyFor, docs/TAXONOMY.md).
var fundTaxonomy = map[string]canonical.AssetClass{
	"Equity fund":   canonical.AssetClassPublicEquity,
	"Bond fund":     canonical.AssetClassFixedIncome,
	"Property fund": canonical.AssetClassRealEstate,
	"Gold fund":     canonical.AssetClassMetal,
}

// taxonomyFor is the pair of a fund of the bank's type. A type the map
// does not hold is (other, other).
func taxonomyFor(fundType string) (canonical.AssetClass, canonical.Vehicle) {
	if class, ok := fundTaxonomy[fundType]; ok {
		return class, canonical.VehicleFund
	}
	return canonical.AssetClassOther, canonical.VehicleOther
}

// txKinds is the kind of each transaction type whose direction the type
// itself states.
var txKinds = map[string]canonical.TxKind{
	"Deposit":  canonical.TxKindDeposit,
	"Payment":  canonical.TxKindWithdrawal,
	"Interest": canonical.TxKindInterest,
	"Buy":      canonical.TxKindBuy,
	"Dividend": canonical.TxKindDividend,
}

// txKindFor maps the bank's transaction type to the kind. A transfer is
// in or out by the sign of its amount, seen from the account. A type the
// bank adds later is other.
func txKindFor(txType string, amount *canonical.Decimal) canonical.TxKind {
	if txType == typeTransfer {
		if amount != nil && amount.IsNegative() {
			return canonical.TxKindTransferOut
		}
		return canonical.TxKindTransferIn
	}
	if kind, ok := txKinds[txType]; ok {
		return kind
	}
	return canonical.TxKindOther
}
