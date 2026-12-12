"""Unit tests for statement_parser.py on synthetic statement text in the
`pdftotext -layout` shape (statement_text.py): the period and the summary
blocks, the tables read by their header columns, and the checks that keep
a misread statement out. Every figure is invented."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

import statement_parser as sp
from statement_text import CONTRIBUTION, HOLDING, statement


def _parsed(**kw) -> dict:
    return sp.parse_statement_text(statement(**kw))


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
     "account summary: the closing balances do not add up"),
    ({"opening": ("$1.00", "N/A", "N/A")},
     "account summary: the opening balances do not add up"),
    ({"holdings": (HOLDING[:5] + ("$700.00", "80.00%"),)},
     "holdings: the values do not add up to the total securities"),
    ({"cash": "$300.00"},
     "holdings: securities and cash do not add up to the total priced "
     "portfolio"),
    ({"activity_totals": ("$800.00", "$900.00")},
     "activity: the credits do not add up"),
    ({"pending_cash_totals": ("$0.00", "$2.00")},
     "pending_cash: the credits do not add up"),
])
def test_a_statement_that_does_not_add_up_is_refused(kw, problem):
    assert problem in sp.problems(_parsed(**kw))


def test_the_cash_must_follow_from_the_activity():
    # Every table adds up, and the summary does, but the closing net
    # balance is not the opening one plus the activity.
    p = _parsed(activity=(CONTRIBUTION,),
                activity_totals=("$0.00", "$1,000.00"))
    assert sp.problems(p) == ["activity: the opening net balance and the "
                              "activity do not give the closing one"]


def test_a_row_whose_cells_share_a_column_is_unreadable():
    # Two runs of text under one header cannot both be its cell.
    wide = ("Example ETF   Units", "SPYM") + HOLDING[2:]
    p = _parsed(holdings=(wide,))
    assert p["holdings"] == []
    assert "holdings: 1 line(s) do not read" in sp.problems(p)


def test_a_holding_the_layout_does_not_place_is_refused():
    # A description wrapped onto a second line reads as a row of its own
    # with no value, so the holdings no longer add up.
    p = _parsed(holdings=(HOLDING, ("(continued)",)))
    assert len(p["holdings"]) == 2
    assert "holdings: the values do not add up to the total securities" in \
        sp.problems(p)


@pytest.mark.parametrize("text, value", [
    ("$1,234.56", Decimal("1234.56")), ("($1.00)", Decimal("-1.00")),
    ("-$1.00", Decimal("-1.00")), ("N/A", None), ("", None), ("abc", None),
])
def test_money(text, value):
    assert sp.money(text) == value
