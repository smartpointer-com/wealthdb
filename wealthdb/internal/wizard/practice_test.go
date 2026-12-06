package wizard

import (
	"fmt"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// The catalogue ends with the practice bank, alone under the Testing
// heading. A pick writes its entry and names its sign-in.
func TestPracticeBankIsListedUnderTesting(t *testing.T) {
	h := newHarness(t)
	h.write(`{"gold_db": "/x/g.db", "default_currency": "CHF"}`, 0o600)
	h.section = "banks"
	out, err := h.run(num(t, "practice"), "")
	if err != nil {
		t.Fatal(err)
	}
	heading := strings.LastIndex(out, "\n  Testing\n")
	entry := strings.Index(out, "Practice Bank")
	if heading < 0 || entry < heading || strings.Index(out, "Market and reference data") > heading {
		t.Errorf("the practice bank is not listed last, under Testing:\n%s", out)
	}
	rest := out[heading+len("\n  Testing\n"):]
	group := flat(rest[:strings.Index(rest, "Type a number")])
	if want := num(t, "practice") + " Practice Bank invented data, to try wealthdb without a real bank"; group != want {
		t.Errorf("the Testing group reads %q, want %q", group, want)
	}
	for _, want := range []string{"Added Practice Bank.", "wealthdb collect practice login"} {
		if !strings.Contains(out, want) {
			t.Errorf("the section does not say %q:\n%s", want, out)
		}
	}
	// The practice bank's accounts are in the reports' currency, so its
	// addition calls for no exchange rates.
	if strings.Contains(out, fxName+" for that") {
		t.Errorf("the pick added the exchange-rate source:\n%s", out)
	}
	srcs := h.cfgOf().SilverSources
	if len(srcs) != 1 || srcs[0].ID != "practice" || srcs[0].Kind != "practice" ||
		srcs[0].Path != filepath.Join(h.root, "practice", "practice.db") {
		t.Errorf("sources = %+v", srcs)
	}
}

// practiceConfig is a config with the practice bank and VIAC, in that
// order.
func practiceConfig(h *harness) string {
	return fmt.Sprintf(`{"gold_db": %q, "default_currency": "CHF", "silver_sources": [
 {"id": "practice", "kind": "practice", "path": "/x/practice.db"},
 {"id": "viac", "kind": "viac", "path": "/x/viac.db"}]}`, filepath.Join(h.root, "wealthdb.db"))
}

const practiceOffer = "VIAC is loaded, so the practice bank is no longer needed."

// Once a real bank has loaded, the banks section offers to remove the
// practice bank on the way in: a yes removes its entry and its data.
func TestOffersToRemoveThePracticeBank(t *testing.T) {
	h := newHarness(t)
	h.write(practiceConfig(h), 0o600)
	h.collect("wealthdb.db")
	h.loaded = []string{"practice", "viac"}
	h.section = "banks"
	out, err := h.run("y", "")
	if err != nil {
		t.Fatal(err)
	}
	if strings.Count(flat(out), practiceOffer) != 1 || !strings.Contains(out, "Removed practice.") {
		t.Errorf("the offer is not made once and taken:\n%s", out)
	}
	if !slices.Equal(h.resets, []string{"practice"}) {
		t.Errorf("resets = %v", h.resets)
	}
	if srcs := h.cfgOf().SilverSources; len(srcs) != 1 || srcs[0].ID != "viac" {
		t.Errorf("sources = %+v", srcs)
	}
}

// The offer defaults to no, and a run makes it once: Enter keeps the
// practice bank.
func TestThePracticeBankStaysUnlessRemoved(t *testing.T) {
	h := newHarness(t)
	h.write(practiceConfig(h), 0o600)
	h.collect("wealthdb.db")
	h.loaded = []string{"practice", "viac"}
	h.section = "banks"
	out, err := h.run("", "")
	if err != nil {
		t.Fatal(err)
	}
	if strings.Count(flat(out), practiceOffer) != 1 || len(h.resets) != 0 || len(h.cfgOf().SilverSources) != 2 {
		t.Errorf("Enter did not keep the practice bank (resets %v):\n%s", h.resets, out)
	}
}

// No offer while no real bank has loaded: the practice bank alone, a
// real bank still waiting for its data, or market data beside it.
func TestNoOfferBeforeARealBankHasLoaded(t *testing.T) {
	for name, loaded := range map[string][]string{
		"nothing loaded":          nil,
		"the practice bank alone": {"practice"},
	} {
		h := newHarness(t)
		h.write(practiceConfig(h), 0o600)
		h.collect("wealthdb.db")
		h.loaded = loaded
		h.section = "banks"
		out, err := h.run("")
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if strings.Contains(out, "no longer needed") || len(h.resets) != 0 {
			t.Errorf("%s: the section offers the removal:\n%s", name, out)
		}
	}
	h := newHarness(t)
	h.write(fxConfig(h, "practice", "ecb"), 0o600)
	h.collect("wealthdb.db")
	h.loaded = []string{"practice", "ecb"}
	h.section = "banks"
	if out, err := h.run(""); err != nil || strings.Contains(out, "no longer needed") {
		t.Errorf("market data beside the practice bank: %v\n%s", err, out)
	}
	// A config without the practice bank is offered nothing.
	h = newHarness(t)
	h.write(fxConfig(h, "viac"), 0o600)
	h.collect("wealthdb.db")
	h.loaded = []string{"viac"}
	h.section = "banks"
	if out, err := h.run(""); err != nil || strings.Contains(out, "no longer needed") {
		t.Errorf("no practice bank: %v\n%s", err, out)
	}
}
