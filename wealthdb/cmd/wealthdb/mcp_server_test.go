package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// connect runs s's MCP server over an in-memory transport and returns
// a connected client session.
func connect(t *testing.T, s *mcpServer, today time.Time) *mcp.ClientSession {
	t.Helper()
	ctx := context.Background()
	st, ct := mcp.NewInMemoryTransports()
	ss, err := s.newServer(today).Connect(ctx, st, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = ss.Close() })
	cs, err := mcp.NewClient(&mcp.Implementation{Name: "test", Version: "0"}, nil).Connect(ctx, ct, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = cs.Close() })
	return cs
}

func resultText(r *mcp.CallToolResult) string {
	var b strings.Builder
	for _, c := range r.Content {
		if tc, ok := c.(*mcp.TextContent); ok {
			b.WriteString(tc.Text)
		}
	}
	return b.String()
}

// TestMCPInitialize: the instructions open with the date and, on the
// privacy server, say what is redacted; the server offers tools and
// resources and nothing else.
func TestMCPInitialize(t *testing.T) {
	t.Parallel()
	cfg := setupCashflowGold(t)
	day := time.Date(2026, 10, 4, 23, 0, 0, 0, time.UTC)
	for _, privacy := range []bool{false, true} {
		init := connect(t, newTestMCP(cfg, privacy), day).InitializeResult()
		if !strings.HasPrefix(init.Instructions, "Today is 2026-10-04 (UTC).") {
			t.Errorf("instructions open with %q", strings.SplitN(init.Instructions, "\n", 2)[0])
		}
		if strings.Contains(init.Instructions, privacyNotice) != privacy {
			t.Errorf("privacy %v: the privacy notice present = %v", privacy, !privacy)
		}
		// The capabilities as the wire carries them: one key per
		// capability offered.
		raw, err := json.Marshal(init.Capabilities)
		if err != nil {
			t.Fatal(err)
		}
		var caps map[string]json.RawMessage
		if err := json.Unmarshal(raw, &caps); err != nil {
			t.Fatal(err)
		}
		_, tools := caps["tools"]
		_, resources := caps["resources"]
		if !tools || !resources || len(caps) != 2 {
			t.Errorf("capabilities = %s, want tools and resources only", raw)
		}
		if init.ServerInfo.Name != "wealthdb" {
			t.Errorf("server name = %q", init.ServerInfo.Name)
		}
	}
}

// TestMCPToolList: fourteen tools, every one read-only, idempotent and
// closed-world, none with a required parameter, each view enum the
// family's own.
func TestMCPToolList(t *testing.T) {
	t.Parallel()
	cs := connect(t, newTestMCP(setupCashflowGold(t), false), time.Now())
	res, err := cs.ListTools(context.Background(), nil)
	if err != nil {
		t.Fatal(err)
	}
	notes := map[string]string{}
	for _, spec := range toolSpecs {
		notes[spec.name] = spec.notes
	}
	var names []string
	for _, tool := range res.Tools {
		names = append(names, tool.Name)
		if tool.Name != "describe" && notes[tool.Name] == "" {
			t.Errorf("%s has no note for describe", tool.Name)
		}
		a := tool.Annotations
		if a == nil || !a.ReadOnlyHint || !a.IdempotentHint || a.OpenWorldHint == nil || *a.OpenWorldHint ||
			a.DestructiveHint == nil || *a.DestructiveHint {
			t.Errorf("%s: annotations = %+v, want read-only, idempotent, closed-world, not destructive", tool.Name, a)
		}
		schema, _ := json.Marshal(tool.InputSchema)
		var sm struct {
			Type       string                    `json:"type"`
			Required   []string                  `json:"required"`
			Properties map[string]map[string]any `json:"properties"`
		}
		if err := json.Unmarshal(schema, &sm); err != nil || sm.Type != "object" {
			t.Errorf("%s: schema %s is not an object schema", tool.Name, schema)
		}
		if len(sm.Required) > 0 {
			t.Errorf("%s: required parameters %v; every parameter is optional", tool.Name, sm.Required)
		}
		for name, prop := range sm.Properties {
			if prop["description"] == "" || prop["type"] == "" {
				t.Errorf("%s.%s: no type or description", tool.Name, name)
			}
		}
	}
	sort.Strings(names)
	want := "cashflow,categorizations,describe,exposure,gains,holdings,income,resolutions,returns,snapshots,spending,status,transactions,yield"
	if got := strings.Join(names, ","); got != want {
		t.Errorf("tools = %s, want %s", got, want)
	}
}

// TestEveryDiagnosticToolHasACommand: each diagnostic the server serves
// beside the reports is a CLI command too.
func TestEveryDiagnosticToolHasACommand(t *testing.T) {
	t.Parallel()
	for _, name := range []string{"transactions", "status", "snapshots", "resolutions", "categorizations"} {
		if _, ok := subcommands[name]; !ok {
			t.Errorf("the CLI has no %s, yet the server serves it", name)
		}
	}
}

// TestMCPCallShapes: a call answers with text and the header line; a
// bad call is a tool error the model can read, not a protocol error.
func TestMCPCallShapes(t *testing.T) {
	t.Parallel()
	cs := connect(t, newTestMCP(setupCashflowGold(t), false), time.Now())
	ctx := context.Background()
	res, err := cs.CallTool(ctx, &mcp.CallToolParams{Name: "cashflow",
		Arguments: map[string]any{"view": "flows", "from": "2026-05-01", "to": "2026-06-30", "level": "class"}})
	if err != nil || res.IsError {
		t.Fatalf("call: %v %s", err, resultText(res))
	}
	if text := resultText(res); !strings.HasPrefix(text, "cashflow flows · window 2026-05-01 → 2026-06-30 · USD · period=total · level=class") {
		t.Errorf("header = %s", strings.SplitN(text, "\n", 2)[0])
	}

	res, err = cs.CallTool(ctx, &mcp.CallToolParams{Name: "cashflow", Arguments: map[string]any{"view": "sankey", "period": "annual"}})
	if err != nil {
		t.Fatalf("a refused call is a protocol error: %v", err)
	}
	if !res.IsError || !strings.Contains(resultText(res), "sankey takes no period") {
		t.Errorf("sankey with a period: isError %v, %s", res.IsError, resultText(res))
	}

	res, err = cs.CallTool(ctx, &mcp.CallToolParams{Name: "spending", Arguments: map[string]any{"format": "json", "from": "2026"}})
	if err != nil || res.IsError {
		t.Fatalf("json call: %v %s", err, resultText(res))
	}
	if res.StructuredContent == nil {
		t.Error("a json result carries no structured content")
	}
}

