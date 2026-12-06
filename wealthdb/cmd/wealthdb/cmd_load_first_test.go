package main

import (
	"strings"
	"testing"
)

// The load is the last command a setup names. A `load -a` that brings a
// source's first holdings ends by naming the first report and the help;
// a later one, and the load of one source, do not.
func TestAFirstLoadNamesTheFirstReport(t *testing.T) {
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	pointer := "The data is loaded. To see each account and what it is worth, run:\n\n      wealthdb -c " +
		shellWord(cfg) + " holdings accounts\n\nwealthdb -c " + shellWord(cfg) + " help lists the other reports.\n"

	so, se, code := run(t, "-c", cfg, "load", "-a")
	if code != 0 {
		t.Fatalf("load: code=%d stderr=%s", code, se)
	}
	if !strings.HasSuffix(so, "\n"+pointer) {
		t.Errorf("the first load does not end with the first report:\n%s", so)
	}

	so, se, code = run(t, "-c", cfg, "load", "-a")
	if code != 0 {
		t.Fatalf("second load: code=%d stderr=%s", code, se)
	}
	if strings.Contains(so, "holdings accounts") {
		t.Errorf("a later load names the first report again:\n%s", so)
	}
}

func TestTheLoadOfOneSourceNamesNoReport(t *testing.T) {
	cfg := setupCLITest(t)
	freshGoldFor(t, cfg)
	so, se, code := run(t, "-c", cfg, "load", "schwab-test")
	if code != 0 {
		t.Fatalf("load: code=%d stderr=%s", code, se)
	}
	if !strings.Contains(so, "(watermark -1 → ") || strings.Contains(so, "holdings accounts") {
		t.Errorf("no first load, or it names the first report:\n%s", so)
	}
}
