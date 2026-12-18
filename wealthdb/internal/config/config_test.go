package config

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/returns"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
	_ "github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/all"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/schwab"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/ubs"
)

func writeConfig(t *testing.T, body string) string {
	t.Helper()
	dir := t.TempDir()
	path := filepath.Join(dir, "wealthdb.cfg")
	if err := os.WriteFile(path, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
	return path
}

// loadWith writes a minimal config, one chase source `bank`, with the
// given top-level blocks added, and loads it, returning the config or
// the load error.
func loadWith(t *testing.T, body string) (*Config, error) {
	t.Helper()
	return Load(writeConfig(t, `{"gold_db": "/tmp/g.db", "default_currency": "USD", `+
		`"silver_sources": [{"id": "bank", "kind": "chase", "path": "/tmp/s.db"}], `+body+`}`))
}

func TestLoadValid(t *testing.T) {
	path := writeConfig(t, `{
        "gold_db": "/tmp/wealthdb.db",
        "default_currency": "USD",
        "silver_sources": [
            {"id": "schwab-retail", "kind": "schwab", "path": "/tmp/schwab-api.db"},
            {"id": "ubs-main",      "kind": "ubs",    "path": "/tmp/ubs-psn.db"}
        ]
    }`)

	c, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if c.GoldDB != "/tmp/wealthdb.db" {
		t.Errorf("gold_db = %q", c.GoldDB)
	}
	if c.DefaultCurrency != "USD" {
		t.Errorf("default_currency = %q", c.DefaultCurrency)
	}
	if len(c.SilverSources) != 2 {
		t.Errorf("silver_sources len = %d, want 2", len(c.SilverSources))
	}
	if got, ok := c.Lookup("ubs-main"); !ok || got.Kind != "ubs" {
		t.Errorf("Lookup(ubs-main) = %v, %v", got, ok)
	}
	if _, ok := c.Lookup("nope"); ok {
		t.Error("Lookup(nope) should return false")
	}
}

func TestLoadInceptionOverrides(t *testing.T) {
	path := writeConfig(t, `{
        "gold_db": "/tmp/wealthdb.db",
        "default_currency": "USD",
        "silver_sources": [{"id": "cointracking", "kind": "cointracking", "path": "/tmp/ct.db"}],
        "inception_overrides": {
            "sources":    {"cointracking": "2017-07-01"},
            "portfolios": {"cointracking": {"cu_000001": "2019-09-24"}},
            "accounts":   {"cointracking": {"WALLET1": "2020-01-01"}}
        }
    }`)
	c, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if c.InceptionOverrides == nil {
		t.Fatal("InceptionOverrides nil")
	}
	s, p, a := c.InceptionOverrides.Epochs()
	wantS, _ := parseYYYYMMDD("2017-07-01")
	wantP, _ := parseYYYYMMDD("2019-09-24")
	wantA, _ := parseYYYYMMDD("2020-01-01")
	if s["cointracking"] != wantS {
		t.Errorf("sources epoch = %d, want %d", s["cointracking"], wantS)
	}
	if p["cointracking"]["cu_000001"] != wantP {
		t.Errorf("portfolios epoch = %d, want %d", p["cointracking"]["cu_000001"], wantP)
	}
	if a["cointracking"]["WALLET1"] != wantA {
		t.Errorf("accounts epoch = %d, want %d", a["cointracking"]["WALLET1"], wantA)
	}
}

// TestLoadSupersession pins the block that ends a source's account at a
// date because something else carries it from there. Every load reads it
// through Epochs(), including the loads of the configs that do not have
// it — so the absent block has to answer too, not panic.
func TestLoadSupersession(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"cointracking","kind":"cointracking","path":"/tmp/ct.db"}],`

	c, err := Load(writeConfig(t, base+`"supersession":{"accounts":{"cointracking":{"WALLET1":"2023-03-10"}}}}`))
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	want, _ := parseYYYYMMDD("2023-03-10")
	if got := c.Supersession.Epochs()["cointracking"]["WALLET1"]; got != want {
		t.Errorf("epoch = %d, want %d (UTC midnight of the handover)", got, want)
	}
	// Each call hands out its own maps: a load keeps one per source.
	c.Supersession.Epochs()["cointracking"]["WALLET1"] = 0
	if got := c.Supersession.Epochs()["cointracking"]["WALLET1"]; got != want {
		t.Errorf("epoch = %d after a caller changed its copy, want %d", got, want)
	}

	// No block at all: the shape every deployment without a handover has.
	c, err = Load(writeConfig(t, strings.TrimSuffix(base, ",")+`}`))
	if err != nil {
		t.Fatalf("a config without the block must load: %v", err)
	}
	if c.Supersession != nil {
		t.Errorf("Supersession = %v, want nil when the block is absent", c.Supersession)
	}
	if got := c.Supersession.Epochs(); got != nil {
		t.Errorf("Epochs() = %v, want nil — the nil receiver is the ordinary case", got)
	}

	// An empty block supersedes nothing, which is not the same as an error.
	c, err = Load(writeConfig(t, base+`"supersession":{}}`))
	if err != nil {
		t.Fatalf("an empty block must load: %v", err)
	}
	if got := c.Supersession.Epochs(); got != nil {
		t.Errorf("Epochs() = %v, want nil for an empty block", got)
	}
}

// TestLoadSupersessionRejects: the block names a source and a date, and
// both fail SILENTLY downstream when wrong — a source id that matches
// nothing supersedes nothing, and a date that will not parse is dropped
// by Epochs(). Either way the two sources both keep contributing and
// gold double-counts the account, so the config file is the only place
// left to catch it.
func TestLoadSupersessionRejects(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"cointracking","kind":"cointracking","path":"/tmp/ct.db"}],`
	cases := map[string]string{
		"unknown source":    `"supersession":{"accounts":{"nope":{"WALLET1":"2019-01-01"}}}}`,
		"empty account key": `"supersession":{"accounts":{"cointracking":{"":"2019-01-01"}}}}`,
		"bad date":          `"supersession":{"accounts":{"cointracking":{"WALLET1":"not-a-date"}}}}`,
	}
	for name, block := range cases {
		_, err := Load(writeConfig(t, base+block))
		if err == nil {
			t.Errorf("%s: Load should have failed", name)
			continue
		}
		// The message names the block it came from: this call site is the
		// only one that reaches the "supersession." template.
		if !strings.Contains(err.Error(), "supersession.accounts") {
			t.Errorf("%s: error %q does not name the block", name, err)
		}
	}
}

func TestLoadReturnsExclude(t *testing.T) {
	path := writeConfig(t, `{
        "gold_db": "/tmp/wealthdb.db",
        "default_currency": "USD",
        "silver_sources": [{"id": "cointracking", "kind": "cointracking", "path": "/tmp/ct.db"}],
        "returns_exclude": {
            "portfolios": {"cointracking": ["cu_000001", "cu_000002"]},
            "accounts":   {"cointracking": ["WALLET1"]}
        }
    }`)
	c, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	pf, ac := c.ReturnsExclude.Sets()
	if !pf["cointracking"]["cu_000001"] || !pf["cointracking"]["cu_000002"] {
		t.Errorf("portfolio exclude set missing entries: %v", pf)
	}
	if pf["cointracking"]["cu_999"] {
		t.Error("unexpected portfolio in exclude set")
	}
	if !ac["cointracking"]["WALLET1"] {
		t.Errorf("account exclude set missing entry: %v", ac)
	}

	// rejects: unknown source + empty id
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"cointracking","kind":"cointracking","path":"/tmp/ct.db"}],`
	for name, block := range map[string]string{
		"unknown source": `"returns_exclude":{"portfolios":{"nope":["P"]}}}`,
		"empty id":       `"returns_exclude":{"accounts":{"cointracking":[""]}}}`,
	} {
		if _, err := Load(writeConfig(t, base+block)); err == nil {
			t.Errorf("%s: Load should have failed", name)
		}
	}
}

// TestSpendingRuleScopeCompiles pins the date half of `spending.rules[].scope`,
// which is the part a person can get wrong in a way no later stage would
// notice: the bounds are INCLUSIVE of both named days, so a one-day scope has
// to admit that day whole, and a range that runs backwards admits nothing and
// is therefore a typo rather than a filter. Every value is synthetic.
func TestSpendingRuleScopeCompiles(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"bank","kind":"chase","path":"/tmp/b.db"}],`
	rule := func(scope string) string {
		return base + `"spending":{"rules":[{"match":"example","category":"FOOD_AND_DRINK_COFFEE","scope":` + scope + `}]}}`
	}

	cfg, err := Load(writeConfig(t, rule(`{"source":"bank","from":"2099-03-01","to":"2099-03-01"}`)))
	if err != nil {
		t.Fatalf("a one-day scope must load: %v", err)
	}
	got := cfg.SpendRules()[0].Scope
	if got.Source != "bank" {
		t.Errorf("source = %q, want bank", got.Source)
	}
	// Inclusive of the whole named day: midnight through 23:59:59 UTC.
	if want := time.Date(2099, 3, 1, 0, 0, 0, 0, time.UTC).Unix(); got.From != want {
		t.Errorf("from = %d, want %d (UTC midnight)", got.From, want)
	}
	if got.To-got.From != 86399 {
		t.Errorf("to-from = %d, want 86399 — the named day, whole", got.To-got.From)
	}

	// An unscoped rule compiles to the zero value, which is what lets the
	// rule tier skip the check entirely.
	cfg, err = Load(writeConfig(t, base+`"spending":{"rules":[{"match":"example","category":"FOOD_AND_DRINK_COFFEE"}]}}`))
	if err != nil {
		t.Fatalf("an unscoped rule must load: %v", err)
	}
	if (cfg.SpendRules()[0].Scope != CompiledSpendScope{}) {
		t.Errorf("an absent scope must compile to the zero value, got %+v", cfg.SpendRules()[0].Scope)
	}

	for name, scope := range map[string]string{
		"inverted range": `{"from":"2099-03-10","to":"2099-03-01"}`,
		"from not a day": `{"from":"March 2099"}`,
		"to not a day":   `{"to":"2099-13-40"}`,
	} {
		if _, err := Load(writeConfig(t, rule(scope))); err == nil {
			t.Errorf("%s: Load should have failed", name)
		}
	}
}