// TestMCPExposureRefusals: country belongs to two views and takes two
// values, and a series (period with from and to) takes the CLI's
// refusals; anything else is a tool error that says so, and names the
// view a condition chose. A result by domicile says so in its header.
func TestMCPExposureRefusals(t *testing.T) {
	t.Parallel()
	cs := connect(t, newTestMCP(setupExposureGold(t), false), time.Now())
	ctx := context.Background()
	for _, c := range []struct {
		args map[string]any
		want string
	}{
		{map[string]any{"view": "classes", "country": "domicile"}, "country belongs to the countries and securities views"},
		{map[string]any{"country": "domicile"}, "country belongs to the countries and securities views"},
		{map[string]any{"view": "countries", "country": "home"}, "is not one of its values"},
		// A series is the CLI's --period, with its refusals.
		{map[string]any{"view": "securities", "period": "quarterly"}, "exposure: period belongs to the classes, sectors"},
		{map[string]any{"view": "countries", "period": "quarterly", "as_of": "2026-06-30"}, "as_of names one day; a series takes a window instead"},
		{map[string]any{"view": "countries", "from": "2026-01"}, "exposure: from and to belong to a series: give a period too"},
		{map[string]any{"view": "countries", "period": "monthly", "from": "2099"}, "the window starts after today"},
		{map[string]any{"view": "countries", "period": "monthly", "from": "2026-06", "to": "2026-01"}, `exposure: from "2026-06" is after to "2026-01"`},
		{map[string]any{"view": "classes", "period": "quarterly", "filter": "issuer contains a"},
			"period belongs to the " + andList(exposureFamily.seriesViews()) + " views (view issuers chosen for the issuer condition)"},
		{map[string]any{"view": "classes", "filter": "period >= 2026-05"}, "period is a series' column: give period=quarterly with from and to"},
		// A view that takes no series names those that do.
		{map[string]any{"view": "securities", "filter": "period >= 2026-05"},
			"give period=quarterly with from and to on the " + andList(exposureFamily.seriesViews()) + " views"},
		// A refusal spells the parameters as the tool takes them.
		{map[string]any{"view": "funds", "benchmark": "Test mix"}, "exposure: benchmark belongs to the "},
		{map[string]any{"view": "countries", "benchmark": "Test mix", "country": "domicile"}, "benchmark takes no country domicile"},
		{map[string]any{"view": "classes", "benchmark": "Test mix", "period": "quarterly"}, "benchmark takes no period"},
	} {
		res, err := cs.CallTool(ctx, &mcp.CallToolParams{Name: "exposure", Arguments: c.args})
		if err != nil {
			t.Fatalf("%v: a refused call is a protocol error: %v", c.args, err)
		}
		if !res.IsError || !strings.Contains(resultText(res), c.want) {
			t.Errorf("%v: isError %v, %s", c.args, res.IsError, resultText(res))
		}
	}
	res, err := cs.CallTool(ctx, &mcp.CallToolParams{Name: "exposure",
		Arguments: map[string]any{"view": "countries", "as_of": "2026-06-30", "country": "domicile"}})
	if err != nil {
		t.Fatalf("by domicile: %v", err)
	}
	if res.IsError {
		t.Fatalf("by domicile: %s", resultText(res))
	}
	if header, _, _ := strings.Cut(resultText(res), "\n"); !strings.Contains(header, "country by domicile") {
		t.Errorf("by domicile: header %q", header)
	}
	// A condition on the series' period still lets another condition
	// move the call to the view that prints its column; a lone to
	// begins the series with the data.
	for _, c := range []struct {
		args map[string]any
		want string
	}{
		{map[string]any{"view": "classes", "period": "quarterly", "from": "2026-01", "to": "2026-06",
			"filter": []any{"period >= 2026-Q2", "country = US"}}, "view countries chosen for the country condition"},
		{map[string]any{"view": "classes", "period": "quarterly", "to": "2026-06"}, "window start of data → 2026-06-30"},
	} {
		res, err := cs.CallTool(ctx, &mcp.CallToolParams{Name: "exposure", Arguments: c.args})
		if err != nil || res.IsError || !strings.Contains(resultText(res), c.want) {
			t.Errorf("%v: %v %s", c.args, err, resultText(res))
		}
	}
}

// refusals calls tool with each case's arguments and wants a tool error
// that says the case's text.
func refusals(t *testing.T, cs *mcp.ClientSession, tool string, cases []struct {
	args map[string]any
	want string
}) {
	t.Helper()
	for _, c := range cases {
		res, err := cs.CallTool(context.Background(), &mcp.CallToolParams{Name: tool, Arguments: c.args})
		if err != nil {
			t.Fatalf("%v: a refused call is a protocol error: %v", c.args, err)
		}
		if !res.IsError || !strings.Contains(resultText(res), c.want) {
			t.Errorf("%s %v: isError %v, %s", tool, c.args, res.IsError, resultText(res))
		}
	}
}

// callHeader is the first line of a call's result, which must be no error.
func callHeader(t *testing.T, cs *mcp.ClientSession, tool string, args map[string]any) string {
	t.Helper()
	res, err := cs.CallTool(context.Background(), &mcp.CallToolParams{Name: tool, Arguments: args})
	if err != nil || res.IsError {
		t.Fatalf("%s %v: %v %s", tool, args, err, resultText(res))
	}
	h, _, _ := strings.Cut(resultText(res), "\n")
	return h
}

