package silver

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"time"
	"unicode"

	_ "modernc.org/sqlite" // SQLite driver registration for all adapters.

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/canonical"
)

// OpenReadOnlySQLite opens a silver SQLite file read-only with the
// query_only pragma set, pinging once to surface a missing /
// corrupt / locked file as a clear error. `label` names the source
// in error messages (e.g. "viac silver"). Every single-file SQLite
// adapter opens its backing DB through here; cointracking is the
// lone exception (DuckDB, opened with its own driver).
func OpenReadOnlySQLite(path, label string) (*sql.DB, error) {
	dsn := fmt.Sprintf("file:%s?mode=ro&_pragma=query_only(true)", uriPath.Replace(path))
	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, fmt.Errorf("open %s %q: %w", label, path, err)
	}
	if err := db.Ping(); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("ping %s %q: %w", label, path, err)
	}
	return db, nil
}

// uriPath escapes the characters a SQLite URI reads in a file name: a
// `?` would start the query, a `#` the fragment, and a `%` an escape.
var uriPath = strings.NewReplacer("%", "%25", "?", "%3F", "#", "%23")

// CloseDB closes the handle *db holds and clears it, so a second call is a
// no-op; a nil handle closes nothing. Every adapter's Close runs it on its
// silver handle.
func CloseDB(db **sql.DB) error {
	if db == nil || *db == nil {
		return nil
	}
	err := (*db).Close()
	*db = nil
	return err
}

// hasColumns reports whether `table` has every named column, via PRAGMA
// table_info: the newer columns a silver migration adds, which an older
// silver lacks (ProbeOptional). The names are distinct. SQLite-only.
func hasColumns(ctx context.Context, db *sql.DB, table string, columns ...string) (bool, error) {
	return hasAll(ctx, db, "hasColumns "+table, `SELECT COUNT(*) FROM pragma_table_info(?) WHERE TRUE`,
		[]any{table}, columns)
}

// HasTables reports whether a silver DB has every named table: the
// tables a newer silver migration adds, which an older silver lacks
// (ProbeOptional). SQLite-only.
func HasTables(ctx context.Context, db *sql.DB, names ...string) (bool, error) {
	return hasAll(ctx, db, "HasTables", `SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'`, nil, names)
}

// hasAll reports whether a catalog holds every one of names. q counts
// the catalog's rows and ends in a WHERE clause, which hasAll narrows
// to the names. args bind q's own placeholders. what labels the error.
func hasAll(ctx context.Context, db *sql.DB, what, q string, args []any, names []string) (bool, error) {
	if len(names) == 0 {
		return true, nil
	}
	for _, n := range names {
		args = append(args, n)
	}
	var n int
	if err := db.QueryRowContext(ctx, q+` AND name IN (?`+strings.Repeat(", ?", len(names)-1)+`)`,
		args...).Scan(&n); err != nil {
		return false, fmt.Errorf("%s(%s): %w", what, strings.Join(names, ", "), err)
	}
	return n == len(names), nil
}

// keyset is the cursor of a table read a page at a time: the key the
// last page ended on, and whether a short page ended the table.
type keyset struct {
	after []any
	done  bool
}

// readPage reads the next page of a table read a page at a time: the
// rows of the span past the cursor k, at most budget of them. q binds
// the span, the cursor and the budget, in that order. scan reads one
// row into its record and its key; the last row's key is the next page's
// cursor. A short page is the table's last, and sets k.done. what
// prefixes the query's errors.
func readPage[T any](ctx context.Context, db *sql.DB, span canonical.Span, budget int, what, q string, k *keyset,
	scan func(*sql.Rows) (T, []any, error)) ([]T, error) {
	rows, err := db.QueryContext(ctx, q, slices.Concat([]any{span.Start, span.End}, k.after, []any{budget})...)
	if err != nil {
		return nil, fmt.Errorf("%s: %w", what, err)
	}
	defer rows.Close()
	var out []T
	for rows.Next() {
		r, key, err := scan(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, r)
		k.after = key
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("%s: %w", what, err)
	}
	k.done = len(out) < budget
	return out, nil
}

