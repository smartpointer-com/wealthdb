package trumpaccount

import (
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// usd is the one currency the app serves.
const usd = "USD"

// accountType530A is the brokerage account type of a Trump account.
const accountType530A = "plan_530a_trump"

// displayName names every account: its nickname, which may hold the
// child's name, is the account's Nickname.
const displayName = "Trump Account"

// statedBasis stamps the clearing cost basis a position states,
// Robinhood's average cost, and derivedBasis its quantity at the average
// buy price where it states none for the quantity held. The app charges
// no commission, so the cost holds no purchase fee (docs/DESIGN.md §7.4).
var (
	statedBasis = canonical.Basis{
		Origin: canonical.BasisStated, Method: canonical.BasisMethodAverage, Fees: canonical.BasisFeesNone,
	}
	derivedBasis = canonical.Basis{
		Origin: canonical.BasisDerived, Method: canonical.BasisMethodAverage, Fees: canonical.BasisFeesNone,
	}
)

// taxWrapperFor maps the account's brokerage type to its tax wrapper. A
// type other than the Trump account's falls through to other.
func taxWrapperFor(accountType string) canonical.TaxWrapper {
	if accountType == accountType530A {
		return canonical.TaxWrapper530A
	}
	return canonical.TaxWrapperOther
}

// taxonomyFor derives the 2-D taxonomy pair (exposure, vehicle) — see
// docs/TAXONOMY.md — from Robinhood's instrument type and the name. An
// exchange-traded product is an ETF whose exposure the name tells
// (silver.RefineETFExposure); a stock or an ADR is a listed share. Any
// other type is (other, other).
func taxonomyFor(instrumentType, name string) (canonical.AssetClass, canonical.Vehicle) {
	switch instrumentType {
	case "etp":
		return silver.RefineETFExposure(name), canonical.VehicleETF
	case "stock", "adr":
		return canonical.AssetClassPublicEquity, canonical.VehicleStock
	}
	return canonical.AssetClassOther, canonical.VehicleOther
}