// TestValidateSpendingAccountScope pins the two rejections the
// spending account scope needs that the shared id-list check cannot
// make. Both would otherwise surface as a spend_account_scope
// primary-key violation mid-load — after every source has been
// written — with no message naming the offending entry.
//
// The narrowing is deliberate: a repeated id in returns_exclude is
// harmless (those lists fold into sets) and must keep loading.
func TestValidateSpendingAccountScope(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"bank","kind":"chase","path":"/tmp/b.db"}],`
	for name, block := range map[string]string{
		"duplicate in include": `"spending":{"accounts":{"include":{"bank":["ACCT0001","ACCT0001"]}}}}`,
		"duplicate in exclude": `"spending":{"accounts":{"exclude":{"bank":["ACCT0002","ACCT0002"]}}}}`,
		"both sides":           `"spending":{"accounts":{"include":{"bank":["ACCT0003"]},"exclude":{"bank":["ACCT0003"]}}}}`,
	} {
		if _, err := Load(writeConfig(t, base+block)); err == nil {
			t.Errorf("%s: Load should have failed", name)
		}
	}

	// A unique list on both sides loads.
	ok := `"spending":{"accounts":{"include":{"bank":["ACCT0001","ACCT0002"]},"exclude":{"bank":["ACCT0003"]}}}}`
	if _, err := Load(writeConfig(t, base+ok)); err != nil {
		t.Errorf("a unique account scope must load: %v", err)
	}

	// The same repeat in returns_exclude stays legal.
	dup := `"returns_exclude":{"accounts":{"bank":["ACCT0001","ACCT0001"]}}}`
	if _, err := Load(writeConfig(t, base+dup)); err != nil {
		t.Errorf("returns_exclude folds its list into a set; a repeat must still load: %v", err)
	}
}

func TestLoadInceptionOverridesRejects(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"cointracking","kind":"cointracking","path":"/tmp/ct.db"}],`
	cases := map[string]string{
		"bad source date":       `"inception_overrides":{"sources":{"cointracking":"2019-13-99"}}}`,
		"unknown source":        `"inception_overrides":{"sources":{"nope":"2019-01-01"}}}`,
		"unknown nested source": `"inception_overrides":{"portfolios":{"nope":{"P":"2019-01-01"}}}}`,
		"empty inner key":       `"inception_overrides":{"accounts":{"cointracking":{"":"2019-01-01"}}}}`,
		"bad nested date":       `"inception_overrides":{"accounts":{"cointracking":{"A":"not-a-date"}}}}`,
	}
	for name, block := range cases {
		if _, err := Load(writeConfig(t, base+block)); err == nil {
			t.Errorf("%s: Load should have failed", name)
		}
	}
}

func TestLoadExpandsTilde(t *testing.T) {
	home, err := os.UserHomeDir()
	if err != nil {
		t.Skip("no $HOME")
	}
	path := writeConfig(t, `{
        "gold_db": "~/wealthdb.db",
        "default_currency": "USD",
        "silver_sources": []
    }`)

	c, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	want := filepath.Join(home, "wealthdb.db")
	if c.GoldDB != want {
		t.Errorf("gold_db = %q, want %q", c.GoldDB, want)
	}
}

func TestLoadExpandsHomeEnv(t *testing.T) {
	home, err := os.UserHomeDir()
	if err != nil {
		t.Skip("no $HOME")
	}
	path := writeConfig(t, `{
        "gold_db": "$HOME/wealthdb.db",
        "default_currency": "USD",
        "silver_sources": []
    }`)
	c, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if c.GoldDB != filepath.Join(home, "wealthdb.db") {
		t.Errorf("gold_db = %q", c.GoldDB)
	}
}

