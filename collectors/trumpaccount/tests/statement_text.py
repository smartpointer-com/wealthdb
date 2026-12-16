"""Synthetic statement text in the `pdftotext -layout` shape of a Trump
account's monthly statement (statement_parser.py). Every name, number and
figure is invented; the columns are where the layout prints them."""
from __future__ import annotations

import re


def line(*cells: tuple[int, str]) -> str:
    """One printed line: each cell's text starting at its column."""
    out = ""
    for column, text in cells:
        out = out.ljust(column) + text
    return out


HOLDING = ("Example S&P 500 ETF", "SPYM", "Cash", "10", "$80.00", "$800.00",
           "80.00%")
CONTRIBUTION = ("Other Contribution: ACH Deposit", "", "Cash", "OCON",
                "11/03/2026", "", "", "", "$1,000.00")
BUY = ("Bought Example S&P 500 ETF", "SPYM", "Cash", "BUY", "11/04/2026",
       "10", "$80.00", "$800.00", "")
DIVIDEND = ("Cash Dividend: SPYM", "Cash", "CDIV", "11/28/2026", "",
            "$1.00")

ACTIVITY_COLUMNS = (0, 34, 43, 55, 69, 82, 88, 96, 104)
PENDING_CASH_COLUMNS = (0, 40, 65, 79, 93, 101)


def table_row(columns, values) -> str:
    return line(*((c, v) for c, v in zip(columns, values, strict=False) if v))


def statement(*, opening=("N/A", "N/A", "N/A"),
              closing=("$200.00", "$800.00", "$1,000.00"),
              holdings=(HOLDING,), activity=(CONTRIBUTION, BUY),
              pending_cash=(DIVIDEND,), cash="$200.00",
              total_securities="$800.00", priced="$1,000.00",
              activity_totals=("$800.00", "$1,000.00"),
              pending_cash_totals=("$0.00", "$1.00"),
              last4="0001") -> str:
    """A whole statement. The defaults are a first month that bought
    shares with part of a contribution and has a dividend pending."""
    page1 = [
        line((230, f"Trump Account #: ********{last4}")),
        line((230, "Trump Account FBO Example Child")),
        line((0, "Robinhood Securities as Trustee"),
             (230, "Responsible Party Example Parent")),
        line((0, "1 Example Street, Example City, FL 00000"),
             (240, "11/01/2026 to 11/30/2026")),
        "", "",
        line((7, "Account Summary"), (88, "Opening Balance"),
             (120, "Closing Balance"), (159, "Portfolio Allocation")),
        "",
        line((7, "Net Account Balance"), (104, opening[0]),
             (128, closing[0]), (253, "Cash and Cash Equivalents")),
        "",
        line((7, "Total Securities"), (104, opening[1]), (128, closing[1]),
             (253, "20.00%")),
        line((7, "Portfolio Value"), (104, opening[2]), (128, closing[2]),
             (253, "Equities")),
        line((253, "80.00%")),
        "", "",
        line((7, "Income and Expense Summary"), (93, "This Period"),
             (125, "Year to Date"), (159, "Contribution Summary"),
             (245, "This Period"), (277, "Year to Date")),
        "",
        line((7, "Dividends"), (100, "$0.00"), (133, "$0.00"),
             (159, "Other"), (246, "$1,000.00"), (281, "$1,000.00")),
        "", "",
        line((0, "This statement shall be conclusive if not objected to.")),
        line((270, "Page 1 of 6")),
    ]
    page2 = [
        line((0, "Securities Held in Account"), (29, "Sym/Cusip"),
             (41, "Acct Type"), (53, "Qty"), (59, "Price"),
             (67, "Mkt Value"), (79, "% of Total Portfolio")),
        "",
        *(table_row((0, 29, 41, 53, 59, 67, 79), h) for h in holdings),
        "",
        line((0, "Total Securities"), (67, total_securities), (79, "80.00%")),
        "",
        line((0, "Brokerage Cash Balance"), (67, cash), (79, "20.00%")),
        "",
        line((0, "Total Priced Portfolio"), (67, priced)),
        line((100, "Page 2 of 6")),
    ]
    page3 = [
        line((0, "Description"), (34, "Symbol"), (43, "Acct Type"),
             (55, "Transaction"), (69, "Date"), (82, "Qty"), (88, "Price"),
             (96, "Debit"), (104, "Credit")),
        "",
        *(table_row(ACTIVITY_COLUMNS, a) for a in activity),
        "",
        line((0, "Total Funds Paid and Received"), (96, activity_totals[0]),
             (104, activity_totals[1])),
        line((110, "Page 3 of 6")),
    ]
    page4 = [
        line((0, "These transactions may not be reflected in the other "
                 "summaries")),
        line((0, "Description"), (43, "Acct Type"), (65, "Transaction"),
             (79, "Trade Date"), (92, "Settle Date"), (106, "Qty"),
             (112, "Price"), (120, "Debit"), (128, "Credit")),
        "",
        line((0, "Total Executed Trades Pending Settlement"),
             (120, "$0.00"), (128, "$0.00")),
        line((120, "Page 4 of 6")),
    ]
    page5 = [
        line((0, "These transactions may not be reflected in the other "
                 "summaries")),
        line((0, "Description"), (40, "Acct Type"), (65, "Transaction"),
             (79, "Record Date"), (93, "Debit"), (101, "Credit")),
        "",
        *(table_row(PENDING_CASH_COLUMNS, p) for p in pending_cash),
        "",
        line((0, "Total Cash Pending Settlement"),
             (93, pending_cash_totals[0]), (101, pending_cash_totals[1])),
        line((110, "Page 5 of 6")),
    ]
    page6 = [line((0, "Statement of Financial Condition")),
             line((200, "Page 6 of 6"))]
    return "\n".join(page1 + page2 + page3 + page4 + page5 + page6) + "\n"


def page_break(text: str, header: str, row: str, shift: int = 0) -> str:
    """`text` with a page break before the first line that starts with
    `row`. On the new page the header line that starts with `header`
    prints again, and every column but the first sits `shift` columns
    further right, to the end of the table."""
    lines = text.split("\n")
    top = next(i for i, ln in enumerate(lines) if ln.startswith(header))
    at = next(i for i, ln in enumerate(lines) if i > top and ln.startswith(row))
    end = next(i for i, ln in enumerate(lines) if i > at
               and ln.startswith("Total "))
    moved = [re.sub(r" {2,}", lambda m: m[0] + " " * shift, ln, count=1)
             for ln in (lines[top], "", *lines[at:end + 1])]
    return "\n".join([*lines[:at], line((110, "Page 3 of 7")),
                      "\f" + moved[0], *moved[1:], *lines[end + 1:]])


def without_table(text: str, header: str, total: str) -> str:
    """`text` without the table from the line that starts with `header` to
    the one that starts with `total`."""
    lines = text.split("\n")
    end = next(i for i, ln in enumerate(lines) if ln.startswith(total))
    top = max(i for i, ln in enumerate(lines[:end]) if ln.startswith(header))
    return "\n".join(lines[:top] + lines[end + 1:])
