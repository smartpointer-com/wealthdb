package gold

import (
	"maps"
	"slices"
	"strings"
	"testing"
)

// A gold that holds the British spellings, migrated, holds the American
// ones: the reorganization action and the securitized sector, in a
// canonical value and in a market's segment. A source's own label stays
// as stated, and every other value stays too.
func TestStoredValuesTakeTheAmericanSpelling(t *testing.T) {
	t.Parallel()
	ms, err := migrations()
	if err != nil {
		t.Fatal(err)
	}
	i := slices.IndexFunc(ms, func(m migration) bool { return strings.HasSuffix(m.name, "_american_spelling.sql") })
	if i < 1 {
		t.Fatal("no spelling migration above another")
	}
	db, ctx := openAtVersion(t, ms[i-1].version)
	seedResolutionFixture(t, db, ctx)
	mustExec(t, db, `INSERT INTO transactions (silver_source_id, transaction_external_id, occurred_at,
	        account_external_id, kind, currency, net_amount, description, action) VALUES
	    ('cf', 'T-REORG', 1728000, 'CASH', 'corporate_action', 'USD', 0, 'merger', 'reorganisation'),
	    ('cf', 'T-ROC',   1728000, 'CASH', 'corporate_action', 'USD', 0, 'roc', 'return_of_capital');
	    INSERT INTO exposure_labels (provider, field, label, value) VALUES
	    ('', 'sector', 'securitised', 'securitised'), ('', 'sector', 'mbs', 'securitised'),
	    ('', 'sector', 'utilities', 'utilities');
	    INSERT INTO yield_conventions (market, frequency, day_count, origin) VALUES
	    ('USD:securitised', 12, '30/360', 'config')`)
	if err := applyMigration(ctx, db, ms[i]); err != nil {
		t.Fatalf("apply %s: %v", ms[i].name, err)
	}
	actions := scanPairs(t, db, `SELECT transaction_external_id, action FROM transactions
	    WHERE transaction_external_id IN ('T-REORG', 'T-ROC')`)
	if want := map[string]string{"T-REORG": "reorganization", "T-ROC": "return_of_capital"}; !maps.Equal(actions, want) {
		t.Errorf("actions = %v, want %v", actions, want)
	}
	labels := scanPairs(t, db, `SELECT label, value FROM exposure_labels`)
	if want := map[string]string{"securitised": "securitized", "mbs": "securitized", "utilities": "utilities"}; !maps.Equal(labels, want) {
		t.Errorf("labels = %v, want %v", labels, want)
	}
	markets := scanPairs(t, db, `SELECT market, origin FROM yield_conventions WHERE market LIKE 'USD:securiti%'`)
	if want := map[string]string{"USD:securitized": "config"}; !maps.Equal(markets, want) {
		t.Errorf("markets = %v, want %v", markets, want)
	}
}
