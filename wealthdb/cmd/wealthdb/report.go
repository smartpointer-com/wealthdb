package main

import (
	"context"
	"database/sql"
	"fmt"
	"io"
	"maps"
	"strings"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/config"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/errs"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/gold"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/lots"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/output"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/yield"
)

// report is one runnable view of a report family: its full column
// registry, its default column set, and how to fetch its rows. It is
// the seam the two front-ends share. The CLI picks columns with -C
// and writes the format it was asked for. The MCP server reads every
// column to filter and sort, then renders the page it returns. Both
// take their cells from rowsToTable, so they print the same strings
// for the same rows by construction.
type report struct {
	columns  []reportColumn
	defaults []string
	// pick resolves a -C / --columns expression to indices into
	// columns, with resolveColumns' grammar and error messages.
	pick func(expr string) ([]int, error)
	// fetch runs the report against an open gold database.
	fetch func(ctx context.Context, db *sql.DB) (reportRows, error)
}

// reportColumn is a registry column with its row type erased: what a
// front-end needs to choose, filter, sort and label it.
type reportColumn struct {
	name    string
	header  string
	kind    ColumnKind
	unit    MoneyUnit
	twin    string
	balance bool
	privacy PrivacyClass
}

// reportRows are a fetched report's rows, held in their typed form so
// that any slice of rows and columns renders through rowsToTable.
type reportRows struct {
	// table renders the rows at idx (every row, in order, when idx
	// is nil) through the columns at cols, in the given privacy mode
	// and format, naming typed values from names (rowsToTable).
	table func(idx, cols []int, privacy bool, format output.Format, names *pseudonyms) output.Table
}

// request is what a report runner needs: the view, the window or
// as-of instant, the output currency, and the options of the families
// that have them. A family reads the fields it uses and ignores the
// rest. Values are already validated; period, level and the returns
// options use the CLI's vocabulary.
type request struct {
	view     string
	currency string
	// from and to bound a window, inclusive, in epoch seconds; from 0
	// is an open start. asOf is the as-of instant of holdings, exposure
	// and yield. On a trailing-year window it is the last second of
	// today, which income's forward views and spending's in_progress
	// tag read.
	from, to int64
	asOf     int64

	period    string // spending, income, cashflow, returns
	level     string // spending, income, cashflow
	investing string // cashflow
	lookback  int    // cashflow projection: the look-back's months

	method, annualize, inception string // returns
	netting                      bool   // returns
	benchmark                    string // returns global, exposure: the benchmark beside the rows
	configPath                   string // the run's config, which the commands a message names carry

	withCash     bool              // holdings positions
	country      string            // exposure: risk | domicile
	converted    bool              // yield: one row per entity in the output currency
	vsLastYear   bool              // spending categories: each row beside the year before
	assumptions  yield.Assumptions // income's forward views: rate path, maturing rule, shift
	series       []seriesPoint     // exposure and yield --period: the instants of a series
	newestFirst  bool              // transactions, gains realized
	allDocuments bool              // gains realized: every copy of a sale, not the primary set
	missing      lots.MissingBasis // gains, holdings positions: how a missing cost basis counts
	categories   typedCategories   // the account_category values -p prints as pseudonyms

	verbose          bool   // status: the counts of the rows nothing classified
	latestOnly       bool   // snapshots: each source's latest snapshot alone
	categorizeFamily string // categorizations: the family a call names, "" for both
}

// newReport wraps a typed registry and fetch function as a report.
func newReport[T any](registry []columnSpec[T], defaults []string, fetch func(context.Context, *sql.DB) ([]T, error)) *report {
	cols := make([]reportColumn, len(registry))
	index := make(map[string]int, len(registry))
	for i, c := range registry {
		cols[i] = reportColumn{name: c.Name, header: c.header(), kind: c.Kind, unit: c.Unit, twin: c.Twin, balance: c.Balance,
			privacy: c.class()}
		index[c.Name] = i
	}
	return &report{
		columns:  cols,
		defaults: defaults,
		pick: func(expr string) ([]int, error) {
			picked, err := resolveColumns(expr, defaults, registry)
			if err != nil {
				return nil, err
			}
			out := make([]int, len(picked))
			for i, c := range picked {
				out[i] = index[c.Name]
			}
			return out, nil
		},
		fetch: func(ctx context.Context, db *sql.DB) (reportRows, error) {
			rows, err := fetch(ctx, db)
			if err != nil {
				return reportRows{}, err
			}
			return reportRows{table: func(idx, colIdx []int, privacy bool, format output.Format, names *pseudonyms) output.Table {
				sel := rows
				if idx != nil {
					sel = make([]T, len(idx))
					for i, j := range idx {
						sel[i] = rows[j]
					}
				}
				specs := make([]columnSpec[T], len(colIdx))
				for i, c := range colIdx {
					specs[i] = registry[c]
				}
				return rowsToTable(sel, specs, privacy, format, names)
			}}, nil
		},
	}
}

// withLoads is rep with loads run, in order, before its rows are
// fetched: what the registry reads of gold (sourceKinds,
// accountNicknames) answers before any row renders. They run once per
// fetch, however many points a series takes.
func withLoads(rep *report, loads ...func(context.Context, *sql.DB) error) *report {
	fetch := rep.fetch
	rep.fetch = func(ctx context.Context, db *sql.DB) (reportRows, error) {
		for _, load := range loads {
			if err := load(ctx, db); err != nil {
				return reportRows{}, err
			}
		}
		return fetch(ctx, db)
	}
	return rep
}