// TestExpandHome pins the home-prefix forms the config loader and the
// setup wizard share, and that any other path passes through untouched.
func TestExpandHome(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	for in, want := range map[string]string{
		"~":             home,
		"~/a/b.db":      filepath.Join(home, "a", "b.db"),
		"$HOME/a.db":    filepath.Join(home, "a.db"),
		"~other/a.db":   "~other/a.db",
		"$HOMEDIR/a.db": "$HOMEDIR/a.db",
		"/abs/a.db":     "/abs/a.db",
		"relative/a.db": "relative/a.db",
		"":              "",
	} {
		got, err := ExpandHome(in)
		if err != nil {
			t.Fatalf("ExpandHome(%q): %v", in, err)
		}
		if got != want {
			t.Errorf("ExpandHome(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestLoadResolvesRelative(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "wealthdb.cfg")
	if err := os.WriteFile(path, []byte(`{
        "gold_db": "./gold.db",
        "default_currency": "USD",
        "silver_sources": [{"id":"x","kind":"schwab","path":"./silver/x.db"}]
    }`), 0o644); err != nil {
		t.Fatal(err)
	}
	c, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if c.GoldDB != filepath.Join(dir, "gold.db") {
		t.Errorf("gold_db = %q, want under %q", c.GoldDB, dir)
	}
	if c.SilverSources[0].Path != filepath.Join(dir, "silver", "x.db") {
		t.Errorf("silver path = %q", c.SilverSources[0].Path)
	}
}

func TestLoadRejectsUnknownField(t *testing.T) {
	path := writeConfig(t, `{
        "gold_db": "/tmp/x", "default_currency": "USD",
        "silver_sources": [], "wibble": true
    }`)
	if _, err := Load(path); err == nil {
		t.Fatal("expected error on unknown field")
	}
}

func TestValidateRejectsBadID(t *testing.T) {
	c := &Config{
		GoldDB: "/x", DefaultCurrency: "USD",
		SilverSources: []SilverSource{{ID: "bad id", Kind: "schwab", Path: "/x"}},
	}
	err := c.Validate()
	if err == nil || !strings.Contains(err.Error(), "must match") {
		t.Fatalf("err = %v, want pattern complaint", err)
	}
}

func TestValidateRejectsDuplicateID(t *testing.T) {
	c := &Config{
		GoldDB: "/x", DefaultCurrency: "USD",
		SilverSources: []SilverSource{
			{ID: "a", Kind: "schwab", Path: "/x"},
			{ID: "a", Kind: "ubs", Path: "/y"},
		},
	}
	err := c.Validate()
	if err == nil || !strings.Contains(err.Error(), "duplicate") {
		t.Fatalf("err = %v, want duplicate complaint", err)
	}
}

func TestLoadParsesAccountOverrides(t *testing.T) {
	path := writeConfig(t, `{
        "gold_db": "/tmp/x", "default_currency": "USD",
        "silver_sources": [
            {"id": "schwab-main", "kind": "schwab", "path": "/tmp/s.db"},
            {"id": "swissquote",  "kind": "swissquote", "path": "/tmp/q.db"}
        ],
        "account_overrides": {
            "schwab-main": {
                "1A2B3C4D": {"nickname": "Main brokerage", "category": "personal"},
                "5E6F7G8H": {"nickname": "ESA One", "category": "esa"}
            },
            "swissquote": {
                "1234567": {"nickname": "CHF trading"}
            }
        }
    }`)
	c, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	got := c.AccountOverrides["schwab-main"]["1A2B3C4D"]
	if got.Nickname != "Main brokerage" || got.Category != "personal" {
		t.Errorf("schwab-main/1A2B3C4D = %+v", got)
	}
	gotSQ := c.AccountOverrides["swissquote"]["1234567"]
	if gotSQ.Nickname != "CHF trading" || gotSQ.Category != "" {
		t.Errorf("swissquote/1234567 = %+v (Category should be empty)", gotSQ)
	}
}

// TestExcludeIsAnOverrideOnItsOwn: `exclude` alone is a complete
// account_overrides entry — it says the account should not exist, which
// is an instruction and not the absence of one. The empty-entry guard
// has to know that, or the one field that needs no companion is the one
// it rejects.
func TestExcludeIsAnOverrideOnItsOwn(t *testing.T) {
	path := writeConfig(t, `{
        "gold_db": "/tmp/x", "default_currency": "USD",
        "silver_sources": [{"id": "viac-test", "kind": "viac", "path": "/tmp/v.db"}],
        "account_overrides": {
            "viac-test": {"0.000.000.000.X": {"exclude": true}}
        }
    }`)
	c, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if !c.AccountOverrides["viac-test"]["0.000.000.000.X"].Exclude {
		t.Error("exclude did not survive the round trip")
	}
}

// TestExcludeCannotBeCombinedWithAColumnOverride: the row a column
// would be stamped on is the row the exclusion removes, so the two
// instructions contradict each other. Refused rather than silently
// resolved — either half could be the one the author meant.
func TestExcludeCannotBeCombinedWithAColumnOverride(t *testing.T) {
	path := writeConfig(t, `{
        "gold_db": "/tmp/x", "default_currency": "USD",
        "silver_sources": [{"id": "viac-test", "kind": "viac", "path": "/tmp/v.db"}],
        "account_overrides": {
            "viac-test": {"0.000.000.000.X": {"exclude": true, "nickname": "Example name"}}
        }
    }`)
	_, err := Load(path)
	if err == nil {
		t.Fatal("exclude + nickname accepted, want a refusal")
	}
	if !strings.Contains(err.Error(), "exclude cannot be combined") {
		t.Errorf("error = %v, want it to name the contradiction", err)
	}
}

// TestValidateNamesTheFirstBadEntryInKeyOrder pins that a config with
// two bad override entries reports the same one on every run, the
// first in key order, so a re-run after a fix names the next one
// rather than whichever a map iteration happened to reach.
func TestValidateNamesTheFirstBadEntryInKeyOrder(t *testing.T) {
	c := &Config{
		GoldDB: "/x", DefaultCurrency: "USD",
		SilverSources: []SilverSource{{ID: "a", Kind: "schwab", Path: "/x"}},
		AccountOverrides: map[string]map[string]AccountOverride{
			"a": {
				"ACC-C": {TaxWrapper: "not-a-wrapper"},
				"ACC-A": {TaxWrapper: "not-a-wrapper"},
				"ACC-B": {TaxWrapper: "not-a-wrapper"},
			},
		},
	}
	for range 20 {
		err := c.Validate()
		if err == nil || !strings.Contains(err.Error(), `"ACC-A"`) {
			t.Fatalf("Validate = %v, want the error to name ACC-A", err)
		}
	}
}

// TestValidateRefusesAMalformedPSNStartOverride pins that a
// relationship's psn_start_override is checked at Load, as every other
// date in the config is, rather than first at load or status time.
func TestValidateRefusesAMalformedPSNStartOverride(t *testing.T) {
	c := &Config{
		GoldDB: "/x", DefaultCurrency: "USD",
		SilverSources: []SilverSource{{ID: "u", Kind: "ubs", Subsources: []SilverSubsource{{Kind: "ubs-psn", Path: "/p"}},
			Relationships: json.RawMessage(`[{"label": "main", "psn_id": "SYNTH01", "psn_start_override": "2024-13-01"}]`)}},
	}
	err := c.Validate()
	if err == nil || !strings.Contains(err.Error(), "relationships[0].psn_start_override") {
		t.Fatalf("Validate = %v, want a psn_start_override refusal", err)
	}
	c.SilverSources[0].Relationships = json.RawMessage(`[{"label": "main", "psn_id": "SYNTH01", "psn_start_override": "2024-01-31"}]`)
	if err := c.Validate(); err != nil {
		t.Fatalf("Validate with a valid psn_start_override: %v", err)
	}
}

// The relationships parser refuses an entry without a label, one without
// an id, and a field it does not know. A source of another kind may carry
// a valid array: it validates, and the source opens with no settings.
func TestValidateRefusesAMalformedRelationship(t *testing.T) {
	source := func(kind, rels string) *Config {
		s := SilverSource{ID: "u", Kind: kind, Relationships: json.RawMessage(rels)}
		if kind == "ubs" {
			s.Subsources = []SilverSubsource{{Kind: "ubs-psn", Path: "/p"}}
		} else {
			s.Path = "/p"
		}
		return &Config{GoldDB: "/x", DefaultCurrency: "USD", SilverSources: []SilverSource{s}}
	}
	for rels, want := range map[string]string{
		`[{"psn_id": "SYNTH01"}]`:                     "relationships[0].label is required",
		`[{"label": "main"}]`:                         "relationships[0]: at least one of web_id or psn_id must be set",
		`[{"label": "main", "psn_ident": "SYNTH01"}]`: "unknown field",
	} {
		if err := source("ubs", rels).Validate(); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: Validate = %v, want %q", rels, err, want)
		}
	}
	c := source("chase", `[{"label": "main", "psn_id": "SYNTH01"}]`)
	if err := c.Validate(); err != nil {
		t.Fatalf("a valid array on a chase source: %v", err)
	}
	if got := c.SilverSources[0].ToSilverOpenSpec().Settings; got != nil {
		t.Errorf("chase settings = %+v, want none", got)
	}
}

// A schwab source's `schwab` object sets the mark guard it opens with,
// the defaults filling what it leaves out. Validation refuses the object
// on another kind, a percentage of 0 or less, and a confirmation band
// not below the hold threshold, the defaults counted.
func TestSchwabMarkGuard(t *testing.T) {
	load := func(source string) (*Config, error) {
		return Load(writeConfig(t, `{"gold_db": "/tmp/g.db", "default_currency": "USD", "silver_sources": [`+
			source+`]}`))
	}
	for source, want := range map[string]schwab.MarkGuard{
		`{"id": "s", "kind": "schwab", "path": "/tmp/s.db"}`:                                                          {SpikePct: 10, RevertPct: 2},
		`{"id": "s", "kind": "schwab", "path": "/tmp/s.db", "schwab": {}}`:                                            {SpikePct: 10, RevertPct: 2},
		`{"id": "s", "kind": "schwab", "path": "/tmp/s.db", "schwab": {"mark_spike_pct": 15}}`:                        {SpikePct: 15, RevertPct: 2},
		`{"id": "s", "kind": "schwab", "path": "/tmp/s.db", "schwab": {"mark_revert_pct": 1.5}}`:                      {SpikePct: 10, RevertPct: 1.5},
		`{"id": "s", "kind": "schwab", "path": "/tmp/s.db", "schwab": {"mark_spike_pct": 25, "mark_revert_pct": 12}}`: {SpikePct: 25, RevertPct: 12},
	} {
		c, err := load(source)
		if err != nil {
			t.Errorf("%s: %v", source, err)
			continue
		}
		g, _ := c.SilverSources[0].ToSilverOpenSpec().Settings.(schwab.MarkGuard)
		if got := g.WithDefaults(); got != want {
			t.Errorf("%s: guard %+v, want %+v", source, got, want)
		}
	}
	for source, want := range map[string]string{
		`{"id": "c", "kind": "chase", "path": "/tmp/c.db", "schwab": {}}`:                          "schwab: applies to a source of kind schwab only",
		`{"id": "s", "kind": "schwab", "path": "/tmp/s.db", "schwab": {"mark_spike_pct": 0}}`:      "mark_spike_pct 0 must be above 0",
		`{"id": "s", "kind": "schwab", "path": "/tmp/s.db", "schwab": {"mark_revert_pct": -1}}`:    "mark_revert_pct -1 must be above 0",
		`{"id": "s", "kind": "schwab", "path": "/tmp/s.db", "schwab": {"mark_revert_pct": 10}}`:    "mark_revert_pct 10 must be below mark_spike_pct 10",
		`{"id": "s", "kind": "schwab", "path": "/tmp/s.db", "schwab": {"mark_spike_pct": 1.5}}`:    "mark_revert_pct 2 must be below mark_spike_pct 1.5",
		`{"id": "s", "kind": "schwab", "path": "/tmp/s.db", "schwab": {"mark_spike_percent": 10}}`: "unknown field",
	} {
		if _, err := load(source); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: %v, want %q", source, err, want)
		}
	}
}

// The open spec carries the source's id, its subsources and its
// relationships, each override as the epoch of the day Validate
// compiled.
func TestToSilverOpenSpecCarriesTheSource(t *testing.T) {
	c := &Config{GoldDB: "/x", DefaultCurrency: "USD", SilverSources: []SilverSource{{ID: "u", Kind: "ubs",
		Subsources:    []SilverSubsource{{Kind: "ubs-psn", Path: "/p"}},
		Relationships: json.RawMessage(`[{"label": "main", "web_id": "W1", "psn_id": "SYNTH01", "psn_start_override": "2024-01-31"}]`)}}}
	if err := c.Validate(); err != nil {
		t.Fatal(err)
	}
	spec := c.SilverSources[0].ToSilverOpenSpec()
	want := silver.OpenSpec{ID: "u", Subsources: []silver.Subsource{{Kind: "ubs-psn", Path: "/p"}},
		Settings: []ubs.RelationshipPair{{Label: "main", WebID: "W1", PSNID: "SYNTH01",
			PSNStartOverride: time.Date(2024, 1, 31, 0, 0, 0, 0, time.UTC).Unix()}}}
	if !reflect.DeepEqual(spec, want) {
		t.Errorf("ToSilverOpenSpec = %+v, want %+v", spec, want)
	}
}

func TestValidateRejectsOrphanOverride(t *testing.T) {
	c := &Config{
		GoldDB: "/x", DefaultCurrency: "USD",
		SilverSources: []SilverSource{{ID: "a", Kind: "schwab", Path: "/x"}},
		AccountOverrides: map[string]map[string]AccountOverride{
			"unknown-source": {"ACC": {Nickname: "x"}},
		},
	}
	err := c.Validate()
	if err == nil || !strings.Contains(err.Error(), "unknown-source") {
		t.Fatalf("err = %v, want orphan-source complaint", err)
	}
}

func TestValidateRejectsEmptyOverride(t *testing.T) {
	c := &Config{
		GoldDB: "/x", DefaultCurrency: "USD",
		SilverSources: []SilverSource{{ID: "a", Kind: "schwab", Path: "/x"}},
		AccountOverrides: map[string]map[string]AccountOverride{
			"a": {"ACC": {}}, // both fields empty
		},
	}
	err := c.Validate()
	if err == nil || !strings.Contains(err.Error(), "at least one") {
		t.Fatalf("err = %v, want both-empty complaint", err)
	}
}

func TestInstrumentOverrides(t *testing.T) {
	base := func() *Config {
		return &Config{
			GoldDB: "/x", DefaultCurrency: "USD",
			SilverSources: []SilverSource{{ID: "a", Kind: "schwab", Path: "/x"}},
		}
	}
	t.Run("accepts valid pair", func(t *testing.T) {
		c := base()
		c.InstrumentOverrides = map[string]map[string]InstrumentOverride{
			"a": {"GLD": {AssetClass: "metal", Vehicle: "etf"}},
		}
		if err := c.Validate(); err != nil {
			t.Fatalf("Validate: %v", err)
		}
	})
	t.Run("rejects orphan source", func(t *testing.T) {
		c := base()
		c.InstrumentOverrides = map[string]map[string]InstrumentOverride{
			"unknown-source": {"GLD": {AssetClass: "metal", Vehicle: "etf"}},
		}
		if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "unknown-source") {
			t.Fatalf("err = %v, want orphan-source complaint", err)
		}
	})
	t.Run("rejects missing vehicle", func(t *testing.T) {
		c := base()
		c.InstrumentOverrides = map[string]map[string]InstrumentOverride{
			"a": {"GLD": {AssetClass: "metal"}},
		}
		if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "must both be set") {
			t.Fatalf("err = %v, want both-set complaint", err)
		}
	})
	t.Run("rejects legacy value in asset_class", func(t *testing.T) {
		c := base()
		c.InstrumentOverrides = map[string]map[string]InstrumentOverride{
			"a": {"GLD": {AssetClass: "etf", Vehicle: "etf"}},
		}
		if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "invalid asset_class") {
			t.Fatalf("err = %v, want invalid-asset_class complaint", err)
		}
	})
	t.Run("rejects invalid vehicle", func(t *testing.T) {
		c := base()
		c.InstrumentOverrides = map[string]map[string]InstrumentOverride{
			"a": {"GLD": {AssetClass: "metal", Vehicle: "spaceship"}},
		}
		if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "invalid vehicle") {
			t.Fatalf("err = %v, want invalid-vehicle complaint", err)
		}
	})
	t.Run("rejects nonsensical pair", func(t *testing.T) {
		c := base()
		c.InstrumentOverrides = map[string]map[string]InstrumentOverride{
			"a": {"GLD": {AssetClass: "crypto", Vehicle: "mortgage"}},
		}
		if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "not an admitted taxonomy pair") {
			t.Fatalf("err = %v, want admitted-pair complaint", err)
		}
	})
	t.Run("rejects empty instrument key", func(t *testing.T) {
		c := base()
		c.InstrumentOverrides = map[string]map[string]InstrumentOverride{
			"a": {"": {AssetClass: "metal", Vehicle: "etf"}},
		}
		if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "empty instrument_external_id") {
			t.Fatalf("err = %v, want empty-key complaint", err)
		}
	})
}

