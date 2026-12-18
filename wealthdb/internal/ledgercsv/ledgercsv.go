// Package ledgercsv reads the config-sourced CSV ledgers: the
// equity-transfer ledger, the pins ledgers and the transfer-override
// ledger. Each is a header row naming its columns, then one record per
// line, read by column name so the columns may come in any order.
//
// The package owns the reading and the form of an amount (Amount).
// Which columns a ledger knows and what a record means stay with the
// ledger, and so does the prefix its errors carry.
package ledgercsv

import (
	"bufio"
	"encoding/csv"
	"errors"
	"fmt"
	"io"
	"math"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// Reader walks one ledger's records after its header.
type Reader struct {
	cr      *csv.Reader
	columns []string
	col     map[string]int
}

// byteOrderMark opens a file a spreadsheet saves as "CSV UTF-8".
const byteOrderMark = "\ufeff"

// Open reads r's header and checks that it names every required
// column, in the order given, so the first one missing is the one
// reported. A header cell is matched trimmed and lower-cased, and a
// byte order mark before it is no part of it. Records may be short or
// long: a field is found by its header position.
//
// An input with no header at all is an empty ledger: Open returns a
// nil Reader and no error.
func Open(r io.Reader, required []string) (*Reader, error) {
	br := bufio.NewReader(r)
	if b, err := br.Peek(len(byteOrderMark)); err == nil && string(b) == byteOrderMark {
		_, _ = br.Discard(len(byteOrderMark))
	}
	cr := csv.NewReader(br)
	cr.TrimLeadingSpace = true
	cr.FieldsPerRecord = -1 // tolerate trailing/blank columns; fields are found by header
	header, err := cr.Read()
	if err == io.EOF {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("read header: %w", err)
	}
	lr := &Reader{cr: cr, columns: make([]string, len(header)), col: map[string]int{}}
	for i, h := range header {
		name := strings.ToLower(strings.TrimSpace(h))
		lr.columns[i] = name
		lr.col[name] = i
	}
	for _, c := range required {
		if _, ok := lr.col[c]; !ok {
			return nil, fmt.Errorf("missing required column %q", c)
		}
	}
	return lr, nil
}

// Columns returns the header's column names as Open matches them,
// trimmed and lower-cased, in header order. A wholly empty header cell
// is an empty name.
func (r *Reader) Columns() []string { return r.columns }

// Unknown is the first column of the header that known does not name,
// a wholly empty cell aside; "" when there is none. A ledger refuses
// such a column: a misspelled optional one would be ignored, and its
// figure with it.
func (r *Reader) Unknown(known []string) string {
	for _, name := range r.columns {
		if name != "" && !slices.Contains(known, name) {
			return name
		}
	}
	return ""
}

// Next returns the next record that is not blank, with the line of the
// file it starts on: an empty line, a blank record and a note that
// spans lines all count. It returns io.EOF after the last record, and
// for a record the CSV reader cannot parse that reader's error, which
// names the line, with the line the record starts on.
func (r *Reader) Next() (Row, int, error) {
	for {
		rec, err := r.cr.Read()
		if err == io.EOF {
			return Row{}, 0, io.EOF
		}
		if err != nil {
			var pe *csv.ParseError
			if errors.As(err, &pe) {
				return Row{}, pe.StartLine, err
			}
			return Row{}, 0, err
		}
		if blank(rec) {
			continue
		}
		line, _ := r.cr.FieldPos(0)
		return Row{rec: rec, col: r.col}, line, nil
	}
}

// groupedAmount is an amount whose digits before the point a comma or
// an apostrophe groups by three, one of the two throughout.
var groupedAmount = regexp.MustCompile(`^[+-]?\d{1,3}(?:(?:,\d{3})+|(?:'\d{3})+)(?:\.\d*)?$`)

// Amount reads a ledger's amount, as a person copies it from a
// statement: a number, whose digits before the point a comma or an
// apostrophe may group by three (1,234.56 or 1'234.56). Any other
// place of either is refused, a decimal comma above all, which would
// read as a hundred times the amount; so is a value that is not
// finite. Its errors quote s.
func Amount(s string) (float64, error) {
	s = strings.TrimSpace(s)
	plain := s
	if strings.ContainsAny(s, ",'") {
		if !groupedAmount.MatchString(s) {
			return 0, fmt.Errorf("%q is not a number: a comma or an apostrophe only groups the digits before the point by three, as in 1,234.56", s)
		}
		plain = strings.NewReplacer(",", "", "'", "").Replace(s)
	}
	v, err := strconv.ParseFloat(plain, 64)
	if err != nil || math.IsInf(v, 0) || math.IsNaN(v) {
		return 0, fmt.Errorf("%q is not a number", s)
	}
	return v, nil
}

// Row is one ledger record, read by column name.
type Row struct {
	rec []string
	col map[string]int
}

// Fields is the number of fields the record holds, a blank trailing
// one included.
func (r Row) Fields() int { return len(r.rec) }

// Get returns the named column's field, trimmed. A column the header
// does not name, or a field past the record's end, reads as "".
func (r Row) Get(name string) string {
	i, ok := r.col[name]
	if !ok || i >= len(r.rec) {
		return ""
	}
	return strings.TrimSpace(r.rec[i])
}

// blank reports whether every field of rec is empty or whitespace.
func blank(rec []string) bool {
	for _, f := range rec {
		if strings.TrimSpace(f) != "" {
			return false
		}
	}
	return true
}
