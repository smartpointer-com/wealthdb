package canonical

import (
	"strings"
	"testing"
)

// A currency of money is one of the listed ISO 4217 codes, in upper
// case; a token's code, a metal's and "no currency" are none.
func TestIsMoneyCurrency(t *testing.T) {
	for code, want := range map[string]bool{
		"USD": true, "CHF": true, "EUR": true, "GBP": true, "JPY": true, "ILS": true,
		"ETK": false, "DTK": false, "XTK": false, "BTC": false, "ETH": false,
		"XAU": false, NoCurrency: false, "usd": false, "": false,
	} {
		if got := IsMoneyCurrency(code); got != want {
			t.Errorf("IsMoneyCurrency(%q) = %v, want %v", code, got, want)
		}
	}
	// Every reporting currency of the engine is one.
	for _, code := range []string{"USD", "CHF", "EUR", "GBP"} {
		if !IsMoneyCurrency(code) {
			t.Errorf("the reporting currency %s is no currency of money", code)
		}
	}
	if n := len(moneyCurrencies); n != 27 {
		t.Errorf("%d currencies, want the 26 of the rate fetcher and USD", n)
	}
}

// A currency in use is one of money or one of the other ISO 4217 codes;
// a token's code is none, nor one a traded token also spells.
func TestIsCurrency(t *testing.T) {
	for code, want := range map[string]bool{
		"USD": true, "TWD": true, "RON": true, "ISK": true, "IDR": true, "MYR": true, "PHP": true, "ARS": true,
		"ETK": false, "BTC": false, "XAU": false, "MNT": false, "GEL": false, NoCurrency: false, "ron": false, "": false,
	} {
		if got := IsCurrency(code); got != want {
			t.Errorf("IsCurrency(%q) = %v, want %v", code, got, want)
		}
	}
	for code := range otherCurrencies {
		if IsMoneyCurrency(code) || len(code) != 3 || strings.ToUpper(code) != code {
			t.Errorf("%q is listed twice, or is no code of three capitals", code)
		}
	}
}