// TestTickerShape pins the ticker shape both the symbol overrides and
// resolve-symbols' model answers are held to.
func TestTickerShape(t *testing.T) {
	t.Parallel()
	goodTickers := []string{"AAPL", "BRK.B", "XDEW", "IVV", "005930", "7203", "BRK-B", "DBK.DE"}
	for _, s := range goodTickers {
		if !TickerShape.MatchString(s) {
			t.Errorf("%q should be ticker-shaped", s)
		}
	}
	badTickers := []string{
		"",                   // empty
		"aapl",               // lowercase
		"BANK INT 07/30",     // spaces + slash
		"VERY-LONG-TICKER-X", // too long
		"$$$",                // junk
	}
	for _, s := range badTickers {
		if TickerShape.MatchString(s) {
			t.Errorf("%q should NOT be ticker-shaped", s)
		}
	}
}

func TestValidateSymbolOverrides(t *testing.T) {
	base := func() *Config {
		return &Config{
			GoldDB: "/x", DefaultCurrency: "USD",
			SilverSources: []SilverSource{{ID: "ubs", Kind: "ubs", Path: "/y"}},
		}
	}
	t.Run("accepts upsert", func(t *testing.T) {
		c := base()
		c.SymbolResolution = &SymbolResolutionConfig{Overrides: []SymbolOverride{
			{SilverSourceID: "ubs", LookupKind: "instrument_external_id", LookupValue: "CH0000000020", Symbol: "ROG"},
		}}
		if err := c.Validate(); err != nil {
			t.Fatal(err)
		}
	})
	t.Run("accepts delete", func(t *testing.T) {
		c := base()
		c.SymbolResolution = &SymbolResolutionConfig{Overrides: []SymbolOverride{
			{SilverSourceID: "ubs", LookupKind: "instrument_external_id", LookupValue: "XD0000000001", Delete: true},
		}}
		if err := c.Validate(); err != nil {
			t.Fatal(err)
		}
	})
	t.Run("rejects unknown source", func(t *testing.T) {
		c := base()
		c.SymbolResolution = &SymbolResolutionConfig{Overrides: []SymbolOverride{
			{SilverSourceID: "binance", LookupKind: "name", LookupValue: "BTC", Symbol: "BTC"},
		}}
		if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "binance") {
			t.Fatalf("err = %v, want source-not-found complaint", err)
		}
	})
	t.Run("rejects unknown lookup_kind", func(t *testing.T) {
		c := base()
		c.SymbolResolution = &SymbolResolutionConfig{Overrides: []SymbolOverride{
			{SilverSourceID: "ubs", LookupKind: "isin", LookupValue: "CH0000000020", Symbol: "ROG"},
		}}
		if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "lookup_kind") {
			t.Fatalf("err = %v, want lookup_kind complaint", err)
		}
	})
	t.Run("rejects bad symbol shape", func(t *testing.T) {
		c := base()
		c.SymbolResolution = &SymbolResolutionConfig{Overrides: []SymbolOverride{
			{SilverSourceID: "ubs", LookupKind: "instrument_external_id", LookupValue: "CH0000000020", Symbol: "not a ticker"},
		}}
		if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "symbol") {
			t.Fatalf("err = %v, want symbol-shape complaint", err)
		}
	})
	t.Run("rejects delete + symbol mutually exclusive", func(t *testing.T) {
		c := base()
		c.SymbolResolution = &SymbolResolutionConfig{Overrides: []SymbolOverride{
			{SilverSourceID: "ubs", LookupKind: "name", LookupValue: "X", Symbol: "X", Delete: true},
		}}
		if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "mutually exclusive") {
			t.Fatalf("err = %v, want delete-symbol-conflict complaint", err)
		}
	})
	t.Run("rejects duplicate tuple", func(t *testing.T) {
		c := base()
		c.SymbolResolution = &SymbolResolutionConfig{Overrides: []SymbolOverride{
			{SilverSourceID: "ubs", LookupKind: "name", LookupValue: "FOO", Symbol: "F"},
			{SilverSourceID: "ubs", LookupKind: "name", LookupValue: "FOO", Symbol: "G"},
		}}
		if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "duplicate") {
			t.Fatalf("err = %v, want duplicate complaint", err)
		}
	})
}

func TestValidateRejectsBadCurrency(t *testing.T) {
	cases := []string{"", "usd", "DOLLAR", "US", "USDX"}
	for _, ccy := range cases {
		c := &Config{GoldDB: "/x", DefaultCurrency: ccy}
		if err := c.Validate(); err == nil {
			t.Errorf("currency %q should fail validation", ccy)
		}
	}
}

func TestLoadParsesWebBlock(t *testing.T) {
	path := writeConfig(t, `{
        "gold_db": "/tmp/x", "default_currency": "USD",
        "silver_sources": [],
        "web": {"enabled": true, "port": 4444}
    }`)
	c, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if c.Web == nil || !c.Web.Enabled || c.Web.Port != 4444 {
		t.Errorf("web = %+v, want {enabled:true port:4444}", c.Web)
	}
}

