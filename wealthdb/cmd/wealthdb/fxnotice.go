package main

import (
	"context"
	"database/sql"
	"fmt"
	"io"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/config"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/gold"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/wizard"
)

// collectsWith says a source of cfg has a feed that the collector named
// collector writes.
func collectsWith(cfg *config.Config, collector string) bool {
	for i := range cfg.SilverSources {
		for _, f := range cfg.SilverSources[i].Feeds() {
			if f.Collector == collector {
				return true
			}
		}
	}
	return false
}

// unconvertibleMoney are the currencies gold holds amounts in that no
// exchange rate connects to target: gold.Unconvertible, less every code
// that is no currency in use (canonical.IsCurrency). That set is wider
// than the one a source of exchange rates converts, so a balance in a
// currency no such source covers is named too. A token with no price is
// another condition, and the notice does not name it. A target that is
// no currency gives none either.
func unconvertibleMoney(ctx context.Context, db *sql.DB, target string) ([]string, error) {
	if !canonical.IsCurrency(target) {
		return nil, nil
	}
	all, err := gold.Unconvertible(ctx, db, target)
	if err != nil {
		return nil, err
	}
	var out []string
	for _, c := range all {
		if canonical.IsCurrency(c) {
			out = append(out, c)
		}
	}
	return out, nil
}

// fxNotice says that gold holds amounts in the currencies missing with
// no exchange rate to target (unconvertibleMoney), so every figure in
// target leaves them out, and names the ways out: a report in a currency
// of the amounts and, while cfg names no feed of the collector the setup
// adds for exchange rates (wizard.FXSource), the setup command of the
// config at configPath (setupCommand), which adds it. Empty for no
// missing currency. Every command that says this builds the sentence
// here, and puts its own prefix before it.
func fxNotice(cfg *config.Config, configPath string, missing []string, target string) string {
	if len(missing) == 0 {
		return ""
	}
	from := andList(missing)
	report := "in " + missing[0]
	if len(missing) > 1 {
		report = "in one of them, such as " + missing[0]
	}
	report += " with -x " + missing[0]
	next := "Report " + report
	if fx, ok := wizard.FXSource(); !ok || !collectsWith(cfg, fx.Name) {
		add := "Add exchange rates with '" + setupCommand(configPath) + " banks'"
		if ok {
			add += " (" + fx.Display + ")"
		}
		next = add + ", or report " + report
	}
	return fmt.Sprintf("no exchange rate from %s to %s: amounts in %s are missing from every figure in %s. %s.",
		from, target, from, target, next)
}

// warnUnconvertible writes fxNotice for gold, cfg and target to w as a
// line that starts with prefix, when gold holds a currency that does not
// convert. A check that fails says nothing: the command it
// rides on reports what is wrong with the database.
func warnUnconvertible(ctx context.Context, db *sql.DB, cfg *config.Config, configPath, target, prefix string, w io.Writer) {
	missing, err := unconvertibleMoney(ctx, db, target)
	if err != nil {
		return
	}
	if notice := fxNotice(cfg, configPath, missing, target); notice != "" {
		fmt.Fprintf(w, "%s: %s\n", prefix, notice)
	}
}

// openGoldForReport is openGoldForRead for a report in the output
// currency: once gold is open, it says on stderr which currencies gold
// holds amounts in that do not convert to that currency. A report opens
// gold once, so the line is said once.
func openGoldForReport(ctx context.Context, g globalFlags, cfg *config.Config, currency string, stderr io.Writer) (*sql.DB, error) {
	db, err := openGoldForRead(g, cfg)
	if err == nil {
		warnUnconvertible(ctx, db, cfg, g.ConfigPath, currency, "wealthdb", stderr)
	}
	return db, err
}

// unconvertibleNote is the same fact for the header of an MCP result,
// in the words of a call: the currency parameter in place of -x, and no
// command, which the model cannot run.
func unconvertibleNote(missing []string, target string) string {
	if len(missing) == 0 {
		return ""
	}
	from := andList(missing)
	shows := "currency=" + missing[0] + " shows them"
	if len(missing) > 1 {
		shows = "a call in one of them, such as currency=" + missing[0] + ", shows its amounts"
	}
	return fmt.Sprintf("no exchange rate from %s to %s: amounts in %s are missing from every figure in %s (%s)",
		from, target, from, target, shows)
}