// SnapshotTimes are the times a snapshot stream emits a batch at: the
// unix-seconds values q yields (one per row, bound by args) together with
// each extra time inside w, distinct and ascending. extra carries the days
// a holding changes without a row of its own, such as a removal.
func SnapshotTimes(ctx context.Context, db *sql.DB, w canonical.Window, extra []int64,
	q string, args ...any) ([]int64, error) {
	out, err := Query(ctx, db, "snapshot times", q, func(rows *sql.Rows) (int64, error) {
		var t int64
		err := rows.Scan(&t)
		return t, err
	}, args...)
	if err != nil {
		return nil, err
	}
	for _, t := range extra {
		if t >= w.Start && t <= w.End {
			out = append(out, t)
		}
	}
	slices.Sort(out)
	return slices.Compact(out), nil
}

// SnapshotTimesOf is SnapshotTimes over the snapshot_at column of each named
// table: every snapshot_at inside w that any of them holds, together with
// each extra time inside w. The names are the adapter's own constants.
func SnapshotTimesOf(ctx context.Context, db *sql.DB, w canonical.Window, extra []int64,
	tables ...string) ([]int64, error) {
	parts := make([]string, len(tables))
	args := make([]any, 0, 2*len(tables))
	for i, t := range tables {
		parts[i] = "SELECT snapshot_at FROM " + t + " WHERE snapshot_at BETWEEN ? AND ?"
		args = append(args, w.Start, w.End)
	}
	return SnapshotTimes(ctx, db, w, extra, strings.Join(parts, "\nUNION ALL "), args...)
}

// Extrema runs queries that each yield one (MIN, MAX) row, every one bound
// by args, and returns the widest range they report, or (-1, -1) when every
// one is empty. what names the range in errors.
func Extrema(ctx context.Context, db *sql.DB, what string, queries []string, args ...any) (lo, hi int64, err error) {
	lo, hi = -1, -1
	for _, q := range queries {
		var a, b sql.NullInt64
		if err := db.QueryRowContext(ctx, q, args...).Scan(&a, &b); err != nil {
			return -1, -1, fmt.Errorf("%s: %w", what, err)
		}
		if a.Valid && (lo < 0 || a.Int64 < lo) {
			lo = a.Int64
		}
		if b.Valid && b.Int64 > hi {
			hi = b.Int64
		}
	}
	return lo, hi, nil
}

// ScanRows runs q bound by args and hands each row to fn, in the query's
// order. The first error fn returns ends the loop and is returned as it
// is; the result is closed on every return. label prefixes the errors of
// the query and of the rows, "" none.
func ScanRows(ctx context.Context, db *sql.DB, label, q string, fn func(*sql.Rows) error, args ...any) error {
	rows, err := db.QueryContext(ctx, q, args...)
	if err != nil {
		return labeled(label, err)
	}
	defer rows.Close()
	for rows.Next() {
		if err := fn(rows); err != nil {
			return err
		}
	}
	return labeled(label, rows.Err())
}

// Query is ScanRows collecting: the record scan reads from each row, in
// the query's order.
func Query[T any](ctx context.Context, db *sql.DB, label, q string, scan func(*sql.Rows) (T, error), args ...any) ([]T, error) {
	var out []T
	err := ScanRows(ctx, db, label, q, func(rows *sql.Rows) error {
		r, err := scan(rows)
		if err != nil {
			return err
		}
		out = append(out, r)
		return nil
	}, args...)
	return out, err
}

// labeled prefixes err with label, a nil err and an empty label giving
// err as it is.
func labeled(label string, err error) error {
	if err == nil || label == "" {
		return err
	}
	return fmt.Errorf("%s: %w", label, err)
}

// DecPath is how a nullable money column of silver reaches a decimal. The
// two paths can differ in the last digits, so each read keeps the one it
// has.
type DecPath int

const (
	// DecText reads the column as text, its value as the query yields it
	// (a cast to text where the column is REAL), and parses it.
	DecText DecPath = iota
	// DecFloat reads the column as a float and converts it
	// (canonical.NewDecimalFromFloat).
	DecFloat
)

