package config

import (
	"os"
	"path/filepath"
	"slices"
	"testing"

	_ "github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/plaid"
	_ "github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/viac"
)

// TestWaiting: what a first run has to collect is one feed for each
// collector, and for each login of a collector with one silver per
// login, that has no file yet, in config order. A collector of several
// files has data once one of them is there, and a file no collector
// writes waits for nothing.
func TestWaiting(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	feed := func(collector, item, file string) Feed {
		return Feed{Path: filepath.Join(dir, file), Collector: collector, Item: item}
	}
	for _, f := range []string{"svb-deposit.db", "first.db"} {
		if err := os.WriteFile(filepath.Join(dir, f), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Mkdir(filepath.Join(dir, "viac.db"), 0o700); err != nil {
		t.Fatal(err)
	}
	sources := [][]Feed{
		{feed("", "", "by-hand.db")},
		{feed("schwab-api", "", "schwab-api.db"), feed("schwab-web", "", "schwab-web.db")},
		{feed("svb", "", "svb.db")},
		{feed("plaid", "first", "first.db")},
		{feed("plaid", "second", "second.db")},
		{feed("svb", "", "svb-deposit.db")},
		{feed("viac", "", "viac.db")}, // a folder of that name is no data
		{feed("schwab-web", "", "schwab-web-2.db")},
	}
	var got []string
	for _, f := range Waiting(sources) {
		got = append(got, f.Collector+"/"+f.Item)
	}
	if want := []string{"schwab-api/", "schwab-web/", "plaid/second", "viac/"}; !slices.Equal(got, want) {
		t.Errorf("waiting = %v, want %v", got, want)
	}
	if got := Waiting(nil); len(got) != 0 {
		t.Errorf("no source, yet %v waits", got)
	}
}

// TestFeedName: a person knows a login by its name, a collector by its
// display name, and a file no collector writes by its path.
func TestFeedName(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		f    Feed
		want string
	}{
		{Feed{Path: "/d/second.db", Collector: "plaid", Item: "second"}, "second"},
		{Feed{Path: "/d/viac.db", Collector: "viac"}, "VIAC"},
		{Feed{Path: "/d/by-hand.db"}, "/d/by-hand.db"},
	} {
		if got := tc.f.Name(); got != tc.want {
			t.Errorf("%+v: %q, want %q", tc.f, got, tc.want)
		}
	}
}