func TestLoadWebOmittedIsNil(t *testing.T) {
	path := writeConfig(t, `{
        "gold_db": "/tmp/x", "default_currency": "USD",
        "silver_sources": []
    }`)
	c, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if c.Web != nil {
		t.Errorf("web = %+v, want nil when omitted", c.Web)
	}
}

func TestValidateRejectsBadWebPort(t *testing.T) {
	c := &Config{
		GoldDB: "/x", DefaultCurrency: "USD",
		Web: &WebConfig{Enabled: true, Port: 70000},
	}
	if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "web.port") {
		t.Fatalf("err = %v, want web.port range complaint", err)
	}
}

func TestLoadReturnsPolicyOverrides(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"carta","kind":"carta","path":"/tmp/c.db"},{"id":"ct","kind":"cointracking","path":"/tmp/ct.db"},{"id":"mx","kind":"manual","path":"/tmp/m.db"}],`
	c, err := Load(writeConfig(t, base+`"returns_policy_overrides":{"carta":{"flow_regime":"nav_only"},"ct":{"accounts_grain":"normal"},"mx":{}}}`))
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if r, ok := c.ReturnsPolicyOverrides["carta"].Regime(); !ok || r != returns.RegimeNavOnly {
		t.Errorf("carta Regime() = %v, %v; want nav_only, true", r, ok)
	}
	ct := c.ReturnsPolicyOverrides["ct"]
	if _, ok := ct.Regime(); ok {
		t.Error("ct sets no flow_regime; Regime() must report unset")
	}
	if m, ok := ct.AccountsGrainMode(); !ok || m != returns.AccountsGrainNormal {
		t.Errorf("ct AccountsGrainMode() = %v, %v; want normal, true", m, ok)
	}
	// An empty override object is accepted as a no-op.
	if mx, ok := c.ReturnsPolicyOverrides["mx"]; !ok || mx == nil {
		t.Errorf("mx empty override must parse as a present no-op, got %v, %v", mx, ok)
	}
	// The nil receiver reports unset.
	if _, ok := c.ReturnsPolicyOverrides["absent"].Regime(); ok {
		t.Error("nil override must report no regime")
	}
}

func TestLoadReturnsPolicyOverridesRejects(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"carta","kind":"carta","path":"/tmp/c.db"}],`
	cases := map[string]string{
		"unknown source": `"returns_policy_overrides":{"nope":{"flow_regime":"nav_only"}}}`,
		"bad regime":     `"returns_policy_overrides":{"carta":{"flow_regime":"freeform"}}}`,
		"bad grain mode": `"returns_policy_overrides":{"carta":{"accounts_grain":"invisible"}}}`,
	}
	for name, block := range cases {
		if _, err := Load(writeConfig(t, base+block)); err == nil {
			t.Errorf("%s: Load should have failed", name)
		}
	}
}

func TestLoadReturnsHide(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"sq","kind":"swissquote","path":"/tmp/sq.db"}],`
	c, err := Load(writeConfig(t, base+`"returns_hide":{"accounts":{"sq":["A1","A2"]},"portfolios":{"sq":["P1"]}}}`))
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	pf, ac := c.ReturnsHide.Sets()
	if !ac["sq"]["A1"] || !ac["sq"]["A2"] || !pf["sq"]["P1"] {
		t.Errorf("Sets() = %v, %v; want the listed ids", pf, ac)
	}
	// The nil receiver returns nil sets.
	var nilHide *ReturnsHide
	if p2, a2 := nilHide.Sets(); p2 != nil || a2 != nil {
		t.Error("nil ReturnsHide must yield nil sets")
	}

	cases := map[string]string{
		"unknown source": `"returns_hide":{"accounts":{"nope":["A"]}}}`,
		"empty inner id": `"returns_hide":{"accounts":{"sq":[""]}}}`,
	}
	for name, block := range cases {
		if _, err := Load(writeConfig(t, base+block)); err == nil {
			t.Errorf("%s: Load should have failed", name)
		}
	}
}

func TestLoadReturnsTransferMatching(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"sq","kind":"swissquote","path":"/tmp/sq.db"}],`

	c, err := Load(writeConfig(t, base+`"returns_transfer_matching":{"enabled":true}}`))
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if m := c.ReturnsTransferMatching; m == nil || !m.Enabled {
		t.Errorf("enabled block: got %+v", m)
	}
	if n := c.Notices(); n != nil {
		t.Errorf("enabled block: notices %q, want none", n)
	}

	// The two knobs are accepted and ignored, and a set one is a notice.
	for _, block := range []string{
		`"returns_transfer_matching":{"enabled":true,"window_days":3,"tolerance_pct":1.5}}`,
		`"returns_transfer_matching":{"enabled":false,"window_days":99,"tolerance_pct":-1}}`,
		`"returns_transfer_matching":{"enabled":true,"tolerance_pct":1.5}}`,
	} {
		c, err := Load(writeConfig(t, base+block))
		if err != nil {
			t.Errorf("%s: %v", block, err)
			continue
		}
		if n := c.Notices(); len(n) != 1 || n[0] != ignoredKnobsNotice {
			t.Errorf("%s: notices %q, want the ignored-knobs notice", block, n)
		}
	}

	// Absent block: nil (feature off).
	c3, err := Load(writeConfig(t, base[:len(base)-1]+`}`))
	if err != nil {
		t.Fatalf("Load absent: %v", err)
	}
	if c3.ReturnsTransferMatching != nil {
		t.Error("absent block must stay nil")
	}
	if n := c3.Notices(); n != nil {
		t.Errorf("absent block: notices %q, want none", n)
	}
}

func TestLoadSpending(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"sq","kind":"swissquote","path":"/tmp/sq.db"}],`

	c, err := Load(writeConfig(t, base+`"spending":{
        "accounts":{"include":{"sq":["W-1"]},"exclude":{"sq":["C-9"]}},
        "internal_transfer_matching":{"window_days":3,"tolerance_pct":1.5}}}`))
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	include, exclude := c.SpendAccountScope()
	if len(include["sq"]) != 1 || include["sq"][0] != "W-1" {
		t.Errorf("include = %v", include)
	}
	if len(exclude["sq"]) != 1 || exclude["sq"][0] != "C-9" {
		t.Errorf("exclude = %v", exclude)
	}
	if m := c.SpendMatching(); m.Window() != 3 || m.Tolerance() != 1.5 {
		t.Errorf("knobs = (window %d, tol %g)", m.Window(), m.Tolerance())
	}

	// Omitted knobs take the defaults.
	c2, err := Load(writeConfig(t, base+`"spending":{}}`))
	if err != nil {
		t.Fatalf("Load empty block: %v", err)
	}
	if m := c2.SpendMatching(); m.Window() != DefaultSpendMatchWindowDays ||
		m.Tolerance() != DefaultSpendMatchTolerancePct {
		t.Errorf("defaults = (window %d, tol %g)", m.Window(), m.Tolerance())
	}

	// An absent block is safe on every accessor.
	c3, err := Load(writeConfig(t, base[:len(base)-1]+`}`))
	if err != nil {
		t.Fatalf("Load absent: %v", err)
	}
	if c3.Spending != nil {
		t.Error("absent block must stay nil")
	}
	if include, exclude := c3.SpendAccountScope(); include != nil || exclude != nil {
		t.Error("absent block must scope nothing")
	}
	if m := c3.SpendMatching(); m.Window() != DefaultSpendMatchWindowDays {
		t.Errorf("absent block window = %d", m.Window())
	}

	cases := map[string]string{
		"unknown source":     `"spending":{"accounts":{"include":{"nope":["A"]}}}}`,
		"empty account id":   `"spending":{"accounts":{"exclude":{"sq":[""]}}}}`,
		"both sides at once": `"spending":{"accounts":{"include":{"sq":["A"]},"exclude":{"sq":["A"]}}}}`,
		"window too wide":    `"spending":{"internal_transfer_matching":{"window_days":31}}}`,
		"window negative":    `"spending":{"internal_transfer_matching":{"window_days":-1}}}`,
		"tolerance too big":  `"spending":{"internal_transfer_matching":{"tolerance_pct":6}}}`,
		"tolerance negative": `"spending":{"internal_transfer_matching":{"tolerance_pct":-0.1}}}`,
	}
	for name, block := range cases {
		if _, err := Load(writeConfig(t, base+block)); err == nil {
			t.Errorf("%s: Load should have failed", name)
		}
	}
}

func TestLoadSpendingCategorization(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"sq","kind":"swissquote","path":"/tmp/sq.db"}],`

	c, err := Load(writeConfig(t, base+`"spending":{"categorization":{
        "model":{"baseUrl":"http://127.0.0.1:1234/v1","api":"openai-completions","name":"a-model"},
        "context":"descriptor",
        "descriptor_samples":5}}}`))
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	cz := c.SpendCategorization()
	if cz == nil {
		t.Fatal("categorization block must parse")
	}
	if m := cz.CategorizationModel(); m == nil || m.Name != "a-model" {
		t.Errorf("model = %+v", m)
	}
	if cz.ContextLevel() != SpendContextDescriptor {
		t.Errorf("context = %q", cz.ContextLevel())
	}
	if cz.Samples() != 5 {
		t.Errorf("descriptor_samples = %d", cz.Samples())
	}

	// The default is the most private level, and an empty block must
	// resolve to it rather than to anything wider.
	c2, err := Load(writeConfig(t, base+`"spending":{"categorization":{}}}`))
	if err != nil {
		t.Fatalf("Load empty categorization: %v", err)
	}
	cz2 := c2.SpendCategorization()
	if cz2.ContextLevel() != SpendContextMerchant {
		t.Errorf("empty block context = %q, want %q", cz2.ContextLevel(), SpendContextMerchant)
	}
	if cz2.Samples() != DefaultSpendDescriptorSamples {
		t.Errorf("empty block samples = %d", cz2.Samples())
	}
	if cz2.CategorizationModel() != nil {
		t.Error("empty block must carry no model")
	}

	// Every accessor is nil-safe, and a config with no spending block
	// at all must still report the private default.
	c3, err := Load(writeConfig(t, base[:len(base)-1]+`}`))
	if err != nil {
		t.Fatalf("Load absent: %v", err)
	}
	if c3.SpendCategorization() != nil {
		t.Error("absent block must stay nil")
	}
	if c3.SpendCategorization().ContextLevel() != SpendContextMerchant {
		t.Error("nil receiver must report the default context")
	}
	if c3.SpendCategorization().CategorizationModel() != nil {
		t.Error("nil receiver must report no model")
	}

	cases := map[string]string{
		"unknown context":      `"spending":{"categorization":{"context":"everything"}}}`,
		"near-miss context":    `"spending":{"categorization":{"context":"descriptors"}}}`,
		"samples negative":     `"spending":{"categorization":{"descriptor_samples":-1}}}`,
		"samples out of range": `"spending":{"categorization":{"descriptor_samples":21}}}`,
	}
	for name, block := range cases {
		if _, err := Load(writeConfig(t, base+block)); err == nil {
			t.Errorf("%s: Load should have failed", name)
		}
	}

	// The sample cap is range-checked at the default context too, where
	// nothing reads it — a bad value must not lie in wait for the day
	// the context is widened.
	if _, err := Load(writeConfig(t, base+`"spending":{"categorization":{
        "context":"merchant","descriptor_samples":99}}}`)); err == nil {
		t.Error("out-of-range samples must fail even at the merchant context")
	}
}

