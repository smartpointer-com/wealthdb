package yield

import (
	"slices"
	"testing"
	"time"
)

// A dividend's next pay days stay in their months: a pay day on the
// 29th, 30th or 31st falls on the last day of a shorter month, so no
// month is paid twice and none is left out. A payer twice a year paid on
// a February 29 pays on February 28 a year on.
func TestAPayDayPastAShortMonthsEnd(t *testing.T) {
	t.Parallel()
	days := func(d *dividend, end *time.Time) []string {
		var out []string
		for _, x := range d.schedule(*end) {
			out = append(out, x.day.Format(time.DateOnly))
		}
		return out
	}
	for _, c := range []struct {
		what      string
		last      *time.Time
		frequency int
		end       *time.Time
		want      []string
	}{
		{"quarterly, the 31st", date(2026, 12, 31), 4, date(2028, 1, 1),
			[]string{"2027-03-31", "2027-06-30", "2027-09-30", "2027-12-31"}},
		{"monthly, the 31st", date(2026, 12, 31), 12, date(2027, 7, 1),
			[]string{"2027-01-31", "2027-02-28", "2027-03-31", "2027-04-30", "2027-05-31", "2027-06-30"}},
		{"monthly, the 30th", date(2027, 11, 30), 12, date(2028, 4, 1),
			[]string{"2027-12-30", "2028-01-30", "2028-02-29", "2028-03-30"}},
		{"monthly, the 29th", date(2027, 1, 29), 12, date(2027, 5, 1),
			[]string{"2027-02-28", "2027-03-29", "2027-04-29"}},
		{"quarterly, the 30th", date(2026, 11, 30), 4, date(2027, 12, 1),
			[]string{"2027-02-28", "2027-05-30", "2027-08-30", "2027-11-30"}},
		{"yearly, a time of day", new(date(2026, 5, 31).Add(15 * time.Hour)), 1, date(2028, 1, 1),
			[]string{"2027-05-31"}},
	} {
		d := &dividend{payments: []float64{1}, frequency: c.frequency, last: *c.last}
		if got := days(d, c.end); !slices.Equal(got, c.want) {
			t.Errorf("%s: pays on %v, want %v", c.what, got, c.want)
		}
	}
	// A pay day on the 29th, monthly: twelve payments in the twelve months
	// after it, one a month.
	d := &dividend{payments: []float64{1}, frequency: 12, last: *date(2027, 1, 29)}
	months := map[string]int{}
	for _, x := range d.schedule(*date(2028, 2, 1)) {
		months[x.day.Format("2006-01")]++
	}
	if len(months) != 12 {
		t.Errorf("monthly from January 29: %d months paid, want 12: %v", len(months), months)
	}
	for m, n := range months {
		if n != 1 {
			t.Errorf("monthly from January 29: %s is paid %d times", m, n)
		}
	}
	halves := &dividend{payments: []float64{1, 2}, frequency: 2,
		halves: []time.Time{*date(2028, 2, 29), *date(2027, 8, 31)}}
	if got, want := days(halves, date(2029, 9, 1)), []string{"2028-08-31", "2029-02-28", "2029-08-31"}; !slices.Equal(got, want) {
		t.Errorf("two halves: pays on %v, want %v", got, want)
	}
}

// A payment of the year to the instant repeats on its day a year on. One
// paid on a February 29 repeats in February, on the 28th.
func TestALeapDaysPaymentRepeatsInFebruary(t *testing.T) {
	t.Parallel()
	in := inputs()
	in.Day = *date(2028, 6, 15)
	in.AsOf = in.Day.Unix() + 86399
	o := Holding{HoldingKey: HoldingKey{"broker", "A", "QNOTE"}, Instrument: "QNOTE", AssetClass: "alternatives",
		Vehicle: "structured_product", Currency: "USD", Value: 5000, Amount: 5000, Quantity: num(5)}
	in.Holdings = []Holding{o}
	in.Payments[o.HoldingKey] = []Payment{{Day: *date(2028, 2, 29), Amount: 120, Type: TypeInterest}}
	b := Compute(in)
	var got []string
	for _, a := range b.Amounts(nil, b.NextMonths(12), DefaultAssumptions) {
		if a.Value != 0 {
			got = append(got, a.Month.Format("2006-01"))
		}
	}
	if !slices.Equal(got, []string{"2029-02"}) {
		t.Errorf("the payment of February 29 repeats in %v, want February 2029 alone", got)
	}
}
