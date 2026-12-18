package ledgercsv

import (
	"encoding/csv"
	"errors"
	"io"
	"slices"
	"strconv"
	"strings"
	"testing"
)

// TestOpenEmptyInputIsAnEmptyLedger pins that a file with no header at
// all reads as no records rather than as a missing-column error.
func TestOpenEmptyInputIsAnEmptyLedger(t *testing.T) {
	lr, err := Open(strings.NewReader(""), []string{"a"})
	if err != nil || lr != nil {
		t.Fatalf("Open(empty) = (%v, %v), want (nil, nil)", lr, err)
	}
}

// TestOpenReportsTheFirstMissingColumn pins the required-column check:
// headers match trimmed and lower-cased, and the first column missing
// in the order given is the one named.
func TestOpenReportsTheFirstMissingColumn(t *testing.T) {
	if _, err := Open(strings.NewReader(" A ,B\n"), []string{"a", "b"}); err != nil {
		t.Fatalf("Open with every column: %v", err)
	}
	_, err := Open(strings.NewReader("a\n"), []string{"a", "c", "b"})
	if err == nil || err.Error() != `missing required column "c"` {
		t.Fatalf("Open = %v, want missing required column \"c\"", err)
	}
}

// TestOpenWrapsAHeaderReadError pins the header error's text and that
// the CSV error stays reachable.
func TestOpenWrapsAHeaderReadError(t *testing.T) {
	_, err := Open(strings.NewReader("a,\"b\n"), []string{"a"})
	if err == nil || !strings.HasPrefix(err.Error(), "read header: ") {
		t.Fatalf("Open = %v, want a read header error", err)
	}
}

// TestColumnsAreTheNormalizedHeader pins what a ledger's unknown-column
// check reads: every header cell, trimmed and lower-cased, in order,
// with an empty trailing cell as an empty name.
func TestColumnsAreTheNormalizedHeader(t *testing.T) {
	lr, err := Open(strings.NewReader("Silver_Source_ID, Amount ,note,\n"), nil)
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	want := []string{"silver_source_id", "amount", "note", ""}
	if got := lr.Columns(); !slices.Equal(got, want) {
		t.Errorf("Columns() = %q, want %q", got, want)
	}
}

// TestNextSkipsBlankRecordsAndCountsLines pins the record walk: a record
// of empty fields is skipped but counted, so the line a ledger reports
// for the record after it stays the record's own; a field is read by
// header name, trimmed; and a short record reads its missing fields
// and an unnamed column as "".
func TestNextSkipsBlankRecordsAndCountsLines(t *testing.T) {
	in := "b,a,c\n" +
		"2, 1 ,3\n" +
		" , ,\n" +
		"5\n"
	lr, err := Open(strings.NewReader(in), []string{"a"})
	if err != nil {
		t.Fatalf("Open: %v", err)
	}

	row, line, err := lr.Next()
	if err != nil || line != 2 {
		t.Fatalf("first Next = (line %d, %v), want line 2", line, err)
	}
	if row.Get("a") != "1" || row.Get("b") != "2" || row.Get("c") != "3" {
		t.Errorf("first row = (%q, %q, %q), want (1, 2, 3)", row.Get("a"), row.Get("b"), row.Get("c"))
	}

	row, line, err = lr.Next()
	if err != nil || line != 4 {
		t.Fatalf("second Next = (line %d, %v), want line 4: the blank record is line 3", line, err)
	}
	if row.Get("b") != "5" || row.Get("a") != "" || row.Get("note") != "" {
		t.Errorf("short row = (b %q, a %q, note %q), want (5, \"\", \"\")", row.Get("b"), row.Get("a"), row.Get("note"))
	}

	if _, _, err := lr.Next(); !errors.Is(err, io.EOF) {
		t.Fatalf("Next after the last record = %v, want io.EOF", err)
	}
}

