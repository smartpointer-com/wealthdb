// Package refdata projects the refdata collector's silver — fund
// compositions, attributes, counterparties, rate sensitivities and
// characteristics, security identities, facts and reported figures, and
// the distributions of funds and securities, as the providers served
// them — into canonical reference records
// (canonical/refdata.go). See collectors/refdata/ for the silver schema
// and docs/adapters/refdata.md for the mapping.
//
// refdata is a reference source like fred: it emits no accounts,
// positions or transactions, so nothing of it reaches the returns engine.
// Its records are dated facts: a composition by the day it describes, a
// company's figure by the last day of its period, a security fact by the
// day it was looked up, a distribution by the day its source stated it.
//
// The change clock is the silver load of a run (status.go), and the
// window is not the whole history: it spans the as-of days the runs
// loaded since the watermark wrote, so a composition for an old day that
// arrives late loads like any other and the rest of gold stays as it
// was.
package refdata

import (
	"context"
	"database/sql"
	"fmt"
	"path/filepath"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

const kindName = "refdata"

// collectors are the collectors whose silver the kind reads
// (silver.Collector).
var collectors = []silver.Collector{
	{
		Name:    "refdata",
		Display: "Fund reference data",
		Group:   silver.GroupMarketData,
		Covers:  "what each fund holds, for the exposure report",
		Files:   []string{"refdata.db"},
		Public:  true,
	},
}

// init registers the kind (silver.Source).
func init() {
	silver.Register(silver.Source{
		Kind:       kindName,
		Open:       (&Adapter{}).Open,
		Collectors: collectors,
	})
}

type Adapter struct{}

func (*Adapter) Open(ctx context.Context, spec silver.OpenSpec) (silver.Connection, error) {
	db, err := silver.OpenReadOnlySQLite(spec.Path, "refdata silver")
	if err != nil {
		return nil, err
	}
	schema, note, err := silver.ProbeReferenceSchema(ctx, db, filepath.Base(spec.Path))
	if err != nil {
		db.Close()
		return nil, fmt.Errorf("refdata silver: %w", err)
	}
	c := &Connection{db: db, schema: schema}
	c.Note(note)
	return c, nil
}

// Connection reads one refdata silver. schema says which parts of the
// later silver migrations it holds (silver.ReferenceSchema): a silver last
// loaded before a migration lacks its parts and reads as stating none of
// their records, and the load advises its collector's load.
type Connection struct {
	db     *sql.DB
	schema silver.ReferenceSchema
	silver.Advice
}

func (c *Connection) Close() error { return silver.CloseDB(&c.db) }

// Snapshots emits the reference records whose as_of lies in the window,
// each kind over its own span (ChangeWindow).
func (c *Connection) Snapshots(ctx context.Context, w canonical.Window) (silver.SnapshotStream, error) {
	return c.schema.Stream(ctx, c.db, w)
}

// Transactions: refdata has no event-grain facts.
func (c *Connection) Transactions(_ context.Context, _ canonical.Window) (silver.TransactionStream, error) {
	return silver.NewTransactionStream(canonical.TransactionBatch{}), nil
}
