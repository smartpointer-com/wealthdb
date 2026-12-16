"""Unit tests for statement_parser.py on synthetic statement text in the
`pdftotext -layout` shape (statement_text.py): the period and the summary
blocks, the tables read by their header columns, over a page break and
with wrapped descriptions, the tables a statement leaves out, and the
checks that keep a misread statement out. Every figure is invented."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

import statement_parser as sp
from statement_text import (BUY, CONTRIBUTION, HOLDING, page_break,
                            statement, without_table)

ACTIVITY_TOTAL = "Total Funds Paid and Received"
TRADES_TOTAL = "Total Executed Trades Pending Settlement"
CASH_TOTAL = "Total Cash Pending Settlement"


def _parsed(**kw) -> dict:
    return sp.parse_statement_text(statement(**kw))


def _quiet_month(**kw) -> str:
    """A statement of a month with no activity and nothing pending."""
    same = ("$200.00", "$800.00", "$1,000.00")
    return statement(**{"opening": same, "closing": same, "activity": (),
                        "activity_totals": ("$0.00", "$0.00"),
                        "pending_cash": (),
                        "pending_cash_totals": ("$0.00", "$0.00"), **kw})


def test_a_statement_reads_whole_and_passes_its_checks():
    p = _parsed()
    assert sp.problems(p) == []
    assert (p["period_start"], p["period_end"]) == (date(2026, 11, 1),
                                                     date(2026, 11, 30))
    assert p["account_last4"] == "0001"
    assert p["account"] == {
        "Net Account Balance": (None, Decimal("200.00")),
        "Total Securities": (None, Decimal("800.00")),
        "Portfolio Value": (None, Decimal("1000.00"))}
    assert p["income"] == {"Dividends": (Decimal("0.00"), Decimal("0.00"))}
    assert p["contributions"] == {
        "Other": (Decimal("1000.00"), Decimal("1000.00"))}
    assert p["holdings"] == [{
        "description": "Example S&P 500 ETF", "symbol": "SPYM",
        "acct_type": "Cash", "quantity": Decimal("10"),
        "price": Decimal("80.00"), "market_value": Decimal("800.00"),
        "portfolio_pct": Decimal("80.00")}]
    assert (p["total_securities"], p["cash_balance"],
            p["total_priced_portfolio"]) == (Decimal("800.00"),
                                             Decimal("200.00"),
                                             Decimal("1000.00"))


def test_each_cell_lands_in_the_column_of_its_header():
    p = _parsed()
    contribution, buy = p["movements"]["activity"]
    assert (contribution["description"], contribution["symbol"],
            contribution["transaction"], contribution["date"],
            contribution["debit"], contribution["credit"]) == (
        "Other Contribution: ACH Deposit", None, "OCON", date(2026, 11, 3),
        None, Decimal("1000.00"))
    assert (buy["symbol"], buy["quantity"], buy["price"], buy["debit"],
            buy["credit"]) == ("SPYM", Decimal("10"), Decimal("80.00"),
                               Decimal("800.00"), None)
    (dividend,) = p["movements"]["pending_cash"]
    assert (dividend["transaction"], dividend["date"], dividend["credit"]) == (
        "CDIV", date(2026, 11, 28), Decimal("1.00"))
    assert p["movements"]["pending_trades"] == []


def test_a_month_with_an_opening_balance_checks_both_sides():
    p = _parsed(opening=("$200.00", "$800.00", "$1,000.00"),
                activity=(CONTRIBUTION,),
                closing=("$1,200.00", "$800.00", "$2,000.00"),
                cash="$1,200.00", priced="$2,000.00",
                activity_totals=("$0.00", "$1,000.00"))
    assert sp.problems(p) == []
    assert p["account"]["Net Account Balance"] == (Decimal("200.00"),
                                                   Decimal("1200.00"))


def test_no_period_is_no_statement():
    assert sp.parse_statement_text("Account Summary\n") is None


@pytest.mark.parametrize("kw, problem", [
    ({"closing": ("$200.00", "$800.00", "$1,001.00")},
     "account summary, closing balances: does not add up"),
    ({"opening": ("$1.00", "N/A", "N/A")},
     "account summary, opening balances: a figure is missing"),
    ({"holdings": (HOLDING[:5] + ("$700.00", "80.00%"),)},
     "holdings, market values: does not add up"),
    ({"cash": "$300.00"},
     "holdings, securities and cash: does not add up"),
    ({"activity_totals": ("$800.00", "$900.00")},
     "activity, credits: does not add up"),
    ({"pending_cash_totals": ("$0.00", "$2.00")},
     "pending_cash, credits: does not add up"),
])
def test_a_statement_that_does_not_add_up_is_refused(kw, problem):
    assert problem in sp.problems(_parsed(**kw))


def test_the_cash_must_follow_from_the_activity():
    # Every table adds up, and the summary does, but the closing net
    # balance is not the opening one plus the activity.
    p = _parsed(activity=(CONTRIBUTION,),
                activity_totals=("$0.00", "$1,000.00"))
    assert sp.problems(p) == ["opening net balance and activity: does not "
                              "add up"]


@pytest.mark.parametrize("shift", [0, 9])
@pytest.mark.parametrize("header, row, kw", [
    ("Description", "Bought", {}),
    ("Securities", "Example Bond", {
        "holdings": (HOLDING[:5] + ("$500.00", "50.00%"),
                     ("Example Bond ETF", "BNDX", "Cash", "3", "$100.00",
                      "$300.00", "30.00%"))}),
])
def test_a_table_over_two_pages_reads_as_one(header, row, kw, shift):
    # The second page prints the header again, where its columns are.
    text = statement(**kw)
    broken = page_break(text, header, row, shift)
    assert broken.count("Page 3 of 7") == 1
    assert sp.problems(sp.parse_statement_text(broken)) == []
    assert sp.parse_statement_text(broken) == sp.parse_statement_text(text)


def test_a_description_over_two_lines_is_one_row():
    p = _parsed(holdings=(HOLDING, ("Growth Shares",)),
                activity=(CONTRIBUTION, BUY, ("Growth Shares",)))
    assert sp.problems(p) == []
    assert [h["description"] for h in p["holdings"]] == [
        "Example S&P 500 ETF Growth Shares"]
    assert [(m["description"], m["transaction"])
            for m in p["movements"]["activity"]] == [
        ("Other Contribution: ACH Deposit", "OCON"),
        ("Bought Example S&P 500 ETF Growth Shares", "BUY")]


def test_text_above_the_first_row_does_not_read():
    # It may be the first line of the row below.
    p = _parsed(activity=(("Other Contribution:",), CONTRIBUTION, BUY))
    assert sp.problems(p) == ["activity: 1 line(s) do not read"]


def test_a_note_in_an_empty_table_is_no_row():
    p = sp.parse_statement_text(_quiet_month(
        activity=(("No activity in this period",),)))
    assert sp.problems(p) == []
    assert p["movements"]["activity"] == []


def test_a_month_without_activity_passes():
    p = sp.parse_statement_text(_quiet_month())
    assert sp.problems(p) == []
    assert p["movements"] == {"activity": [], "pending_trades": [],
                              "pending_cash": []}


def test_an_account_that_holds_nothing_passes():
    p = sp.parse_statement_text(_quiet_month(
        opening=("N/A", "N/A", "N/A"), closing=("$0.00", "$0.00", "$0.00"),
        holdings=(), total_securities="$0.00", cash="$0.00", priced="$0.00"))
    assert sp.problems(p) == []


@pytest.mark.parametrize("left_out", [
    (ACTIVITY_TOTAL,), (TRADES_TOTAL,), (CASH_TOTAL,),
    (ACTIVITY_TOTAL, TRADES_TOTAL, CASH_TOTAL),
])
def test_a_table_the_statement_leaves_out_is_empty(left_out):
    text = _quiet_month()
    for total in left_out:
        text = without_table(text, "Description", total)
    p = sp.parse_statement_text(text)
    assert sp.problems(p) == []
    assert len(p["movements"]) == 3 - len(left_out)


def test_money_moved_without_an_activity_table_is_refused():
    text = statement(activity=(CONTRIBUTION,),
                     closing=("$1,000.00", "$0.00", "$1,000.00"),
                     holdings=(), total_securities="$0.00", cash="$1,000.00",
                     activity_totals=("$0.00", "$1,000.00"))
    assert sp.problems(sp.parse_statement_text(text)) == []
    for total in (ACTIVITY_TOTAL, TRADES_TOTAL, CASH_TOTAL):
        text = without_table(text, "Description", total)
    assert sp.problems(sp.parse_statement_text(text)) == [
        "opening net balance and activity: does not add up"]


def test_a_table_under_another_header_is_refused():
    # Its closing line says it is there.
    text = statement().replace("Description", "Details    ")
    assert sp.problems(sp.parse_statement_text(text)) == [
        "activity: 1 line(s) do not read",
        "pending_trades: 1 line(s) do not read",
        "pending_cash: 1 line(s) do not read",
        "opening net balance and activity: does not add up"]


def test_a_row_whose_cells_share_a_column_is_unreadable():
    # Two runs of text under one header cannot both be its cell.
    wide = ("Example ETF   Units", "SPYM") + HOLDING[2:]
    p = _parsed(holdings=(wide,))
    assert p["holdings"] == []
    assert "holdings: 1 line(s) do not read" in sp.problems(p)


@pytest.mark.parametrize("column, text", [
    (3, "ten"), (4, "$80.0O"), (6, "most")])
def test_a_figure_that_does_not_read_refuses_the_statement(column, text):
    row = HOLDING[:column] + (text,) + HOLDING[column + 1:]
    assert "holdings: 1 line(s) do not read" in \
        sp.problems(_parsed(holdings=(row,)))


def test_a_date_of_another_shape_refuses_the_statement():
    row = CONTRIBUTION[:4] + ("Nov 3, 2026",) + CONTRIBUTION[5:]
    assert "activity: 1 line(s) do not read" in \
        sp.problems(_parsed(activity=(row, BUY)))


def test_a_quantity_run_into_the_cell_before_it_is_refused():
    # One space apart, the two read as the account type.
    row = HOLDING[:2] + ("Cash      10", "") + HOLDING[4:]
    text = statement(holdings=(row,)).replace("Cash      10", "Cash 10     ")
    p = sp.parse_statement_text(text)
    assert p["holdings"][0]["acct_type"] == "Cash 10"
    assert sp.problems(p) == ["holdings: a quantity or price is missing"]


def test_a_figure_printed_as_blank_is_no_figure():
    p = _parsed(activity=(CONTRIBUTION[:5] + ("-", "N/A", "", "$1,000.00"),
                          BUY))
    assert sp.problems(p) == []
    assert p["movements"]["activity"][0]["price"] is None


@pytest.mark.parametrize("left", [0, 1, 2])
def test_the_contributions_start_at_their_heading(left):
    # A label a little left of the heading is still the right block's.
    text = statement()
    row = next(ln for ln in text.split("\n") if "Dividends" in ln)
    at = row.index("Other")
    p = sp.parse_statement_text(text.replace(
        row, row[:at - left] + "Other" + " " * left + row[at + 5:]))
    assert sp.problems(p) == []
    assert p["income"] == {"Dividends": (Decimal("0.00"), Decimal("0.00"))}
    assert p["contributions"] == {
        "Other": (Decimal("1000.00"), Decimal("1000.00"))}


def test_a_summary_row_cut_from_its_label_is_refused():
    # A label far left of its heading falls to the other block.
    text = statement()
    row = next(ln for ln in text.split("\n") if "Dividends" in ln)
    at = row.index("Other")
    p = sp.parse_statement_text(text.replace(
        row, row[:at - 6] + "Other      " + row[at + 5:]))
    assert sp.problems(p) == ["contributions: 1 line(s) do not read"]


@pytest.mark.parametrize("label, section", [
    ("Total Securities", "account"), ("Dividends", "income")])
def test_a_label_printed_twice_is_refused(label, section):
    text = statement()
    row = next(ln for ln in text.split("\n") if ln.strip().startswith(label))
    p = sp.parse_statement_text(text.replace(row, f"{row}\n{row[:150]}", 1))
    assert sp.problems(p) == [f"{section}: 1 line(s) do not read"]


def test_a_label_without_its_figure_takes_none_from_the_next_line():
    text = statement()
    row = next(ln for ln in text.split("\n")
               if ln.startswith("Brokerage Cash Balance"))
    p = sp.parse_statement_text(text.replace(
        row, "Brokerage Cash Balance\n$200.00"))
    assert p["cash_balance"] is None
    assert "holdings, securities and cash: a figure is missing" in \
        sp.problems(p)


@pytest.mark.parametrize("text, value", [
    ("$1,234.56", Decimal("1234.56")), ("($1.00)", Decimal("-1.00")),
    ("-$1.00", Decimal("-1.00")), ("N/A", None), ("", None), ("abc", None),
])
def test_money(text, value):
    assert sp.money(text) == value


@pytest.mark.parametrize("text, value", [
    ("10", Decimal("10")), ("1,234.5678", Decimal("1234.5678")),
    ("(10)", Decimal("-10")), ("-10", Decimal("-10")),
    ("80.00%", Decimal("80.00")), ("(80.00%)", Decimal("-80.00")),
    ("$10.00", None), ("N/A", None), ("", None), ("Cash 10", None),
])
def test_number(text, value):
    assert sp.number(text) == value