// TestNextNamesTheLineOfAParseError pins the record error: the CSV
// reader's own, which names the line once, and the line the record
// starts on.
func TestNextNamesTheLineOfAParseError(t *testing.T) {
	lr, err := Open(strings.NewReader("a\n1\n\"x\n"), []string{"a"})
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	if _, _, err := lr.Next(); err != nil {
		t.Fatalf("first Next: %v", err)
	}
	_, line, err := lr.Next()
	var pe *csv.ParseError
	if !errors.As(err, &pe) || line != 3 || !strings.HasPrefix(err.Error(), "parse error on line 3, ") || strings.Count(err.Error(), "line 3") != 1 {
		t.Fatalf("Next = (line %d, %v), want the reader's error for line 3", line, err)
	}
}

// TestNextNamesTheLineInTheFile pins the line of a record as the file
// numbers it: an empty line, which the CSV reader skips, and a quoted
// note over two lines both count.
func TestNextNamesTheLineInTheFile(t *testing.T) {
	in := "a,note\n" +
		"\n" +
		"1,\"a note\nover two lines\"\n" +
		"2,\n"
	lr, err := Open(strings.NewReader(in), []string{"a"})
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	for _, want := range []struct {
		a    string
		line int
	}{{"1", 3}, {"2", 5}} {
		row, line, err := lr.Next()
		if err != nil || row.Get("a") != want.a || line != want.line {
			t.Errorf("Next = (a %q, line %d, %v), want a %q on line %d", row.Get("a"), line, err, want.a, want.line)
		}
	}
}

// TestOpenReadsPastAByteOrderMark pins a file a spreadsheet saves as
// "CSV UTF-8": the mark before its first header cell is no part of it.
func TestOpenReadsPastAByteOrderMark(t *testing.T) {
	for _, in := range []string{"\ufeffa,b\n1,2\n", "\ufeff\"a\",b\n1,2\n"} {
		lr, err := Open(strings.NewReader(in), []string{"a", "b"})
		if err != nil {
			t.Fatalf("Open(%q): %v", in, err)
		}
		if got := lr.Columns(); !slices.Equal(got, []string{"a", "b"}) {
			t.Errorf("Columns(%q) = %q", in, got)
		}
		if row, line, err := lr.Next(); err != nil || row.Get("a") != "1" || line != 2 {
			t.Errorf("Next(%q) = (a %q, line %d, %v)", in, row.Get("a"), line, err)
		}
	}
}

// TestUnknownNamesTheFirstColumnNotKnown pins the check every ledger
// makes of its header: the first column known does not name, a wholly
// empty cell aside.
func TestUnknownNamesTheFirstColumnNotKnown(t *testing.T) {
	lr, err := Open(strings.NewReader("a, Nte ,b,,x\n"), nil)
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	if got := lr.Unknown([]string{"a", "b"}); got != "nte" {
		t.Errorf("Unknown = %q, want nte", got)
	}
	if got := lr.Unknown([]string{"a", "b", "nte", "x"}); got != "" {
		t.Errorf("Unknown of a known header = %q", got)
	}
}

// TestAmount pins the one form of a ledger's amount: grouping by three
// with a comma or an apostrophe before the point, nothing else, and a
// finite value.
func TestAmount(t *testing.T) {
	for in, want := range map[string]float64{
		"1234.56": 1234.56, " -42 ": -42, "1,234.56": 1234.56, "1'234.56": 1234.56, "+12,345,678": 12345678,
		"1'234'567.5": 1234567.5, "999,999.": 999999, "0.5": 0.5, ".5": 0.5,
	} {
		if got, err := Amount(in); err != nil || got != want {
			t.Errorf("Amount(%q) = %v, %v; want %v", in, got, err, want)
		}
	}
	for _, in := range []string{"1234,56", "1,23", "12,3456.7", "1,234'567", "1.234,56", ",123", "1,234.5,6", "1'2",
		"NaN", "Inf", "-Infinity", "1e400", "", "abc"} {
		if got, err := Amount(in); err == nil || !strings.HasPrefix(err.Error(), strconv.Quote(strings.TrimSpace(in))+" is not a number") {
			t.Errorf("Amount(%q) = %v, %v; want a refusal that quotes it", in, got, err)
		}
	}
}