// TestMCPCashflowPlanRefusals: the cash flow projection covers whole
// months from next month on, takes no level or investing grain and no
// total period, and its assumptions belong to it alone.
func TestMCPCashflowPlanRefusals(t *testing.T) {
	t.Parallel()
	cs := connect(t, newTestMCP(setupYieldGold(t), false), time.Now())
	now := time.Now().UTC()
	month := time.Date(now.Year(), now.Month(), 1, 0, 0, 0, 0, time.UTC)
	next := month.AddDate(0, 1, 0)
	refusals(t, cs, "cashflow", []struct {
		args map[string]any
		want string
	}{
		{map[string]any{"view": "projection", "from": month.Format(time.DateOnly)}, "it starts in " +
			next.Format("2006-01") + " or later"},
		{map[string]any{"view": "projection", "from": next.AddDate(0, 0, 14).Format(time.DateOnly),
			"to": next.AddDate(0, 3, -1).Format(time.DateOnly)}, "covers whole months"},
		{map[string]any{"view": "projection", "from": next.Format(time.DateOnly),
			"to": next.AddDate(0, 1, 14).Format(time.DateOnly)}, "covers whole months"},
		{map[string]any{"view": "projection", "level": "class"}, "projection takes no level or investing"},
		{map[string]any{"view": "projection", "period": "total"}, "projection takes period monthly"},
		{map[string]any{"view": "summary", "rates": "forward"}, "rates, maturing and shift belong to the projection view"},
	})
}

// paramDefault finds the default a parameter's doc states: "(default
// both)", "full (default)", "(primary, default)".
var paramDefault = regexp.MustCompile(`\(default ([a-z0-9_]+)|([a-z0-9_]+) \(default[);]|\(([a-z0-9_]+), default\)`)

// TestMCPParamDocsStateTheDefault: a parameter doc that states its
// option's default states the one MCP applies (option.def), on every
// view the option is the family's or the view's own.
func TestMCPParamDocsStateTheDefault(t *testing.T) {
	t.Parallel()
	checked := 0
	for _, spec := range toolSpecs {
		fam := spec.family
		if fam == nil {
			continue
		}
		for _, p := range spec.params {
			m := paramDefault.FindStringSubmatch(p.doc)
			if m == nil || !slices.ContainsFunc(fam.options, func(o option) bool { return o.name == p.name }) {
				continue
			}
			stated := m[1] + m[2] + m[3]
			for i := range fam.views {
				o := optionOf(fam.optionsFor(&fam.views[i]), p.name)
				def := o.def[1]
				switch {
				case def == "" && o.kind == optFlag:
					def = "false"
				case def == "" && o.kind == optInt:
					def = "0"
				}
				if def != stated {
					t.Errorf("%s %s on %q: the doc says default %s, the option %q", spec.name, p.name,
						fam.views[i].name, stated, def)
				}
			}
			checked++
		}
	}
	if checked < 10 {
		t.Errorf("only %d documented defaults checked; the pattern misses the docs", checked)
	}
}

// TestMCPGainsHoldingsRefusals: an option of one view is refused on the
// others, never ignored: realized's documents and order, the cost-basis
// reading off the views that count a missing basis, and positions' cash
// and cost-basis reading.
func TestMCPGainsHoldingsRefusals(t *testing.T) {
	t.Parallel()
	cs := connect(t, newTestMCP(setupGainsGold(t), false), time.Now())
	refusals(t, cs, "gains", []struct {
		args map[string]any
		want string
	}{
		{map[string]any{"view": "summary", "documents": "all"}, "gains: documents and newest_first belong to view=realized"},
		{map[string]any{"view": "lots", "newest_first": true}, "gains: documents and newest_first belong to view=realized"},
		{map[string]any{"view": "coverage", "missing_basis": "zero"}, "gains: missing_basis does not apply to view=coverage"},
		{map[string]any{"view": "check", "missing_basis": "zero"}, "gains: missing_basis does not apply to view=check"},
	})
	refusals(t, cs, "holdings", []struct {
		args map[string]any
		want string
	}{
		{map[string]any{"view": "accounts", "missing_basis": "zero"}, "holdings: missing_basis belongs to view=positions"},
		{map[string]any{"view": "accounts", "with_cash": true}, "holdings: with_cash belongs to view=positions"},
		{map[string]any{"with_cash": false}, "holdings: with_cash belongs to view=positions"},
	})
}

// TestMCPSpendingVsLastYear: vs_last_year belongs to categories and to
// the periods that fall on the same days a year earlier, and the header
// says a call set it.
func TestMCPSpendingVsLastYear(t *testing.T) {
	t.Parallel()
	cs := connect(t, newTestMCP(setupSpendingGold(t), false), time.Now())
	refusals(t, cs, "spending", []struct {
		args map[string]any
		want string
	}{
		{map[string]any{"view": "summary", "vs_last_year": true}, "spending: vs_last_year belongs to view=categories"},
		{map[string]any{"view": "categories", "vs_last_year": true, "period": "weekly"},
			"spending: vs_last_year takes a monthly, quarterly, annual or total period"},
	})
	if h := callHeader(t, cs, "spending", map[string]any{"view": "categories", "vs_last_year": true}); !strings.Contains(h,
		"vs_last_year") {
		t.Errorf("vs_last_year: header %q", h)
	}
}