// Dec is a scan target for a nullable decimal read by path: NULL leaves
// *into nil, and so does text that is empty or no number
// (DecimalPtrOrNil).
func Dec(into **canonical.Decimal, path DecPath) sql.Scanner {
	return decScanner{into, path}
}

type decScanner struct {
	into **canonical.Decimal
	path DecPath
}

func (d decScanner) Scan(src any) error {
	if d.path == DecFloat {
		var f sql.NullFloat64
		if err := f.Scan(src); err != nil {
			return err
		}
		*d.into = DecimalPtrFromNullFloat(f)
		return nil
	}
	var s sql.NullString
	if err := s.Scan(src); err != nil {
		return err
	}
	*d.into = DecimalPtrOrNil(s)
	return nil
}

// Optional is a part of a silver that a newer silver schema adds: a
// table, or columns of one, present together or not. An adapter lists
// its optional parts once and probes them at open (ProbeOptional). A
// silver older than a part is read as far as it goes: an absent column
// reads as NULL (ColumnOr) and a read of an absent table is skipped.
type Optional struct {
	Table string
	// Columns are the columns of Table; none names the table itself.
	Columns []string
	// Version is the silver schema version that adds the part: the
	// number of the collector migration that creates it. 0 marks a part
	// the adapter never advises: one a silver of any version may lack,
	// which no load adds, or one it reads in full without (a payload
	// fallback).
	Version int
	// Has is set to whether the silver holds the part.
	Has *bool
}

// name is the part as the advice names it: the table, or its columns.
func (p Optional) name() string {
	if len(p.Columns) == 0 {
		return p.Table
	}
	return p.Table + "." + strings.Join(p.Columns, ", "+p.Table+".")
}

// SchemaNote is what a silver older than its adapter lacks: the parts its
// schema version predates, which a load of the silver's collector adds.
type SchemaNote struct {
	// Silver is the silver file's base name.
	Silver string
	// Version is the silver's schema version; Reads the newest version
	// a part the adapter reads needs.
	Version, Reads int
	// Missing are the parts it lacks, by name.
	Missing []string
}

// String is the advice the load prints for the note. It names no
// command: a kind is no collector, and several collectors write some
// kinds.
func (n SchemaNote) String() string {
	parts := strings.Join(n.Missing, ", ")
	if k := len(n.Missing); k > 1 {
		parts = strings.Join(n.Missing[:k-1], ", ") + " and " + n.Missing[k-1]
	}
	return fmt.Sprintf("%s is at silver schema %d and the adapter reads %d; %s load empty until its collector's load applies the migrations",
		n.Silver, n.Version, n.Reads, parts)
}

// schemaVersion is a silver's schema version, the newest of schema_meta;
// 0 for a silver without the table. SQLite-only.
func schemaVersion(ctx context.Context, db *sql.DB) (int, error) {
	has, err := HasTables(ctx, db, "schema_meta")
	if err != nil || !has {
		return 0, err
	}
	var v sql.NullInt64
	if err := db.QueryRowContext(ctx, `SELECT MAX(silver_schema_version) FROM schema_meta`).Scan(&v); err != nil {
		return 0, fmt.Errorf("schema version: %w", err)
	}
	return int(v.Int64), nil
}

// ProbeOptional sets each part's Has to whether the silver holds it, and
// notes the parts it lacks because its schema version predates them. A
// silver whose schema_meta states no version gets no note.
// silver is the file's base name, for the note. A note that names no
// part is the zero note. SQLite-only.
func ProbeOptional(ctx context.Context, db *sql.DB, silver string, parts ...Optional) (SchemaNote, error) {
	note := SchemaNote{Silver: silver}
	var absent []Optional
	for _, p := range parts {
		var err error
		if len(p.Columns) == 0 {
			*p.Has, err = HasTables(ctx, db, p.Table)
		} else {
			*p.Has, err = hasColumns(ctx, db, p.Table, p.Columns...)
		}
		if err != nil {
			return SchemaNote{}, err
		}
		note.Reads = max(note.Reads, p.Version)
		if !*p.Has && p.Version > 0 {
			absent = append(absent, p)
		}
	}
	if len(absent) == 0 {
		return SchemaNote{}, nil
	}
	v, err := schemaVersion(ctx, db)
	if err != nil || v == 0 {
		// A silver that states no version, which no collector writes,
		// gets no advice.
		return SchemaNote{}, err
	}
	note.Version = v
	for _, p := range absent {
		if p.Version > v {
			note.Missing = append(note.Missing, p.name())
		}
	}
	if len(note.Missing) == 0 {
		return SchemaNote{}, nil
	}
	return note, nil
}