// TestLoadSpendingRules pins the one deployment-specific input to the
// rule tier: rules compile case-insensitively at load, an empty list is
// the default and marks nothing, and a bad rule fails the load with a
// message that names it by index and text. The category may be any
// value the taxonomy knows — a delta or a vendored consumption
// category, since a rule is the local route for the wires the fence
// keeps from the model — but an unknown string, a known value in the
// wrong case included, is refused. Every pattern here is invented.
func TestLoadSpendingRules(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"sq","kind":"swissquote","path":"/tmp/sq.db"}],`

	c, err := Load(writeConfig(t, base+`"spending":{"rules":[
		{"match":"SAMPLE HOLDER","category":"internal_transfer"},
		{"match":"EXAMPLE VENTURES FUND","category":"investment"},
		{"match":"CASH DESK","category":"cash_withdrawal"},
		{"match":"EXAMPLE LAW OFFICE","category":"GENERAL_SERVICES_CONSULTING_AND_LEGAL"}]}}`))
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	rules := c.SpendRules()
	if len(rules) != 4 {
		t.Fatalf("compiled %d rules, want 4", len(rules))
	}
	if !rules[0].Match.MatchString("wire to sample holder") || rules[0].Category != "internal_transfer" {
		t.Errorf("rule 0 = %+v, want a case-insensitive internal_transfer rule", rules[0])
	}
	if !rules[1].Match.MatchString("Subscription Example Ventures Fund II") || rules[1].Category != "investment" {
		t.Errorf("rule 1 = %+v, want a case-insensitive investment rule", rules[1])
	}
	// A vendored consumption category is accepted: a wire to a lawyer
	// is fenced from the model, and a rule is its local route.
	if !rules[3].Match.MatchString("SEPA transfer Example Law Office") || rules[3].Category != "GENERAL_SERVICES_CONSULTING_AND_LEGAL" {
		t.Errorf("rule 3 = %+v, want a case-insensitive consumption-category rule", rules[3])
	}
	if rules[0].Match.MatchString("Corner Market") {
		t.Error("a rule must not fire on an unrelated narrative")
	}

	// An empty list, and an absent block, compile to nothing.
	c2, err := Load(writeConfig(t, base+`"spending":{"rules":[]}}`))
	if err != nil {
		t.Fatalf("Load empty list: %v", err)
	}
	if c2.SpendRules() != nil {
		t.Error("an empty list must compile to nil")
	}
	c3, err := Load(writeConfig(t, base[:len(base)-1]+`}`))
	if err != nil {
		t.Fatalf("Load absent: %v", err)
	}
	if c3.SpendRules() != nil {
		t.Error("an absent block must yield nil rules")
	}

	// A bad rule fails the load and the error names it, by index and
	// text, so the user can find it in a list of several.
	cases := map[string]struct{ block, want string }{
		"unbalanced paren":  {`"spending":{"rules":[{"match":"SAMPLE (HOLDER","category":"internal_transfer"}]}}`, `rules[0].match "SAMPLE (HOLDER"`},
		"second is bad":     {`"spending":{"rules":[{"match":"SAMPLE HOLDER","category":"internal_transfer"},{"match":"[","category":"investment"}]}}`, `rules[1].match "["`},
		"empty pattern":     {`"spending":{"rules":[{"match":"","category":"internal_transfer"}]}}`, `matches the empty string`},
		"match-all pattern": {`"spending":{"rules":[{"match":".*","category":"internal_transfer"}]}}`, `rules[0].match ".*" matches the empty string`},
		"missing category":  {`"spending":{"rules":[{"match":"SAMPLE HOLDER"}]}}`, `rules[0].category ""`},
		"unknown category":  {`"spending":{"rules":[{"match":"CORNER MARKET","category":"NOT_A_CATEGORY"}]}}`, `rules[0].category "NOT_A_CATEGORY" is not a spend_detailed value`},
		"wrong case":        {`"spending":{"rules":[{"match":"SAMPLE HOLDER","category":"INVESTMENT"}]}}`, `rules[0].category "INVESTMENT" is not a spend_detailed value: case-sensitive`},
	}
	for name, tc := range cases {
		_, err := Load(writeConfig(t, base+tc.block))
		if err == nil {
			t.Errorf("%s: Load should have failed", name)
			continue
		}
		if !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%s: error %q does not name the rule (want substring %q)", name, err, tc.want)
		}
	}
}

// TestLoadExpandsEveryPathField loads every path-valued key, once
// relative and once under `~/`, and reads each back absolute: relative
// to the config's directory, or under $HOME.
//
// The failure it guards is silent in the worst way. An unexpanded
// `~/…` reaches os.Open verbatim, the open fails with not-exist, and a
// missing ledger is a NO-OP by design, so a whole ledger of
// per-transaction pins would simply never apply, with nothing said on
// any run. A path field added to pathFields fails as unnamed until it
// is added here.
func TestLoadExpandsEveryPathField(t *testing.T) {
	names := map[string]string{
		"gold_db":                              "gold.db",
		"equity_transfers":                     "equity.csv",
		"exposure.declarations":                "declarations.ndjson",
		"spending.pins":                        "spend-pins.csv",
		"spending.transfer_overrides":          "transfer-overrides.csv",
		"income.pins":                          "income-pins.csv",
		"silver_sources[0].path":               "a.db",
		"silver_sources[1].subsources[0].path": "b-web.db",
	}
	body := func(prefix string) string {
		q := func(key string) string { return `"` + prefix + names[key] + `"` }
		return `{"gold_db": ` + q("gold_db") + `, "default_currency": "USD",
            "equity_transfers": ` + q("equity_transfers") + `,
            "exposure": {"declarations": ` + q("exposure.declarations") + `},
            "spending": {"pins": ` + q("spending.pins") + `, "transfer_overrides": ` + q("spending.transfer_overrides") + `},
            "income": {"pins": ` + q("income.pins") + `},
            "silver_sources": [{"id": "a", "kind": "chase", "path": ` + q("silver_sources[0].path") + `},
                {"id": "b", "kind": "ubs", "subsources": [{"kind": "web", "path": ` + q("silver_sources[1].subsources[0].path") + `}]}]}`
	}
	home := t.TempDir()
	t.Setenv("HOME", home)
	path := writeConfig(t, body(""))
	for base, cfgPath := range map[string]string{filepath.Dir(path): path, home: writeConfig(t, body("~/"))} {
		c, err := Load(cfgPath)
		if err != nil {
			t.Fatalf("Load %s: %v", cfgPath, err)
		}
		set := 0
		for _, f := range c.pathFields() {
			name, ok := names[f.key]
			switch {
			case !ok && f.key == "silver_sources[1].path":
				// The source has subsources, so its own path is empty.
				if *f.p != "" {
					t.Errorf("%s = %q, want it left empty", f.key, *f.p)
				}
				continue
			case !ok:
				t.Errorf("%s is a path field the test does not name", f.key)
				continue
			}
			set++
			if want := filepath.Join(base, name); *f.p != want {
				t.Errorf("%s = %q, want %q", f.key, *f.p, want)
			}
		}
		if set != len(names) {
			t.Errorf("%d of the %d named path fields are path fields", set, len(names))
		}
	}

	// An absent optional path stays empty.
	c, err := loadWith(t, `"spending": {}, "income": {}`)
	if err != nil {
		t.Fatal(err)
	}
	if c.SpendPins() != "" || c.IncomePins() != "" || c.EquityTransfers != "" {
		t.Errorf("absent paths = %q, %q, %q, want empty", c.SpendPins(), c.IncomePins(), c.EquityTransfers)
	}
}

// TestLoadNamesAnEmptyRequiredPath: an empty path is left for Validate,
// which names the key that needs one.
func TestLoadNamesAnEmptyRequiredPath(t *testing.T) {
	for body, want := range map[string]string{
		`{"gold_db": "", "default_currency": "USD", "silver_sources": []}`: "config: gold_db is required",
		`{"gold_db": "/tmp/g.db", "default_currency": "USD", "silver_sources": [
            {"id": "b", "kind": "ubs", "subsources": [{"kind": "web", "path": ""}]}]}`: "config: silver_sources[0].subsources[0].path is required",
	} {
		if _, err := Load(writeConfig(t, body)); err == nil || err.Error() != want {
			t.Errorf("%s: err = %v, want %q", body, err, want)
		}
	}
}

// TestLoadAcceptsTheRetiredThinkingFormat: a model block's
// `thinkingFormat` is accepted and ignored, so a config written for an
// older release still parses under DisallowUnknownFields.
func TestLoadAcceptsTheRetiredThinkingFormat(t *testing.T) {
	c, err := loadWith(t, `"symbol_resolution": {"model": {"baseUrl": "http://127.0.0.1:1/v1",
        "api": "openai-completions", "name": "test-model", "thinkingFormat": "r1"}}`)
	if err != nil {
		t.Fatalf("a model block with thinkingFormat must load: %v", err)
	}
	if c.SymbolResolution.Model.Name != "test-model" {
		t.Errorf("model = %+v", c.SymbolResolution.Model)
	}
}

// TestValidateRefusesEmptyAndUnknownKeys holds the rest of the
// source-keyed blocks to their refusals: an inner key that is empty, a
// source no silver_sources entry declares, a wrapper outside the
// vocabulary.
func TestValidateRefusesEmptyAndUnknownKeys(t *testing.T) {
	for body, want := range map[string]string{
		`"portfolio_overrides": {"bank": {"": {"exclude": true}}}`:                                                        `config: portfolio_overrides["bank"]: empty portfolio_external_id key`,
		`"account_overrides": {"bank": {"": {"nickname": "Example"}}}`:                                                    `config: account_overrides["bank"]: empty account_external_id key`,
		`"instrument_overrides": {"bank": {"": {"asset_class": "metal", "vehicle": "etf"}}}`:                              `config: instrument_overrides["bank"]: empty instrument_external_id key`,
		`"transaction_instruments": {"bank": {"": "EX0000000001"}}`:                                                       `config: transaction_instruments["bank"]: empty lookup token key`,
		`"portfolio_overrides": {"nope": {"P1": {"exclude": true}}}`:                                                      `config: portfolio_overrides["nope"]: no silver_sources[].id matches`,
		`"spending": {"rules": [{"match": "example", "category": "FOOD_AND_DRINK_COFFEE", "scope": {"source": "nope"}}]}`: `config: spending.rules[0].scope.source "nope": no silver_sources[].id matches`,
		`"income": {"rules": [{"match": "example", "type": "INCOME_SALARY", "scope": {"source": "nope"}}]}`:               `config: income.rules[0].scope.source "nope": no silver_sources[].id matches`,
	} {
		if _, err := loadWith(t, body); err == nil || err.Error() != want {
			t.Errorf("%s: err = %v, want %q", body, err, want)
		}
	}
	if _, err := Load(writeConfig(t, `{"gold_db": "/tmp/g.db", "default_currency": "USD", "silver_sources": [
        {"id": "bank", "kind": "chase", "path": "/tmp/s.db", "taxable_wrapper": "offshore"}]}`)); err == nil ||
		err.Error() != `config: silver_sources[0].taxable_wrapper "offshore" is not a known tax wrapper` {
		t.Errorf("an unknown taxable_wrapper: err = %v", err)
	}
	// A scope naming a declared source loads.
	if _, err := loadWith(t, `"spending": {"rules": [{"match": "example", "category": "FOOD_AND_DRINK_COFFEE", "scope": {"source": "bank"}}]}`); err != nil {
		t.Errorf("a scope naming a declared source: %v", err)
	}
}

// TestTransactionInstrumentsValidation holds the new link list to the
// bar the other override families meet: the source must be declared,
// and neither half of an entry may be blank.
func TestTransactionInstrumentsValidation(t *testing.T) {
	base := func(links map[string]map[string]string) *Config {
		return &Config{
			GoldDB:          "/tmp/g.db",
			DefaultCurrency: "USD",
			SilverSources: []SilverSource{
				{ID: "viac", Kind: "viac", Path: "/tmp/v.db"},
			},
			TransactionInstruments: links,
		}
	}
	if err := base(map[string]map[string]string{
		"viac": {"Example Fund": "CH0000000001"},
	}).Validate(); err != nil {
		t.Errorf("a well-formed link list was rejected: %v", err)
	}
	for name, links := range map[string]map[string]map[string]string{
		"unknown source":   {"nope": {"Example Fund": "CH0000000001"}},
		"empty token":      {"viac": {"   ": "CH0000000001"}},
		"empty instrument": {"viac": {"Example Fund": ""}},
	} {
		if err := base(links).Validate(); err == nil {
			t.Errorf("%s was accepted", name)
		}
	}
}

// TestRuleCarriesAnExposure pins `spending.rules[].asset_class` and its
// income twin (migration 0102): an optional word for what the capital
// went into, admitted only beside the one verdict of that family whose
// cash flow section is `investing`. Every value is synthetic.
func TestRuleCarriesAnExposure(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"bank","kind":"chase","path":"/tmp/b.db"}],`

	cfg, err := Load(writeConfig(t, base+
		`"spending":{"rules":[{"match":"example fund","category":"investment","asset_class":"private_equity"}]},`+
		`"income":{"rules":[{"match":"example return","type":"capital_return","asset_class":"private_debt"}]}}`))
	if err != nil {
		t.Fatalf("a rule carrying an exposure must load: %v", err)
	}
	if got := cfg.SpendRules()[0].AssetClass; got != "private_equity" {
		t.Errorf("spending asset_class = %q, want private_equity", got)
	}
	if got := cfg.IncomeRules()[0].AssetClass; got != "private_debt" {
		t.Errorf("income asset_class = %q, want private_debt", got)
	}

	// Absent stays absent: every rule written before this existed must
	// compile to the empty string and reach the overlay as NULL.
	cfg, err = Load(writeConfig(t, base+`"spending":{"rules":[{"match":"example","category":"investment"}]}}`))
	if err != nil {
		t.Fatalf("a rule without an exposure must load: %v", err)
	}
	if got := cfg.SpendRules()[0].AssetClass; got != "" {
		t.Errorf("an absent asset_class compiled to %q, want empty", got)
	}

	for name, block := range map[string]string{
		"a non-investing verdict":        `"spending":{"rules":[{"match":"x","category":"cash_withdrawal","asset_class":"real_estate"}]}}`,
		"not an exposure at all":         `"spending":{"rules":[{"match":"x","category":"investment","asset_class":"houses"}]}}`,
		"a wrapper, not an exposure":     `"spending":{"rules":[{"match":"x","category":"investment","asset_class":"etf"}]}}`,
		"the residual node's own class":  `"spending":{"rules":[{"match":"x","category":"investment","asset_class":"cash"}]}}`,
		"the dimension's gap marker":     `"spending":{"rules":[{"match":"x","category":"investment","asset_class":"other"}]}}`,
		"income's non-investing verdict": `"income":{"rules":[{"match":"x","type":"INCOME_SALARY","asset_class":"real_estate"}]}}`,
	} {
		if _, err := Load(writeConfig(t, base+block)); err == nil {
			t.Errorf("%s: Load should have failed", name)
		}
	}
}