// TestMCPYieldRefusals: converted belongs to the aggregate views; a
// series takes a period, a view that has one and a window, not an as_of
// day or a window after today. A converted or a series call says so in
// its header, the series with its first and last period end.
func TestMCPYieldRefusals(t *testing.T) {
	t.Parallel()
	cs := connect(t, newTestMCP(setupYieldGold(t), false), time.Now())
	next := time.Now().UTC().AddDate(1, 0, 0).Format("2006")
	refusals(t, cs, "yield", []struct {
		args map[string]any
		want string
	}{
		{map[string]any{"view": "cash", "converted": true},
			"converted belongs to the global, sources, portfolios and accounts views"},
		{map[string]any{"from": "2026-01-01"}, "yield: from and to belong to a series: give a period too"},
		{map[string]any{"view": "positions", "period": "quarterly"},
			"yield: period belongs to the global, sources, portfolios, accounts and curve views"},
		{map[string]any{"period": "quarterly", "as_of": "2026-06-30"}, "yield: as_of names one day"},
		{map[string]any{"period": "quarterly", "from": next, "to": next}, "yield: the window starts after today"},
		{map[string]any{"period": "weekly"}, "is not one of its values"},
	})
	if h := callHeader(t, cs, "yield", map[string]any{"converted": true, "as_of": "2026-06-30"}); !strings.Contains(h,
		"· converted ·") {
		t.Errorf("converted: header %q", h)
	}
	if h := callHeader(t, cs, "yield", map[string]any{"view": "curve", "period": "quarterly", "from": "2026-01-01",
		"to": "2026-06-30"}); !strings.Contains(h, "window 2026-03-31 → 2026-06-30") || !strings.Contains(h, "series quarterly") ||
		strings.Contains(h, "as of") {
		t.Errorf("series: header %q", h)
	}
}

// TestMCPIncomeForwardRefusals: the assumptions belong to the forward
// views, level to types, and of the forward views period to projection,
// monthly, quarterly or annual. A forward call's header names its
// assumptions.
func TestMCPIncomeForwardRefusals(t *testing.T) {
	t.Parallel()
	cs := connect(t, newTestMCP(setupYieldGold(t), false), time.Now())
	refusals(t, cs, "income", []struct {
		args map[string]any
		want string
	}{
		{map[string]any{"view": "summary", "rates": "forward"}, "rates, maturing and shift belong to the projection"},
		{map[string]any{"view": "summary", "shift": 25}, "rates, maturing and shift belong to the projection"},
		{map[string]any{"view": "projection", "level": "primary"}, "level belongs to the types view"},
		{map[string]any{"view": "calendar", "period": "monthly"}, "of the forward views, period belongs to projection"},
		{map[string]any{"view": "projection", "period": "total"}, "the forward views take period monthly | quarterly | annual"},
	})
	h := callHeader(t, cs, "income", map[string]any{"view": "projection", "rates": "forward", "maturing": "roll",
		"shift": -50})
	if !strings.Contains(h, "period=monthly · rates=forward · maturing=roll · shift=-50bp") {
		t.Errorf("projection: header %q", h)
	}
}

// TestMCPForwardWindowsAreTheFamilys: a window looks forward only on the
// views of its own family that do. gains shares the entity views' names
// with income's forward views, yet reads the trailing year to today, as
// `wealthdb gains` does; income's forward views and cashflow's
// projection default to the horizon after the current month.
func TestMCPForwardWindowsAreTheFamilys(t *testing.T) {
	t.Parallel()
	cs := connect(t, onFixtureToday(newTestMCP(setupYieldGold(t), false)), fixtureToday)
	from, to, err := parseTrailingYearWindow(nil, fixtureToday)
	if err != nil {
		t.Fatal(err)
	}
	trailing := "window " + formatDate(from) + " → " + formatDate(to)
	fwdFrom, fwdTo, err := parseForwardWindow("", "", fixtureToday, 12)
	if err != nil {
		t.Fatal(err)
	}
	ahead := "window " + formatDate(fwdFrom) + " → " + formatDate(fwdTo)
	for _, c := range []struct {
		tool string
		args map[string]any
		want string
	}{
		{"gains", map[string]any{"view": "sources"}, trailing},
		{"gains", map[string]any{"view": "positions"}, trailing},
		{"gains", map[string]any{"view": "accounts", "from": "2026-01-01"}, "window 2026-01-01 → " + formatDate(to)},
		{"gains", map[string]any{"view": "portfolios", "to": "2026-06-30"}, "window start of data → 2026-06-30"},
		{"income", map[string]any{"view": "sources"}, ahead},
		{"income", map[string]any{"view": "summary"}, trailing},
		{"cashflow", map[string]any{"view": "projection"}, ahead},
		{"cashflow", map[string]any{"view": "summary"}, trailing},
	} {
		if h := callHeader(t, cs, c.tool, c.args); !strings.Contains(h, c.want) {
			t.Errorf("%s %v: header %q, want %q", c.tool, c.args, h, c.want)
		}
	}
}

