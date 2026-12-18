package ubs

import (
	"testing"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver/silvertest"
)

// A named mandate lends its safekeeping account's style to the cash and
// overlay accounts of its portfolio at every batch from its safekeeping
// row on, a batch that carries no safekeeping row included: PSN writes a
// master row only when it changed. A residual safekeeping account, one
// that names no mandate, lends nothing.
func TestAMandateStyleReachesEveryAccountOfItsPortfolio(t *testing.T) {
	path, db := newFixtureSilver(t)
	silvertest.Exec(t, db, `
INSERT INTO safekeeping_accounts(snapshot_at, relationship_id, account_external_id, portfolio_external_id, payload) VALUES
    (100, 'SFTPCHxx', 'SAFE1', 'P1', '{"AcctSubTypeDesc":"managed securities account","AcctDesc":"STRATEGY ALPHA"}'),
    (100, 'SFTPCHxx', 'SAFE2', 'P2', '{"AcctSubTypeDesc":"securities account with advisory agreement"}');
INSERT INTO cash_accounts(snapshot_at, relationship_id, account_external_id, portfolio_external_id, payload) VALUES
    (100, 'SFTPCHxx', 'CASH2', 'P2', '{"AcctCcyIsoCd":"CHF"}'),
    (200, 'SFTPCHxx', 'CASH1', 'P1', '{"AcctCcyIsoCd":"CHF"}');
INSERT INTO forward_contracts(snapshot_at, relationship_id, contract_external_id, payload) VALUES
    (200, 'SFTPCHxx', 'FWD-1', '{"PrtflId":"P1","MrktValueAmt":10.00,"MrktValueCcyIsoCd":"CHF"}');`)

	style := map[string]string{}
	for _, b := range silvertest.Snapshots(t, openAdapter(t, path), canonical.Window{Start: 0, End: 1000, HasChanges: true}) {
		for _, a := range b.Accounts {
			s := "none"
			if a.ManagementStyle != nil {
				s = string(*a.ManagementStyle)
			}
			style[a.AccountExternalID] = s
		}
	}
	want := map[string]string{
		"SAFE1":      string(canonical.ManagementStyleDiscretionary),
		"CASH1":      string(canonical.ManagementStyleDiscretionary),
		"P1:overlay": string(canonical.ManagementStyleDiscretionary),
		"SAFE2":      string(canonical.ManagementStyleAdvisory),
		"CASH2":      "none",
	}
	for id, w := range want {
		if style[id] != w {
			t.Errorf("%s style = %q, want %q", id, style[id], w)
		}
	}
}