// ColumnOr is the select list of exprs where the silver holds them, else
// as many NULLs: the read of optional columns (Optional).
func ColumnOr(has bool, exprs ...string) string {
	if has {
		return strings.Join(exprs, ", ")
	}
	return strings.TrimSuffix(strings.Repeat("NULL, ", len(exprs)), ", ")
}

// Advice keeps the schema notes of a connection's silvers. A connection
// embeds it, and so offers SchemaAdvice.
type Advice struct{ notes []SchemaNote }

// Note keeps n, where it names a part. A second note of the same silver
// joins the first, so each silver has one.
func (a *Advice) Note(n SchemaNote) {
	if len(n.Missing) == 0 {
		return
	}
	for i := range a.notes {
		if m := &a.notes[i]; m.Silver == n.Silver {
			m.Reads = max(m.Reads, n.Reads)
			m.Missing = append(m.Missing, n.Missing...)
			return
		}
	}
	a.notes = append(a.notes, n)
}

// SchemaAdvice is the notes kept, one per silver that lacks a part.
func (a *Advice) SchemaAdvice() []SchemaNote { return a.notes }

// SchemaAdviser is a connection whose silvers can be older than its
// adapter; the load prints each note (SchemaNote.String).
type SchemaAdviser interface{ SchemaAdvice() []SchemaNote }

// DecimalPtrOrNil parses a string-encoded decimal from a silver
// column. Returns nil for NULL / empty input, and nil (not an
// error) on a parse failure — adapters treat an unparseable
// numeric as "absent" rather than aborting the load.
func DecimalPtrOrNil(s sql.NullString) *canonical.Decimal {
	if !s.Valid || s.String == "" {
		return nil
	}
	d, err := canonical.NewDecimalFromString(s.String)
	if err != nil {
		return nil
	}
	return &d
}

// DecimalPtrFromNullFloat converts a nullable SQLite REAL to a
// canonical Decimal pointer: nil for SQL NULL, else the float
// reconstructed as a Decimal. Collectors round money to cents before
// storing, so the float→decimal step is exact at display precision.
func DecimalPtrFromNullFloat(n sql.NullFloat64) *canonical.Decimal {
	if !n.Valid {
		return nil
	}
	d := canonical.NewDecimalFromFloat(n.Float64)
	return &d
}

// DecimalOrZero parses a string-encoded decimal, returning a zero
// Decimal for NULL / empty input and a wrapped error on a genuine
// parse failure (the caller wants to know).
func DecimalOrZero(s sql.NullString) (canonical.Decimal, error) {
	if !s.Valid || s.String == "" {
		return canonical.Decimal{}, nil
	}
	return canonical.NewDecimalFromString(s.String)
}

// NullStringPtr converts a sql.NullString to a *string: nil when
// not valid, else a pointer to the value (empty string included).
func NullStringPtr(n sql.NullString) *string {
	if !n.Valid {
		return nil
	}
	v := n.String
	return &v
}

// StrPtrIfNonEmpty returns nil for the empty string, else a pointer
// to s. Use for optional free-text columns where "" means absent.
func StrPtrIfNonEmpty(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}

// CheckNumberOnOutflow returns the check number only when the row is money
// leaving the account. Gold's contract (migration 0075) is that the field
// names an outgoing payment, so a number on an inflow or a zero-amount row is
// dropped.
func CheckNumberOnOutflow(checkNo string, net *canonical.Decimal) *string {
	if net == nil || !net.IsNegative() {
		return nil
	}
	return StrPtrIfNonEmpty(checkNo)
}

