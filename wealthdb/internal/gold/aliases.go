package gold

import (
	"context"
	"database/sql"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
)

// SyncHoldingAliases makes holding_aliases hold exactly the config's
// aliases (config `holding_aliases`): the table is replaced whole, so an
// alias taken out of the config leaves on the next load. Returns how
// many were stamped.
func SyncHoldingAliases(ctx context.Context, db *sql.DB, aliases []canonical.HoldingAlias) (int, error) {
	return replaceConfigTables(ctx, db, "SyncHoldingAliases", []string{"holding_aliases"},
		func(_ *sql.Tx, insert func(q string, args ...any) error) (int, error) {
			for _, a := range aliases {
				if err := insert(`
INSERT INTO holding_aliases (silver_source_id, account_external_id, from_key, to_key) VALUES (?, ?, ?, ?)`,
					a.SilverSourceID, a.AccountExternalID, a.FromKey, a.ToKey); err != nil {
					return 0, err
				}
			}
			return len(aliases), nil
		})
}