func TestLoadSpendingMatchNames(t *testing.T) {
	base := `{"gold_db":"/tmp/x","default_currency":"USD","silver_sources":[{"id":"bank","kind":"chase","path":"/tmp/b.db"}],`
	c, err := Load(writeConfig(t, base+`"spending":{"internal_transfer_matching":{"names":[
        {"source":"bank","match":"(?i)example bank"},
        {"source":"bank","account":"CARD1","match":"(?i)example card"}]}}}`))
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	names := c.SpendMatching().Names
	if len(names) != 2 || names[1].Account != "CARD1" {
		t.Fatalf("names = %+v", names)
	}
	for _, n := range names {
		if n.Pattern() == nil {
			t.Errorf("%q not compiled", n.Match)
		}
	}
	if !names[0].Pattern().MatchString("TRANSFER TO EXAMPLE BANK") {
		t.Error("compiled pattern does not match")
	}
	// A pattern that matches the empty string would name every leg.
	for _, match := range []string{"example|", ".*", "(?i)x?"} {
		_, err := Load(writeConfig(t, base+`"spending":{"internal_transfer_matching":{"names":[{"source":"bank","match":"`+match+`"}]}}}`))
		if want := `names[0]: match "` + match + `" matches the empty string and would name every leg`; err == nil ||
			!strings.Contains(err.Error(), want) {
			t.Errorf("match %q: err = %v, want %q", match, err, want)
		}
	}

	cases := map[string]string{
		"undeclared source": `"spending":{"internal_transfer_matching":{"names":[{"source":"other","match":"x"}]}}}`,
		"empty match":       `"spending":{"internal_transfer_matching":{"names":[{"source":"bank","match":" "}]}}}`,
		"bad pattern":       `"spending":{"internal_transfer_matching":{"names":[{"source":"bank","match":"("}]}}}`,
	}
	for name, block := range cases {
		if _, err := Load(writeConfig(t, base+block)); err == nil {
			t.Errorf("%s: Load should have failed", name)
		}
	}
}