// JoinText composes one text column out of several parts: each part is
// trimmed, empty parts are dropped, and the rest are joined with "; " —
// the transaction-text contract's separator (docs/adapters/ubs.md §7).
// Returns "" when every part is empty, so a row with no text yields no
// column rather than a stray separator; callers pair it with
// StrPtrIfNonEmpty to get nil in that case.
func JoinText(parts ...string) string {
	kept := make([]string, 0, len(parts))
	for _, p := range parts {
		if p = strings.TrimSpace(p); p != "" {
			kept = append(kept, p)
		}
	}
	return strings.Join(kept, "; ")
}

// HasWord reports whether any of words is a word of s: a run of letters
// and digits between any other runes. A slugged code ("fees_bank") and
// free text split alike.
func HasWord(s string, words ...string) bool {
	for _, w := range strings.FieldsFunc(s, func(r rune) bool {
		return !unicode.IsLetter(r) && !unicode.IsDigit(r)
	}) {
		if slices.Contains(words, w) {
			return true
		}
	}
	return false
}

// JSONOrNil returns nil for NULL / empty input, else the raw JSON
// bytes. Used to pass a silver payload column through to a
// canonical record's Payload without re-encoding.
func JSONOrNil(s sql.NullString) json.RawMessage {
	if !s.Valid || s.String == "" {
		return nil
	}
	return json.RawMessage(s.String)
}

// PayloadWith returns a silver payload with `extra`'s keys merged in — an
// adapter's own annotations beside the collector's. The collector's values
// pass through as raw JSON, so a long number keeps its digits. A payload that
// does not decode as a JSON object (no loader writes one, but the column is
// free text) is replaced by the annotations alone rather than losing them.
func PayloadWith(payload string, extra map[string]any) json.RawMessage {
	if len(extra) == 0 {
		return json.RawMessage(payload)
	}
	var m map[string]json.RawMessage
	if err := json.Unmarshal([]byte(payload), &m); err != nil || m == nil {
		m = map[string]json.RawMessage{}
	}
	for k, v := range extra {
		raw, err := json.Marshal(v)
		if err != nil {
			return json.RawMessage(payload)
		}
		m[k] = raw
	}
	blob, err := json.Marshal(m)
	if err != nil {
		return json.RawMessage(payload)
	}
	return blob
}

// DatePtrFromNullUnix converts a nullable unix-seconds timestamp to a
// pointer to its UTC-midnight calendar date, or nil for SQL NULL.
// Gold stores acquisition dates as DATE, so the time-of-day is dropped.
func DatePtrFromNullUnix(n sql.NullInt64) *time.Time {
	if !n.Valid {
		return nil
	}
	t := time.Unix(n.Int64, 0).UTC()
	d := time.Date(t.Year(), t.Month(), t.Day(), 0, 0, 0, 0, time.UTC)
	return &d
}

// ISODate parses a silver date written YYYY-MM-DD, nil for anything
// else: a blank, or text a source prints in a date's place ("Various").
func ISODate(s string) *time.Time {
	t, err := time.Parse(time.DateOnly, strings.TrimSpace(s))
	if err != nil {
		return nil
	}
	return &t
}

// AbsPtr is the magnitude of a nullable figure: nil stays nil.
func AbsPtr(d *canonical.Decimal) *canonical.Decimal {
	if d == nil {
		return nil
	}
	a := d.Abs()
	return &a
}

// TaxYearOf is the year of the first date given, 0 when none is: the
// tax year of a realized lot whose document prints none, from its
// disposal date and failing that its settlement date.
func TaxYearOf(dates ...*time.Time) int {
	for _, d := range dates {
		if d != nil {
			return d.Year()
		}
	}
	return 0
}

// WithAccrued is a market value printed clean with the accrued income a
// source prints apart from it added: gold's market value includes it
// (docs/DESIGN.md §7.1). A nil value stays nil; a value with no accrued
// figure is returned as is.
func WithAccrued(clean, accrued *canonical.Decimal) *canonical.Decimal {
	if clean == nil || accrued == nil {
		return clean
	}
	v := clean.Add(*accrued)
	return &v
}
