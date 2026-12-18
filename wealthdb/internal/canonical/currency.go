package canonical

// moneyCurrencies are the ISO 4217 codes the engine reads as a currency
// of money: the US dollar and the currencies the CoinTracking
// collector's rate fetcher converts
// (collectors/cointracking/frankfurter.py). Any other code a source
// books an amount in is a token, a coin or a metal. The Python set is
// not reachable from Go, so the two are kept in step by hand.
var moneyCurrencies = map[string]struct{}{
	"USD": {}, "EUR": {}, "CHF": {}, "GBP": {}, "JPY": {},
	"AUD": {}, "CAD": {}, "NZD": {}, "SGD": {}, "HKD": {},
	"SEK": {}, "NOK": {}, "DKK": {}, "PLN": {}, "CZK": {},
	"HUF": {}, "RUB": {}, "INR": {}, "CNY": {}, "KRW": {},
	"TWD": {}, "THB": {}, "BRL": {}, "MXN": {}, "ZAR": {},
	"TRY": {}, "ILS": {},
}

// IsMoneyCurrency says code names a currency of money
// (moneyCurrencies), in upper case as gold stores a currency: what a
// crypto source books as cash and not as a coin, and what a source of
// exchange rates can convert.
func IsMoneyCurrency(code string) bool {
	_, ok := moneyCurrencies[code]
	return ok
}

// otherCurrencies are the ISO 4217 codes of the currencies in use that
// moneyCurrencies leaves out, less five that a traded token's ticker
// also spells (BOB, GEL, MNT, SOS, TOP).
var otherCurrencies = WordSet(
	"AED", "AFN", "ALL", "AMD", "AOA", "ARS", "AWG", "AZN", "BAM", "BBD", "BDT", "BHD", "BIF", "BMD", "BND",
	"BSD", "BTN", "BWP", "BYN", "BZD", "CDF", "CLP", "COP", "CRC", "CUP", "CVE", "DJF", "DOP", "DZD", "EGP",
	"ERN", "ETB", "FJD", "FKP", "GHS", "GIP", "GMD", "GNF", "GTQ", "GYD", "HNL", "HTG", "IDR", "IQD", "IRR",
	"ISK", "JMD", "JOD", "KES", "KGS", "KHR", "KMF", "KPW", "KWD", "KYD", "KZT", "LAK", "LBP", "LKR", "LRD",
	"LSL", "LYD", "MAD", "MDL", "MGA", "MKD", "MMK", "MOP", "MRU", "MUR", "MVR", "MWK", "MYR", "MZN", "NAD",
	"NGN", "NIO", "NPR", "OMR", "PAB", "PEN", "PGK", "PHP", "PKR", "PYG", "QAR", "RON", "RSD", "RWF", "SAR",
	"SBD", "SCR", "SDG", "SHP", "SLE", "SRD", "SSP", "STN", "SYP", "SZL", "TJS", "TMT", "TND", "TTD", "TZS",
	"UAH", "UGX", "UYU", "UZS", "VES", "VND", "VUV", "WST", "XAF", "XCD", "XOF", "XPF", "YER", "ZMW")

// IsCurrency says code names a currency in use, in upper case:
// IsMoneyCurrency's, or one of otherCurrencies. A notice that amounts
// are missing reads this wider set, so a balance in a currency no
// source of exchange rates covers is named. What books as cash stays
// IsMoneyCurrency's.
func IsCurrency(code string) bool {
	return IsMoneyCurrency(code) || otherCurrencies[code]
}