// TestAKindNoAdapterRegistersIsRefused: a silver source's kind names a
// registered adapter, and nothing detects one. `auto` is refused like any
// other unregistered kind, and the message names the kinds that are.
func TestAKindNoAdapterRegistersIsRefused(t *testing.T) {
	known := []string{"fidelity", "schwab"}
	if err := registeredKind("schwab", known); err != nil {
		t.Errorf("a registered kind is refused: %v", err)
	}
	for _, kind := range []string{"auto", "schwabb"} {
		err := registeredKind(kind, known)
		if err == nil {
			t.Errorf("kind %q is admitted", kind)
			continue
		}
		if !strings.Contains(err.Error(), "known: fidelity, schwab") {
			t.Errorf("kind %q: the message names no known kinds: %v", kind, err)
		}
	}
	if err := registeredKind("auto", nil); err != nil {
		t.Errorf("an empty registry refuses a kind: %v", err)
	}
}

// TestTaxWrapperFromDatesAWrapper: a dated wrapper override needs the
// wrapper it dates and a YYYY-MM-DD day, and reads back as that day's
// UTC midnight.
func TestTaxWrapperFromDatesAWrapper(t *testing.T) {
	load := func(entry string) (*Config, error) {
		return Load(writeConfig(t, `{
        "gold_db": "/tmp/x", "default_currency": "USD",
        "silver_sources": [{"id": "bank", "kind": "schwab", "path": "/tmp/b.db"}],
        "account_overrides": {"bank": {"ACCT1": `+entry+`}}}`))
	}
	c, err := load(`{"tax_wrapper": "trust_non_grantor", "tax_wrapper_from": "2019-03-01"}`)
	if err != nil {
		t.Fatal(err)
	}
	if got, want := c.AccountOverrides["bank"]["ACCT1"].TaxWrapperFromEpoch(),
		time.Date(2019, time.March, 1, 0, 0, 0, 0, time.UTC).Unix(); got != want {
		t.Errorf("TaxWrapperFromEpoch = %d, want 2019-03-01 at UTC midnight", got)
	}
	if _, err := load(`{"tax_wrapper": "trust_non_grantor", "tax_wrapper_from": "2999-03-01"}`); err == nil ||
		!strings.Contains(err.Error(), "after today") {
		t.Errorf("a day ahead: %v, want a refusal", err)
	}
	// Today's date loads wherever the day has begun: just after midnight
	// east of UTC it is still yesterday in UTC.
	midnight := time.Date(2026, time.March, 2, 0, 0, 0, 0, time.UTC)
	for _, c := range []struct {
		now  time.Time
		want bool
	}{{midnight.Add(-90 * time.Minute), true}, {midnight.Add(-14 * time.Hour), true}, {midnight.Add(-15 * time.Hour), false},
		{midnight, true}} {
		if got := dayHasBegun(midnight.Unix(), c.now); got != c.want {
			t.Errorf("dayHasBegun(%s at %s) = %v", midnight.Format(time.DateOnly), c.now.Format(time.RFC3339), got)
		}
	}
	if _, err := load(`{"tax_wrapper": "trust_non_grantor", "tax_wrapper_from": "1970-01-01"}`); err == nil ||
		!strings.Contains(err.Error(), "not after 1970-01-01") {
		t.Errorf("the epoch: %v, want a refusal", err)
	}
	if _, err := load(`{"category": "Example", "tax_wrapper_from": "2019-03-01"}`); err == nil ||
		!strings.Contains(err.Error(), "dates a tax_wrapper") {
		t.Errorf("a date with no wrapper: %v, want a refusal", err)
	}
	if _, err := load(`{"tax_wrapper": "trust_non_grantor", "tax_wrapper_from": "03/01/2099"}`); err == nil {
		t.Error("a day not in YYYY-MM-DD accepted")
	}
}

// TestAnOverrideRestatesTheAccountKind: account_kind takes a canonical
// account kind, never the synthetic overlay or a liability, and nothing
// else.
func TestAnOverrideRestatesTheAccountKind(t *testing.T) {
	load := func(entry string) error {
		_, err := Load(writeConfig(t, `{
        "gold_db": "/tmp/x", "default_currency": "USD",
        "silver_sources": [{"id": "linked", "kind": "plaid", "path": "/tmp/l.db"}],
        "account_overrides": {"linked": {"ACCT1": `+entry+`}}}`))
		return err
	}
	if err := load(`{"account_kind": "custody", "tax_wrapper": "taxable_personal"}`); err != nil {
		t.Errorf("a custody account refused: %v", err)
	}
	for _, bad := range []string{`{"account_kind": "wallet"}`, `{"account_kind": "overlay"}`,
		`{"account_kind": "cash", "exclude": true}`, `{"account_kind": "card"}`, `{"account_kind": "mortgage"}`} {
		if err := load(bad); err == nil {
			t.Errorf("%s accepted, want a refusal", bad)
		}
	}
}

// A config is one object and nothing after it: text after its closing
// brace is refused with its place, since every block there would be
// ignored. White space after it is no text.
func TestLoadRefusesTextAfterTheConfig(t *testing.T) {
	const base = `{"gold_db": "/tmp/g.db", "default_currency": "USD", "silver_sources": []}`
	for name, tc := range map[string]struct{ body, want string }{
		"a block after an early brace": {base + `, "spending": {"rules": []}}`, "text follows the config's closing brace (line 1, column 74)"},
		"a comma":                      {base + "\n,\n", "text follows the config's closing brace (line 2, column 1)"},
		"a second object":              {base + "\n  {}", "text follows the config's closing brace (line 2, column 3)"},
	} {
		if _, err := Load(writeConfig(t, tc.body)); err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%s: err = %v, want %q", name, err, tc.want)
		}
	}
	if _, err := Load(writeConfig(t, base+" \n\t\r\n")); err != nil {
		t.Errorf("white space after the config: %v", err)
	}
}

// A key written twice in one object is refused with both places: the
// decoder would merge two blocks, or keep the last of two values, and
// the setup edits the last one alone.
func TestLoadRefusesAKeyWrittenTwice(t *testing.T) {
	for name, tc := range map[string]struct{ body, want string }{
		"a block": {"{\"gold_db\": \"/tmp/g.db\", \"default_currency\": \"USD\", \"silver_sources\": [],\n" +
			" \"spending\": {\"pins\": \"pins.csv\"},\n \"spending\": {\"rules\": []}}",
			`the key "spending" is written twice (line 2, column 2 and line 3, column 2)`},
		"a value": {`{"gold_db": "/tmp/g.db", "default_currency": "USD", "default_currency": "CHF", "silver_sources": []}`,
			`the key "default_currency" is written twice (line 1, column 26 and line 1, column 53)`},
		"inside a source": {`{"gold_db": "/tmp/g.db", "default_currency": "USD",` + "\n" +
			`"silver_sources": [{"id": "bank", "kind": "chase", "path": "/tmp/a.db", "path": "/tmp/b.db"}]}`,
			`the key "path" is written twice (line 2, column 52 and line 2, column 73)`},
	} {
		if _, err := Load(writeConfig(t, tc.body)); err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%s: err = %v, want %q", name, err, tc.want)
		}
	}
	// The same key in two objects is written once in each.
	if _, err := Load(writeConfig(t, `{"gold_db": "/tmp/g.db", "default_currency": "USD", "silver_sources": [
        {"id": "a", "kind": "chase", "path": "/tmp/a.db"}, {"id": "b", "kind": "chase", "path": "/tmp/b.db"}]}`)); err != nil {
		t.Errorf("one key in two objects: %v", err)
	}
}