// sourceKinds is how a registry reads a source's kind, which only gold
// knows: what -p shows of a name a person may have typed depends on it
// (typedAccountLabel, typedAccountID, typedHolding). kindOf answers from
// what load reads, which the report runs before any row renders
// (withLoads).
func sourceKinds() (kindOf func(string) string, load func(context.Context, *sql.DB) error) {
	kinds := map[string]string{}
	return func(id string) string { return kinds[id] },
		func(ctx context.Context, db *sql.DB) error {
			sk, err := gold.SourceKinds(ctx, db)
			maps.Copy(kinds, sk)
			return err
		}
}

// accountNicknames are the accounts' nicknames, by source and account
// id, which only gold knows: what -p shows of an account label that may
// be one depends on them. The report runs load before any row renders
// (withLoads).
type accountNicknames map[string]map[string]string

// load reads every nickname gold holds.
func (n accountNicknames) load(ctx context.Context, db *sql.DB) error {
	rows, err := db.QueryContext(ctx,
		`SELECT silver_source_id, account_external_id, nickname FROM accounts WHERE nickname <> ''`)
	if err != nil {
		return fmt.Errorf("account nicknames: %w", err)
	}
	defer rows.Close()
	for rows.Next() {
		var source, id, nickname string
		if err := rows.Scan(&source, &id, &nickname); err != nil {
			return fmt.Errorf("account nicknames: %w", err)
		}
		if n[source] == nil {
			n[source] = map[string]string{}
		}
		n[source][id] = nickname
	}
	return rows.Err()
}

// of is an account's nickname, nil where it has none.
func (n accountNicknames) of(source, id string) *string {
	if nickname, ok := n[source][id]; ok {
		return &nickname
	}
	return nil
}

// allColumns is every index of a report's registry, in order.
func (r *report) allColumns() []int {
	out := make([]int, len(r.columns))
	for i := range out {
		out[i] = i
	}
	return out
}

// reportOutput is how the CLI writes one report: the -C expression,
// the format, -p, and the -F conditions (nil for none). prefix names
// the command in a column error ("spending: unknown column …").
type reportOutput struct {
	cols    string
	prefix  string
	privacy bool
	format  output.Format
	filter  *cliFilter
}

// cliFilter is a command's -F conditions and what they bind to: the
// report tool's family, view and options, so a generic word names the
// column it names on the server, and a column the view lacks names the
// views that print it.
type cliFilter struct {
	conds []string
	fam   *family
	req   request
	cfg   *config.Config
	now   time.Time
}

// view is the name of the view the conditions bind to: "" for a tool of
// one shape, whose request may name a view no command spells (status
// --marks).
func (f *cliFilter) view() string { return f.fam.view(f.req.view).name }

// label names the command in a condition's message: "wealthdb yield
// positions", "wealthdb status".
func (f *cliFilter) label() string {
	return strings.TrimSpace("wealthdb " + f.fam.name + " " + f.view())
}

// bind reads the conditions against rep, as the server reads its filter
// parameter.
func (f *cliFilter) bind(rep *report, privacy bool) ([]condition, error) {
	front := filterFront{prefix: f.label() + ":", cli: true}
	target := filterTarget{view: f.view(), lookup: f.fam.lookup(rep, f.req), privacy: privacy, now: f.now, front: front,
		elsewhere: func(col string) string { return columnElsewhere(f.cfg, f.fam.name, f.view(), col, true) }}
	raws, bad := parseConditions(f.conds, front)
	conds, err := target.bind(raws, bad)
	if err != nil {
		return nil, errs.Newf(errs.ExitUsage, "%s", err.Error())
	}
	return conds, nil
}

// writeReport is the CLI's tail for a report: resolve -C and -F before
// the database is touched, so a typo fails fast, then fetch and write.
// open is the caller's gold open, deferred until the columns and the
// conditions are known to be good. The conditions read the printed
// cells, privacy applied, as the server's do: the table then ends with
// a line of the matching rows and the conditions, csv and json carry
// the matching rows alone.
func writeReport(ctx context.Context, rep *report, out reportOutput, open func() (*sql.DB, error), w io.Writer) error {
	cols, err := rep.pick(out.cols)
	if err != nil {
		return errs.Newf(errs.ExitUsage, "%s: %s", out.prefix, err.Error())
	}
	var conds []condition
	if out.filter != nil {
		if conds, err = out.filter.bind(rep, out.privacy); err != nil {
			return err
		}
	}
	db, err := open()
	if err != nil {
		return err
	}
	defer db.Close()
	rows, err := rep.fetch(ctx, db)
	if err != nil {
		return err
	}
	if out.filter == nil {
		// Under -p the pseudonyms number as a filtered run's do
		// (numberedCells).
		var names *pseudonyms
		if out.privacy {
			_, names = numberedCells(rep, rows)
		}
		return writeFormatted(w, out.format, rows.table(nil, cols, out.privacy, out.format, names))
	}
	// The conditions read the cells as printed.
	rs := newResultSet(rep, rows, out.privacy)
	all := rs.filter(nil, "")
	idx, _ := keepRows(rs.cells, all, conds)
	if err := writeFormatted(w, out.format, rows.table(idx, cols, out.privacy, out.format, rs.names)); err != nil {
		return err
	}
	if out.format == output.FormatTable {
		line := fmt.Sprintf("%s of %s %s match: %s", thousands(len(idx)), thousands(len(all)), plural(len(all), "row", "rows"),
			strings.Join(canonicalForms(conds), " · "))
		if len(idx) == 0 && len(all) > 0 {
			line = "0 rows match: " + emptiedNote(rs.cells, all, conds)
		}
		if cashLeftOut(out.filter.fam, out.filter.req, conds, rowFilter{}) {
			line += "\ncash balances are listed with --with-cash"
		}
		_, err = fmt.Fprintln(w, line)
	}
	return err
}