// TestMCPMissingGold: before the first load every call says what to run.
func TestMCPMissingGold(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	cfg := filepath.Join(dir, "wealthdb.cfg")
	body := `{"gold_db": "` + filepath.Join(dir, "none.db") + `", "default_currency": "USD", "silver_sources": []}`
	if err := os.WriteFile(cfg, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	s := newTestMCP(cfg, false)
	_, err := callTool(t, s, "holdings", map[string]any{})
	if err == nil || !strings.Contains(err.Error(), "wealthdb -c "+cfg+" init") {
		t.Fatalf("err = %v, want the init hint for the server's config", err)
	}
	// The model reads the hint with the config's path taken out.
	const hint = "there is no database yet: run 'wealthdb -c <config> init' and 'wealthdb -c <config> load -a' first"
	if got := s.scrubPaths(err.Error()); got != hint {
		t.Errorf("the hint as the model reads it: %q, want %q", got, hint)
	}
	if msg := s.scrubPaths("open " + filepath.Join(dir, "none.db") + " in " + cfg); strings.Contains(msg, dir) {
		t.Errorf("a path survived the scrub: %s", msg)
	}
	if got := s.goldStale().Error(); got != "the MCP server is older than the database it reads; run 'wealthdb -c "+cfg+" mcp restart'" {
		t.Errorf("the stale hint: %q", got)
	}

	// A path the hint quotes is taken out as well: in double quotes, and
	// in single quotes that a single quote of its own breaks in two.
	for _, c := range []struct{ folder, quote string }{{"it's mine", `"`}, {"it's $5", `'`}} {
		odd := filepath.Join(dir, c.folder, "wealthdb.cfg")
		if !strings.HasPrefix(shellWord(odd), c.quote) {
			t.Fatalf("%s: shellWord quotes it as %s, want %s", c.folder, shellWord(odd), c.quote)
		}
		if err := os.MkdirAll(filepath.Dir(odd), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(odd, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		s = newTestMCP(odd, false)
		if _, err = callTool(t, s, "holdings", map[string]any{}); err == nil {
			t.Fatal("no error")
		}
		if !strings.Contains(err.Error(), "wealthdb -c "+shellWord(odd)+" init") {
			t.Errorf("%s: the hint does not quote the path as commandFor does: %v", c.folder, err)
		}
		if got := s.scrubPaths(err.Error()); got != hint {
			t.Errorf("the hint for the path in %s: %q, want %q", c.folder, got, hint)
		}
	}
}

// TestMCPScrubPathsLongestFirst: a path that extends another keeps
// its own label, whatever order the scrub meets them in.
func TestMCPScrubPathsLongestFirst(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	cfg := filepath.Join(dir, "wealthdb.cfg")
	gold := cfg + ".gold"
	body := `{"gold_db": "` + gold + `", "default_currency": "USD", "silver_sources": []}`
	if err := os.WriteFile(cfg, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	s := newTestMCP(cfg, false)
	for range 20 {
		if got, want := s.scrubPaths("open "+gold+" in "+cfg), "open <gold> in <config>"; got != want {
			t.Fatalf("scrubPaths = %q, want %q", got, want)
		}
	}
}

// TestMCPDescribe: every topic answers, an unknown one lists them all.
func TestMCPDescribe(t *testing.T) {
	t.Parallel()
	s := newTestMCP(setupCashflowGold(t), false)
	topics := append(append([]string{""}, s.reportToolNames()...), describeTopics...)
	for _, topic := range topics {
		text, err := callTool(t, s, "describe", map[string]any{"topic": topic})
		if err != nil || text == "" {
			t.Errorf("describe %q: %v", topic, err)
		}
	}
	text, _ := callTool(t, s, "describe", map[string]any{"topic": "spending"})
	for _, want := range []string{"categories: period*", "merchant*", "Filters each view takes", "transactions: source, account, category, merchant"} {
		if !strings.Contains(text, want) {
			t.Errorf("describe spending lacks %q", want)
		}
	}
	if _, err := callTool(t, s, "describe", map[string]any{"topic": "weather"}); err == nil ||
		!strings.Contains(err.Error(), "holdings") || !strings.Contains(err.Error(), "glossary") {
		t.Errorf("unknown topic: err = %v", err)
	}
}

// TestMCPResources: the guide is published for clients that preload.
func TestMCPResources(t *testing.T) {
	t.Parallel()
	cs := connect(t, newTestMCP(setupCashflowGold(t), false), time.Now())
	ctx := context.Background()
	list, err := cs.ListResources(ctx, nil)
	if err != nil {
		t.Fatal(err)
	}
	uris := map[string]bool{}
	for _, r := range list.Resources {
		uris[r.URI] = true
	}
	for _, want := range []string{"wealthdb://guide", "wealthdb://guide/cashflow", "wealthdb://guide/quality"} {
		if !uris[want] {
			t.Errorf("no resource %s", want)
		}
	}
	got, err := cs.ReadResource(ctx, &mcp.ReadResourceParams{URI: "wealthdb://guide/cashflow"})
	if err != nil || len(got.Contents) != 1 || !strings.HasPrefix(got.Contents[0].Text, "cashflow — ") {
		t.Errorf("read guide/cashflow: %v %+v", err, got)
	}
}

// TestMCPEmptyResultListsValues: a filter that matches nothing says
// which values its column takes, so the next call can correct it.
func TestMCPEmptyResultListsValues(t *testing.T) {
	t.Parallel()
	s := newTestMCP(setupCashflowGold(t), false)
	text, err := callTool(t, s, "cashflow", map[string]any{"from": "2026", "to": "2026", "section": "operating_out", "class": "Mortgage"})
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"view flows chosen for the section, class filter", "(no rows: nothing matched the filter; a finer view (transactions) may carry",
		"class values here:", "Mortgage"} {
		if !strings.Contains(text, want) {
			t.Errorf("empty result lacks %q:\n%s", want, text)
		}
	}
}

// TestMCPStatedIsASideView: returns' stated view is no finer grain of
// accounts. An accounts call that matches nothing does not point to it,
// a filter never moves a call to or from it, and the help lists it
// apart from the coarse-to-fine order.
func TestMCPStatedIsASideView(t *testing.T) {
	t.Parallel()
	s := newTestMCP(setupReturnsGold(t), false)
	text, err := callTool(t, s, "returns", map[string]any{"view": "accounts", "account": "no-such-account"})
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(text, "(no rows: nothing matched the filter)") || strings.Contains(text, "stated") {
		t.Errorf("empty accounts result points elsewhere:\n%s", text)
	}
	for _, c := range []struct{ view, want string }{{"global", "accounts"}, {"stated", "stated"}} {
		got, ok := escalate(returnsFamily.walk(c.view), func(v string) bool {
			return carriesAll(returnsFamily.carries(), v, []string{"account"})
		}, c.view)
		if got != c.want || !ok {
			t.Errorf("escalate(%s, account) = %s %v, want %s", c.view, got, ok, c.want)
		}
	}
	help, err := callTool(t, s, "describe", map[string]any{"topic": "returns"})
	if err != nil {
		t.Fatal(err)
	}
	ladder, side, ok := strings.Cut(help, "Outside that order")
	if !ok || strings.Contains(ladder[strings.Index(ladder, "Filters each view takes"):], "stated:") ||
		!strings.Contains(side, "stated: source, account") {
		t.Errorf("returns help does not list stated apart:\n%s", help)
	}
	// The document fixes the periods and the currency: the view refuses
	// every option that would set them, and its header names none.
	for _, arg := range []map[string]any{{"method": "twr"}, {"currency": "CHF"}, {"period": "monthly"},
		{"annualize": "never"}, {"netting": false}, {"inception": "strict"}} {
		arg["view"] = "stated"
		if _, err := callTool(t, s, "returns", arg); err == nil || !strings.Contains(err.Error(), "stated takes no") {
			t.Errorf("returns %v: %v, want the stated view's refusal", arg, err)
		}
	}
	stated, err := callTool(t, s, "returns", map[string]any{"view": "stated"})
	if err != nil {
		t.Fatal(err)
	}
	if head, _, _ := strings.Cut(stated, "\n"); !strings.Contains(head, "each period in the currency its document states") ||
		strings.Contains(head, "method=") {
		t.Errorf("stated header = %q, want the document-currency line and no method", head)
	}
}

// TestMCPCharBudget: max_chars bounds a page, the server's --chars
// sets the default, a limit bounds rows within it, and max_chars has no
// unlimited value.
func TestMCPCharBudget(t *testing.T) {
	t.Parallel()
	s := newTestMCP(setupCashflowGold(t), false)
	whole, err := callTool(t, s, "transactions", map[string]any{"from": "2026", "to": "2026"})
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(whole, "showing rows") {
		t.Fatalf("the default budget cut a small result:\n%s", whole)
	}
	budget := utf8.RuneCountInString(whole) - 1
	text, err := callTool(t, s, "transactions", map[string]any{"from": "2026", "to": "2026", "max_chars": budget})
	if err != nil {
		t.Fatal(err)
	}
	if utf8.RuneCountInString(text) > budget || !strings.Contains(text, "showing rows 1–") || strings.Contains(text, "showing rows 1–1 ") ||
		!strings.Contains(text, fmt.Sprintf("all rows: max_chars=%d;", utf8.RuneCountInString(whole))) {
		t.Errorf("max_chars %d:\n%s", budget, text)
	}
	s.chars = budget
	if def, _ := callTool(t, s, "transactions", map[string]any{"from": "2026", "to": "2026"}); def != text {
		t.Errorf("--chars %d is not the default:\n%s", budget, def)
	}
	s.chars = defaultMCPChars
	limited, err := callTool(t, s, "transactions", map[string]any{"from": "2026", "to": "2026", "limit": 1})
	if err != nil || !strings.Contains(limited, "showing rows 1–1 of") {
		t.Errorf("limit 1: %v\n%s", err, limited)
	}
	for _, bad := range []any{0, -5} {
		if _, err := callTool(t, s, "transactions", map[string]any{"max_chars": bad}); err == nil ||
			!strings.Contains(err.Error(), "no unlimited value") {
			t.Errorf("max_chars %v: err = %v", bad, err)
		}
	}
	for name, want := range map[string]string{
		"limit":  "transactions: limit must be 0 or more, not -1; leave it out (or 0) for as many rows as max_chars holds",
		"offset": "transactions: offset must be 0 or more, not -1",
	} {
		if _, err := callTool(t, s, "transactions", map[string]any{name: -1}); err == nil || err.Error() != want {
			t.Errorf("%s -1: err = %v, want %s", name, err, want)
		}
	}
}

// TestMCPPagingPastTheEnd: an offset past the last row returns no rows,
// never the whole unfiltered result, and a huge limit is refused rather
// than overflowing.
func TestMCPPagingPastTheEnd(t *testing.T) {
	t.Parallel()
	s := newTestMCP(setupCashflowGold(t), false)
	text, err := callTool(t, s, "transactions", map[string]any{"from": "2026", "to": "2026", "kind": "dividend", "offset": 5})
	if err != nil {
		t.Fatal(err)
	}
	if strings.Count(text, "\n| bank |") != 0 || !strings.Contains(text, "no rows at offset=5") {
		t.Errorf("offset past the end:\n%s", text)
	}
	if _, err := callTool(t, s, "transactions", map[string]any{"limit": "9223372036854775807", "offset": 1}); err == nil ||
		!strings.Contains(err.Error(), "at most") {
		t.Errorf("a huge limit: err = %v", err)
	}
}

// TestMCPEmptyJSON: an empty result in json is still the json object,
// with the explanation in its note.
func TestMCPEmptyJSON(t *testing.T) {
	t.Parallel()
	s := newTestMCP(setupCashflowGold(t), false)
	text, err := callTool(t, s, "spending", map[string]any{"view": "transactions", "merchant": "zzzz", "format": "json"})
	if err != nil {
		t.Fatal(err)
	}
	var r jsonResult
	if err := json.Unmarshal([]byte(text), &r); err != nil {
		t.Fatalf("not json: %v\n%s", err, text)
	}
	if r.TotalRows != 0 || len(r.Rows) != 0 || !strings.Contains(r.Note, "nothing matched the filter") {
		t.Errorf("empty json = %+v", r)
	}
}

// TestMCPFilterOnlyACoarserViewHas names the view to call instead.
func TestMCPFilterOnlyACoarserViewHas(t *testing.T) {
	t.Parallel()
	s := newTestMCP(setupCashflowGold(t), false)
	_, err := callTool(t, s, "holdings", map[string]any{"view": "positions", "tax_wrapper": "roth"})
	if err == nil || !strings.Contains(err.Error(), "call view=accounts") {
		t.Errorf("err = %v", err)
	}
}

// TestMCPPrivacyHidesConfigErrors: a config that fails validation quotes
// itself, and the config names accounts; the privacy endpoint says only
// that it failed.
func TestMCPPrivacyHidesConfigErrors(t *testing.T) {
	t.Parallel()
	cfg := webTestCfg(t, `{"gold_db": "/tmp/g.db", "default_currency": "USD",
		"silver_sources": [{"id": "bank", "kind": "chase", "path": "/tmp/bank.db"}],
		"portfolio_overrides": {"bank": {"PF0012345678": {}}}}`)
	_, full := callTool(t, newTestMCP(cfg, false), "holdings", map[string]any{})
	_, priv := callTool(t, newTestMCP(cfg, true), "holdings", map[string]any{})
	if full == nil || priv == nil || !strings.Contains(full.Error(), "PF0012345678") ||
		strings.Contains(priv.Error(), "PF0012345678") {
		t.Errorf("full: %v\nprivacy: %v", full, priv)
	}
}

func TestLoopbackAddr(t *testing.T) {
	t.Parallel()
	for addr, want := range map[string]bool{
		"127.0.0.1:3300": true, "[::1]:3300": true, "localhost:3300": true,
		":3300": false, "0.0.0.0:3300": false, "192.168.1.5:3300": false, "3300": false,
	} {
		if got := loopbackAddr(addr); got != want {
			t.Errorf("loopbackAddr(%q) = %v, want %v", addr, got, want)
		}
	}
}

// TestMCPServeCharsRefusals: --chars below 1 is refused, from the flag
// or from WEALTHDB_MCP_CHARS, and an env value that is no integer is
// ignored. Every case stops before it serves: the ones that pass the
// check fail on a spill directory that cannot be made.
func TestMCPServeCharsRefusals(t *testing.T) {
	dir := t.TempDir()
	cfg := filepath.Join(dir, "wealthdb.cfg")
	body := `{"gold_db": "` + filepath.Join(dir, "none.db") + `", "default_currency": "USD", "silver_sources": []}`
	if err := os.WriteFile(cfg, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(dir, "file")
	if err := os.WriteFile(file, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	const refused = "mcp-serve: --chars must be 1 or more"
	for _, c := range []struct {
		env  string
		args []string
		want string
	}{
		{"", []string{"--chars", "0"}, refused},
		{"", []string{"--chars", "-5"}, refused},
		{"0", nil, refused},
		{"-1", nil, refused},
		{"500", []string{"--chars", "0"}, refused},
		{"0", []string{"--chars", "500"}, "spill directory"},
		{"many", nil, "spill directory"},
	} {
		t.Setenv("WEALTHDB_MCP_CHARS", c.env)
		args := append([]string{"--stdio", "--temp-dir", filepath.Join(file, "spill")}, c.args...)
		var stderr strings.Builder
		err := cmdMCPServe(context.Background(), globalFlags{ConfigPath: cfg}, args, nil, nil, &stderr)
		if err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("WEALTHDB_MCP_CHARS=%q %v: %v, want %q", c.env, c.args, err, c.want)
		}
	}
}

// TestDescribeNamesEveryTopic: the describe tool's description and its
// topic parameter name every topic it serves.
func TestDescribeNamesEveryTopic(t *testing.T) {
	t.Parallel()
	for _, tool := range newTestMCP("", false).tools() {
		if tool.name != "describe" {
			continue
		}
		for _, topic := range describeTopics {
			if !strings.Contains(tool.description, topic) || !strings.Contains(tool.params[0].doc, topic) {
				t.Errorf("describe does not name topic %s:\n%s\n%s", topic, tool.description, tool.params[0].doc)
			}
		}
		return
	}
	t.Fatal("no describe tool")
}

// TestMCPReturnsBenchmarkRefusals: a benchmark off the global view is
// refused by the parameter's name, and an unknown one with the names
// gold holds.
func TestMCPReturnsBenchmarkRefusals(t *testing.T) {
	t.Parallel()
	cs := connect(t, newTestMCP(setupBenchmarkGold(t), false), time.Now())
	refusals(t, cs, "returns", []struct {
		args map[string]any
		want string
	}{
		{map[string]any{"view": "sources", "benchmark": "Test mix"}, "returns: benchmark belongs to the global view"},
		{map[string]any{"benchmark": "Nope"}, `no benchmark named "Nope" (the names are Test mix)`},
	})
}

// TestMCPProjectionTotalLine: a projection ends with a total and an
// average row of its own, and the total line of a filtered one sums the
// periods alone.
func TestMCPProjectionTotalLine(t *testing.T) {
	t.Parallel()
	s := onFixtureToday(newTestMCP(setupYieldGold(t), false))
	for _, c := range []struct{ tool, column string }{{"income", "expected_USD"}, {"cashflow", "investment_income_USD"}} {
		text, err := callTool(t, s, c.tool, map[string]any{"view": "projection", "format": "json", "columns": "all",
			"filter": []any{"period is not empty"}})
		if err != nil {
			t.Fatalf("%s: %v", c.tool, err)
		}
		var res jsonResult
		if err := json.Unmarshal([]byte(text), &res); err != nil {
			t.Fatalf("%s: %v\n%s", c.tool, err, text)
		}
		var own float64
		for _, r := range res.Rows {
			if r["period"] == projectionTotalRow {
				own, _ = strconv.ParseFloat(r[c.column], 64)
			}
		}
		line, _ := strconv.ParseFloat(res.Totals[c.column], 64)
		// Each row rounds to cents, so the sum may differ from the total
		// row by a cent a period.
		if own == 0 || math.Abs(line-own) > 0.01*float64(len(res.Rows)) {
			t.Errorf("%s: the total line states %s %v, the total row %v", c.tool, c.column, res.Totals[c.column], own)
		}
		table, err := callTool(t, s, c.tool, map[string]any{"view": "projection", "filter": []any{"period is not empty"}})
		if want := fmt.Sprintf("total of %d rows: ", len(res.Rows)-2); err != nil || !strings.Contains(table, want) {
			t.Errorf("%s: no %q: %v\n%s", c.tool, want, err, table)
		}
	}
}

// lockedBuffer is a log sink the server's goroutines write and a test
// reads.
type lockedBuffer struct {
	mu sync.Mutex
	b  strings.Builder
}

func (l *lockedBuffer) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.Write(p)
}

func (l *lockedBuffer) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.String()
}

// TestMCPLogKeepsArgumentsAtDebug: a refusal quotes what the call sent,
// so the log names it at debug level only; a failure of the database is
// logged whole.
func TestMCPLogKeepsArgumentsAtDebug(t *testing.T) {
	t.Parallel()
	cfg := setupSpendingGold(t)
	logged := func(level slog.Level, cfg, tool string, args map[string]any) string {
		t.Helper()
		var log lockedBuffer
		s := newTestMCP(cfg, false)
		s.log = slog.New(slog.NewTextHandler(&log, &slog.HandlerOptions{Level: level}))
		res, err := connect(t, s, time.Now()).CallTool(context.Background(), &mcp.CallToolParams{Name: tool, Arguments: args})
		if err != nil || !res.IsError {
			t.Fatalf("%s %v: want a tool error: %v %s", tool, args, err, resultText(res))
		}
		return log.String()
	}
	for _, args := range []map[string]any{
		{"view": "transactions", "filter": []any{"merchant => Example Bakery"}},
		{"view": "transactions", "filter": map[string]any{"merchant": "Example Bakery"}},
		{"view": "transactions", "source": "Example Bakery", "nosuch": 1},
	} {
		info := logged(slog.LevelInfo, cfg, "spending", args)
		if strings.Contains(info, "Bakery") || !strings.Contains(info, `msg="call failed"`) || !strings.Contains(info, callRefused) {
			t.Errorf("%v at info:\n%s", args, info)
		}
		if debug := logged(slog.LevelDebug, cfg, "spending", args); !strings.Contains(debug, "Bakery") {
			t.Errorf("%v at debug:\n%s", args, debug)
		}
	}
	dir := t.TempDir()
	none := filepath.Join(dir, "wealthdb.cfg")
	body := `{"gold_db": "` + filepath.Join(dir, "none.db") + `", "default_currency": "USD", "silver_sources": []}`
	if err := os.WriteFile(none, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	if info := logged(slog.LevelInfo, none, "spending", map[string]any{}); !strings.Contains(info, "there is no database yet") {
		t.Errorf("a missing database at info:\n%s", info)
	}
}

// TestMCPStatusForOneSource: status with a source answers one detail
// block, verbose with every counter status -v prints, and refuses the
// parameters a block cannot honor.
func TestMCPStatusForOneSource(t *testing.T) {
	t.Parallel()
	// The fixture's config with its source in it, which status reads.
	goldPath := goldPathFromCfg(setupReturnsGold(t))
	cfg := filepath.Join(filepath.Dir(goldPath), "status.cfg")
	body := fmt.Sprintf(`{"gold_db": %q, "default_currency": "USD", "silver_sources": [{"id": "schwab", "kind": "schwab", "path": %q}]}`,
		goldPath, filepath.Join(filepath.Dir(goldPath), "schwab.db"))
	if err := os.WriteFile(cfg, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	s := newTestMCP(cfg, false)
	text, err := callTool(t, s, "status", map[string]any{"source": "schwab", "verbose": true})
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"status schwab", "| cashflow_excluded_by_kind |", "| cashflow_no_tax_wrapper |",
		"| cashflow_no_far_account |"} {
		if !strings.Contains(text, want) {
			t.Errorf("the detail lacks %q:\n%s", want, text)
		}
	}
	for name, value := range map[string]any{"format": "json", "columns": "kind", "filter": "kind = schwab", "sort": "kind",
		"limit": 5, "search": "schwab", "from": "2026", "currency": "CHF", "marks": false} {
		args := map[string]any{"source": "schwab", name: value}
		_, err := callTool(t, s, "status", args)
		if want := "status: with source, the answer is one detail block; it takes no " + name; err == nil || err.Error() != want {
			t.Errorf("%v: %v, want %s", args, err, want)
		}
	}
}

// TestCashFilterNamesWithCash: positions lists the cash balances only
// with with_cash. The named filter for the cash class alone turns it on;
// a condition, or a list that names cash, says what would.
func TestCashFilterNamesWithCash(t *testing.T) {
	t.Parallel()
	cfg := setupReturnsGold(t)
	s := newTestMCP(cfg, false)
	const note = "cash balances are listed with with_cash=true"
	for _, c := range []struct {
		args map[string]any
		want bool
	}{
		{map[string]any{"filter": []any{"asset_class = cash"}}, true},
		{map[string]any{"filter": []any{"asset_class in cash, public_equity"}}, true},
		{map[string]any{"asset_class": "cash, public_equity"}, true},
		{map[string]any{"asset_class": "cash"}, false},
		{map[string]any{"filter": []any{"asset_class = cash"}, "with_cash": true}, false},
		{map[string]any{"filter": []any{"asset_class != cash"}}, false},
		{map[string]any{"filter": []any{"asset_class = public_equity"}}, false},
	} {
		c.args["view"] = "positions"
		text, err := callTool(t, s, "holdings", c.args)
		if err != nil {
			t.Fatalf("%v: %v", c.args, err)
		}
		if head, _, _ := strings.Cut(text, "\n"); strings.Contains(head, note) != c.want {
			t.Errorf("%v: header %q", c.args, head)
		}
	}
	const line = "cash balances are listed with --with-cash\n"
	out, se, code := runToday(t, "-c", cfg, "holdings", "positions", "-F", "asset_class = cash")
	if code != 0 || !strings.HasSuffix(out, line) {
		t.Errorf("exit %d (%s):\n%s", code, se, out)
	}
	out, se, code = runToday(t, "-c", cfg, "holdings", "positions", "-F", "asset_class = cash", "--with-cash")
	if code != 0 || strings.Contains(out, line) {
		t.Errorf("with cash: exit %d (%s):\n%s", code, se, out)
	}
}

// TestOwnCurrencyViewsRefuseACurrency: a view whose amounts are in their
// own currencies takes no output currency, and both front ends give the
// view's reason.
func TestOwnCurrencyViewsRefuseACurrency(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		setup      func(*testing.T) string
		tool, view string
		why        string
	}{
		{setupCashflowGold, "cashflow", "coverage", " — each account is measured against its own balances, in its own currency"},
		{setupReturnsGold, "returns", "stated", " — the periods and the currency are the document's"},
	} {
		cfg := c.setup(t)
		_, se, code := runToday(t, "-c", cfg, c.tool, c.view, "--currency", "CHF")
		if want := c.tool + ": " + c.view + " takes no -x" + c.why; code != 2 || !strings.Contains(se, want) {
			t.Errorf("CLI: exit %d, want %q: %s", code, want, se)
		}
		_, err := callTool(t, newTestMCP(cfg, false), c.tool, map[string]any{"view": c.view, "currency": "CHF"})
		if want := c.tool + ": " + c.view + " takes no currency" + c.why; err == nil || err.Error() != want {
			t.Errorf("MCP: %v, want %q", err, want)
		}
	}
}
