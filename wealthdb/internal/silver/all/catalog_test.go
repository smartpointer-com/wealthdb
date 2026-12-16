package all

import (
	"slices"
	"strings"
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// TestCatalog holds every collector the adapters state to a
// registered kind and, where it is a subsource, to one of the kind's
// subsource kinds, and pins the collectors the setup offers.
func TestCatalog(t *testing.T) {
	cat := silver.Catalog()
	var names []string
	seen := map[string]bool{}
	for _, c := range cat {
		names = append(names, c.Name)
		if seen[c.Name] {
			t.Errorf("collector %q is stated twice", c.Name)
		}
		seen[c.Name] = true
		src, err := silver.Get(c.Kind)
		if err != nil {
			t.Errorf("%s: %v", c.Name, err)
			continue
		}
		switch {
		case c.Subsource != "" && !slices.Contains(src.Subsources, c.Subsource):
			t.Errorf("%s: subsource %q is not one of kind %s's %v", c.Name, c.Subsource, c.Kind, src.Subsources)
		case c.Subsource == "" && len(src.Subsources) > 0:
			t.Errorf("%s: kind %s takes subsources, the collector names none", c.Name, c.Kind)
		}
		if c.Display == "" || c.Covers == "" {
			t.Errorf("%s: no display name or no line on what it covers", c.Name)
		}
		if c.PerItem != (len(c.Files) == 0) {
			t.Errorf("%s: a collector names its files, or keeps one per item", c.Name)
		}
		for _, f := range c.Files {
			if strings.Contains(f, "/") {
				t.Errorf("%s: file %q is not a name in the data folder", c.Name, f)
			}
		}
	}
	want := []string{"amex", "angellist", "carta", "chase", "cointracking", "curves", "ecb", "equityzen", "erstebank_at",
		"fidelity-web", "firstcitizens", "fred", "manual", "plaid", "practice", "raiffeisen_at", "refdata",
		"relevate", "schwab-api", "schwab-web", "svb", "swissquote", "trumpaccount", "ubs-psn", "ubs-web", "viac"}
	if got := slices.Sorted(slices.Values(names)); !slices.Equal(got, want) {
		t.Errorf("catalog = %v\nwant       %v", got, want)
	}
	// Grouped: Plaid heads the list, at the top of the collectors that
	// serve any country. The banks by country follow, then the market
	// data, and the practice bank last, in a group of its own.
	if cat[0].Name != "plaid" || cat[0].Group != silver.GroupWorldwide {
		t.Errorf("the catalog starts with %s under %q, not plaid under Worldwide", cat[0].Name, cat[0].Group)
	}
	for i := 1; i < len(cat); i++ {
		if cat[i].Group < cat[i-1].Group {
			t.Errorf("%s is listed after %s, out of its group", cat[i].Name, cat[i-1].Name)
		}
	}
	last := cat[len(cat)-1]
	if last.Name != "practice" || last.Group != silver.GroupTesting || last.Group.String() != "Testing" {
		t.Errorf("the catalog ends with %s under %q, not the practice bank under Testing", last.Name, last.Group)
	}
	for _, c := range cat[:len(cat)-1] {
		if c.Group == silver.GroupTesting {
			t.Errorf("%s is listed under Testing, the practice bank's own group", c.Name)
		}
	}
	if cat[len(cat)-2].Group != silver.GroupMarketData {
		t.Errorf("%s comes before the practice bank, not the market data", cat[len(cat)-2].Name)
	}
}

// The market data that needs no account and no key runs with no one
// there. Every other collector's first run asks for something, in words
// that follow "needs you: " on one line.
func TestWhatAFirstRunAsks(t *testing.T) {
	var public []string
	for _, c := range silver.Catalog() {
		asks := c.FirstAsks()
		if c.Public {
			public = append(public, c.Name)
		}
		if (asks == "") != c.Public {
			t.Errorf("%s: public is %v, and its first run asks %q", c.Name, c.Public, asks)
		}
		if len(asks) > 40 || strings.HasSuffix(asks, ".") || strings.TrimSpace(asks) != asks {
			t.Errorf("%s: %q is not a few words that end a line", c.Name, asks)
		}
		if strings.Contains(c.Covers, "needs a") && c.Asks == "" {
			t.Errorf("%s needs more than a sign-in, but its first run asks only %q", c.Name, asks)
		}
	}
	slices.Sort(public)
	if want := []string{"curves", "ecb", "refdata"}; !slices.Equal(public, want) {
		t.Errorf("public collectors = %v, want %v", public, want)
	}
}

func TestCollectorOf(t *testing.T) {
	for _, tc := range []struct{ kind, sub, path, want string }{
		{"viac", "", "/d/viac/viac.db", "viac"},
		{"viac", "", "/elsewhere/mine.db", "viac"},
		{"ubs", "ubs-web", "/d/ubs-web/ubs-web.db", "ubs-web"},
		{"ubs", "", "/d/ubs-psn/ubs-psn.db", "ubs-psn"},
		{"fidelity", "", "/d/svb/svb-deposit.db", "svb"},
		{"fidelity", "", "/d/fidelity-web/fidelity-web.db", "fidelity-web"},
		{"plaid", "", "/d/plaid/bank/bank.db", "plaid"},
		{"fidelity", "", "/d/other.db", ""},
		{"synthetic", "", "/d/x.db", ""},
	} {
		c, ok := silver.CollectorOf(tc.kind, tc.sub, tc.path)
		if got := c.Name; got != tc.want || ok != (tc.want != "") {
			t.Errorf("CollectorOf(%s, %s, %s) = %q, %v; want %q", tc.kind, tc.sub, tc.path, got, ok, tc.want)
		}
	}
}
