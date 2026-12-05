package loader

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"slices"
	"time"
)

// Reload is one adapter change that the rows already in gold do not
// follow by themselves. A load writes only what silver has added since
// its watermark (the upsert guard), so a row an older adapter wrote
// keeps what that adapter made of it until the source is reset.
//
// A source of one of Kinds that was registered before Since loads
// afresh once, at its next load (SourceSpec.Fresh). The reset registers
// the source again, so the reload is due only once. The date stands in
// for the binary that wrote the rows: a source that an older binary
// registered on or after Since is not reloaded. `wealthdb reload`
// reloads such a source.
type Reload struct {
	Kinds []string // adapter kinds, as a source's `kind` names them
	Since string   // the change's date, YYYY-MM-DD (UTC)
	Why   string   // one line that the load prints
}

// Reloads lists the adapter changes that need their sources loaded
// afresh. An entry replaces a `wealthdb reload <id>` step in the
// release notes: add one with an adapter change that rows already in
// gold must follow.
var Reloads []Reload

// ReloadDue returns why spec's source loads afresh at this load, or ""
// when it need not: it has no rows yet, or it was registered on or
// after the date of every change Reloads names for its kind.
func (l *Loader) ReloadDue(ctx context.Context, spec SourceSpec) (string, error) {
	if !slices.ContainsFunc(Reloads, func(r Reload) bool { return slices.Contains(r.Kinds, spec.Kind) }) {
		return "", nil
	}
	var first int64
	err := l.gold.QueryRowContext(ctx,
		`SELECT first_loaded_at FROM silver_sources WHERE silver_source_id = ?`,
		spec.ID).Scan(&first)
	if errors.Is(err, sql.ErrNoRows) {
		return "", nil
	}
	if err != nil {
		return "", fmt.Errorf("ReloadDue(%s): %w", spec.ID, err)
	}
	for _, r := range Reloads {
		if !slices.Contains(r.Kinds, spec.Kind) {
			continue
		}
		since, err := time.Parse(time.DateOnly, r.Since)
		if err != nil {
			return "", fmt.Errorf("loader.Reloads: %q: %w", r.Since, err)
		}
		if first < since.Unix() {
			return r.Why, nil
		}
	}
	return "", nil
}
