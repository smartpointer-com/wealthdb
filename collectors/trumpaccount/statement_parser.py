"""The monthly statement of a Trump account, read from its PDF.

A statement covers one account and one month (DESIGN.md §E). Its text, as
`pdftotext -layout` prints it, carries on the first page the masked
account number and the period:

    Trump Account #: ********0001
    ...                                         11/01/2026 to 11/30/2026

then three summary blocks, each a label with two figures:

    Account Summary            Opening Balance   Closing Balance
    Net Account Balance                    N/A           $200.00
    Total Securities                       N/A           $800.00
    Portfolio Value                        N/A         $1,000.00

    Income and Expense Summary   This Period   Year to Date   Contribution Summary   This Period   Year to Date
    Dividends                          $0.00          $0.00   Other                    $1,000.00      $1,000.00

An opening balance the account did not have prints "N/A". The pages after
it hold four tables. Each starts at a header line, and each of its cells
starts at the column its header starts at:

- the holdings, closed by "Total Securities", then the cash and the total
  priced portfolio;
- the activity, closed by "Total Funds Paid and Received";
- the executed trades pending settlement, and the cash pending settlement,
  each closed by its total.

Where a header prints again on a new page, its columns there count for
the rows below. A line that holds only a description continues the row
above.

The parse keeps every figure as the printed text read into a Decimal.
:func:`problems` is the import gate. A statement was misread, and nothing
of it is kept, when one of its lines does not read, when a holding of any
value has no quantity or price, or when its own arithmetic does not hold.
The sums checked are the summary's (securities plus net balance is the
portfolio value), the holdings' (their values add up to the total
securities, and with the cash to the total priced portfolio), each
table's (its rows add up to its total), and the cash's (the opening net
balance plus the credits less the debits is the closing one).
"""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from collectorkit import pdftotext, statement

_PERIOD_RE = re.compile(r"(\d\d/\d\d/\d{4}) to (\d\d/\d\d/\d{4})")
_ACCOUNT_RE = re.compile(r"Trump Account #:\s*\*+(\d{4})\b")
# A money figure: "$1,234.56", with a minus sign or in parentheses when
# negative.
_MONEY = r"\(?-?\$-?[\d,]+\.\d{2}\)?"
_FIGURE = rf"(N/A|{_MONEY})"
_SUMMARY_ROW_RE = re.compile(
    rf"^\s*(\S.*?\S)\s{{2,}}{_FIGURE}\s+{_FIGURE}\s*$")
_TWO_FIGURES_RE = re.compile(rf"{_FIGURE}\s+{_FIGURE}\s*$")
# A figure: money, a percentage or a date. A column of figures can sit
# one space from the next, so a figure is always a cell of its own.
_FIGURE_RE = re.compile(rf"{_MONEY}|-?[\d,.]+%|\d\d/\d\d/\d{{4}}")
# What a column of figures prints where it has none.
_BLANK_RE = re.compile(r"N/A|[-–—]+")
_PAGE_RE = re.compile(r"^\s*Page \d+ of \d+\s*$")
# A cell printed a little left of its header still belongs to it.
_COLUMN_SLACK = 2

# The tables: their section name, the first header's text, and the label
# of the line that closes them.
HOLDINGS = "holdings"
ACTIVITY = "activity"
PENDING_TRADES = "pending_trades"
PENDING_CASH = "pending_cash"
_TABLES = (
    (HOLDINGS, "Securities Held in Account", "Total Securities"),
    (ACTIVITY, "Description", "Total Funds Paid and Received"),
    (PENDING_TRADES, "Description", "Total Executed Trades Pending Settlement"),
    (PENDING_CASH, "Description", "Total Cash Pending Settlement"),
)
_TOTAL_LABELS = {total for _, _, total in _TABLES}

# Summary blocks: the section and the header text it starts at.
ACCOUNT_SUMMARY = "account"
INCOME = "income"
CONTRIBUTIONS = "contributions"


def money(text: str | None) -> Decimal | None:
    """A printed money figure as a Decimal, or None for "N/A", an empty
    cell or text that is no figure."""
    if not text or text == "N/A":
        return None
    negative = text.startswith("(") or "-" in text
    try:
        value = Decimal(re.sub(r"[()$,\-]", "", text))
    except InvalidOperation:
        return None
    return -value if negative else value


def number(text: str | None) -> Decimal | None:
    """A printed quantity or percentage as a Decimal, negative where
    :func:`money` reads it so, or None. A money figure is none."""
    if not text or "$" in text:
        return None
    return money(text.replace("%", ""))


def _day(text: str | None) -> date | None:
    try:
        return datetime.strptime(text, "%m/%d/%Y").date() if text else None
    except ValueError:
        return None


# The reader of each column that holds figures or dates, by its printed
# header. Any other column is text.
_READERS = {
    "Qty": number, "% of Total Portfolio": number,
    "Price": money, "Mkt Value": money, "Debit": money, "Credit": money,
    "Date": _day, "Trade Date": _day, "Record Date": _day,
    "Settle Date": _day,
}


def _cells(line: str) -> list[tuple[int, str]]:
    """The cells of a printed line, each with its column: a run of words
    one space apart, but a figure always on its own."""
    cells: list[list] = []
    end = None
    for m in re.finditer(r"\S+", line):
        word = m.group()
        alone = _FIGURE_RE.fullmatch(word) is not None
        if cells and m.start() == end + 1 and not alone and not cells[-1][2]:
            cells[-1][1] += " " + word
        else:
            cells.append([m.start(), word, alone])
        end = m.end()
    return [(at, text) for at, text, _ in cells]


def _halves(lines: list[str], header: int, title: str,
            ) -> tuple[list[str], list[str]]:
    """The lines after line `header`, each cut in two at the column where
    `title` starts in it: two blocks print side by side. A cell that
    starts a little left of that column is the right block's. Without the
    title the lines stay whole, and the right block has none."""
    below = lines[header + 1:]
    column = lines[header].find(title)
    if column <= 0:
        return below, []
    cuts = [next((at for at, _ in _cells(line)
                  if at >= column - _COLUMN_SLACK), column) for line in below]
    return ([line[:cut] for line, cut in zip(below, cuts, strict=True)],
            [line[cut:] for line, cut in zip(below, cuts, strict=True)])


def _summary(lines: list[str]
             ) -> tuple[dict[str, tuple[Decimal | None, Decimal | None]],
                        list[str]]:
    """The rows of the summary block that `lines` start with, and its
    unreadable lines. The block ends at the first line that is no summary
    row. That line is unreadable when it ends in two figures, as a row
    does. So is a row that repeats a label: two rows of one name cannot
    both be kept."""
    rows: dict[str, tuple[Decimal | None, Decimal | None]] = {}
    unreadable: list[str] = []
    for line in lines:
        if not line.strip():
            continue
        m = _SUMMARY_ROW_RE.match(line)
        if m is None:
            if _TWO_FIGURES_RE.search(line):
                unreadable.append(line.strip())
            break
        if m[1] in rows:
            unreadable.append(line.strip())
        else:
            rows[m[1]] = (money(m[2]), money(m[3]))
    return rows, unreadable


def _find(lines: list[str], pattern: str, start: int = 0) -> int | None:
    for i in range(start, len(lines)):
        if re.search(pattern, lines[i]):
            return i
    return None


def _row(cells: list[tuple[int, str]], columns: list[tuple[int, str]],
         ) -> dict | None:
    """A table line's cells by column name, each read by its column's
    reader. None for a line that does not read: two of its cells fall in
    one column, or a cell of figures or dates holds other text."""
    row: dict = {}
    for at, text in cells:
        name = next((name for start, name in reversed(columns)
                     if start <= at + _COLUMN_SLACK), columns[0][1])
        if name in row:
            return None
        read = _READERS.get(name)
        row[name] = text if read is None else read(text)
        if row[name] is None and not _BLANK_RE.fullmatch(text):
            return None
    return row


def _table(lines: list[str], header: int, total_label: str) -> dict | None:
    """The table whose header is line `header`: the name of its first
    column, its rows as dicts by column name, its unreadable lines, the
    figures of its closing line, and the line after that one. Without a
    closing line every line after the header is read, `total` is None and
    the table ends at its header. None when the closing line of another
    table comes first: the header is that table's.

    A line that holds only the first column continues the row above. One
    above the first row is unreadable, as it may belong to the row below.
    In a table without rows it is a note."""
    columns = _cells(lines[header])
    names = [name for _, name in columns]
    rows: list[dict] = []
    unreadable: list[str] = []
    above: list[str] = []
    total, end = None, header + 1
    for at, line in enumerate(lines[header + 1:], header + 1):
        if not line.strip() or _PAGE_RE.match(line) or \
                line.strip().startswith("These transactions"):
            continue
        cells = _cells(line)
        if cells[0][1] == total_label:
            total, end = [text for _, text in cells[1:]], at + 1
            break
        if cells[0][1] in _TOTAL_LABELS:
            return None
        if [text for _, text in cells] == names:
            columns = cells                 # the header again, on a new page
            continue
        row = _row(cells, columns)
        if row is None:
            unreadable.append(line.strip())
        elif list(row) != names[:1]:
            rows.append(row)
        elif rows:
            rows[-1][names[0]] = " ".join(
                filter(None, (rows[-1].get(names[0]), row[names[0]])))
        else:
            above.append(line.strip())
    if rows:
        unreadable += above
    return {"first": names[0], "rows": rows, "unreadable": unreadable,
            "total": total, "end": end}


def _holding(row: dict, first: str) -> dict:
    return {
        "description": row.get(first),
        "symbol": row.get("Sym/Cusip"),
        "acct_type": row.get("Acct Type"),
        "quantity": row.get("Qty"),
        "price": row.get("Price"),
        "market_value": row.get("Mkt Value"),
        "portfolio_pct": row.get("% of Total Portfolio"),
    }


def _movement(row: dict, first: str) -> dict:
    return {
        "description": row.get(first),
        "symbol": row.get("Symbol"),
        "acct_type": row.get("Acct Type"),
        "transaction": row.get("Transaction"),
        "date": (row.get("Date") or row.get("Trade Date")
                 or row.get("Record Date")),
        "settle_date": row.get("Settle Date"),
        "quantity": row.get("Qty"),
        "price": row.get("Price"),
        "debit": row.get("Debit"),
        "credit": row.get("Credit"),
    }


def _labeled(text: str, label: str) -> Decimal | None:
    """The money figure printed after `label` on its own line, or None."""
    m = re.search(rf"^\s*{re.escape(label)}[ \t]+({_MONEY})", text, re.M)
    return money(m[1]) if m else None


def parse_statement_text(text: str) -> dict | None:
    """A statement's period, summaries and tables, or None when it prints
    no period. Keys:

    - period_start, period_end: dates;
    - account_last4: the last four digits of the printed account number;
    - account, income, contributions: the summary blocks, each a dict of
      label to its two figures (opening and closing; this period and the
      year to date). A figure printed "N/A" is None;
    - holdings: dicts of description, symbol, acct_type, quantity, price,
      market_value and portfolio_pct;
    - total_securities, cash_balance, total_priced_portfolio;
    - movements: the activity, pending_trades and pending_cash rows, each
      a dict of description, symbol, acct_type, transaction, date,
      settle_date, quantity, price, debit and credit;
    - totals: per table, the figures of its closing line;
    - unreadable: per block and table, the lines the parse could not
      place.

    A block or table the statement does not print is empty, and its
    figures None. :func:`problems` says whether the parse can be kept."""
    period = _PERIOD_RE.search(text)
    if period is None:
        return None
    lines = text.splitlines()
    out: dict = {
        "period_start": _day(period[1]), "period_end": _day(period[2]),
        "account_last4": (m[1] if (m := _ACCOUNT_RE.search(text)) else None),
        ACCOUNT_SUMMARY: {}, INCOME: {}, CONTRIBUTIONS: {},
        "holdings": [], "movements": {}, "totals": {}, "unreadable": {},
        "total_securities": None, "cash_balance": None,
        "total_priced_portfolio": None,
    }

    if (i := _find(lines, r"Account Summary\s+Opening Balance")) is not None:
        left, _ = _halves(lines, i, "Portfolio Allocation")
        out[ACCOUNT_SUMMARY], out["unreadable"][ACCOUNT_SUMMARY] = \
            _summary(left)
    if (i := _find(lines, r"Income and Expense Summary")) is not None:
        left, right = _halves(lines, i, "Contribution Summary")
        out[INCOME], out["unreadable"][INCOME] = _summary(left)
        out[CONTRIBUTIONS], out["unreadable"][CONTRIBUTIONS] = _summary(right)

    at = 0
    for section, first, total_label in _TABLES:
        header = _find(lines, rf"^{re.escape(first)}\s{{2,}}\S", at)
        table = None if header is None else _table(lines, header, total_label)
        if table is None:
            # Its closing line alone says the table is there, unread.
            closing = _find(lines, rf"^{re.escape(total_label)}(\s{{2,}}|$)")
            if closing is not None:
                out["unreadable"][section] = [lines[closing].strip()]
            continue
        at = table["end"]
        out["totals"][section] = [number(t) if t.endswith("%") else money(t)
                                  for t in table["total"]] \
            if table["total"] is not None else None
        out["unreadable"][section] = table["unreadable"]
        if section == HOLDINGS:
            out["holdings"] = [_holding(r, table["first"])
                               for r in table["rows"]]
        else:
            out["movements"][section] = [_movement(r, table["first"])
                                         for r in table["rows"]]

    holdings_total = out["totals"].get(HOLDINGS)
    out["total_securities"] = holdings_total[0] if holdings_total else None
    out["cash_balance"] = _labeled(text, "Brokerage Cash Balance")
    out["total_priced_portfolio"] = _labeled(text, "Total Priced Portfolio")
    return out


def parse_statement_pdf(path: Path | str) -> dict | None:
    """:func:`parse_statement_text` of a statement PDF. Raises
    pdftotext.ExtractionError (pdftotext.ToolMissing without the tool)."""
    return parse_statement_text(pdftotext.layout_text(path, timeout=60))


def problems(parsed: dict) -> list[str]:
    """The checks a parse fails, as a list naming each by its figures'
    names, never an amount. Empty when the parse can be kept."""
    out: list[str] = []
    if parsed["period_start"] is None or parsed["period_end"] is None:
        out.append("the period does not read")
    for section, lines in parsed["unreadable"].items():
        if lines:
            out.append(f"{section}: {len(lines)} line(s) do not read")

    adds_up = statement.identity_problems
    summary = parsed[ACCOUNT_SUMMARY]
    if not summary:
        out.append("no account summary")
    net = summary.get("Net Account Balance", (None, None))
    securities = summary.get("Total Securities", (None, None))
    value = summary.get("Portfolio Value", (None, None))
    if (net[0], securities[0], value[0]) != (None, None, None):
        # An account with no opening balance at all is new.
        out += adds_up("account summary, opening balances",
                       (net[0], securities[0]), value[0])
    out += adds_up("account summary, closing balances",
                   (net[1], securities[1]), value[1])

    total = parsed["total_securities"]
    out += adds_up("holdings, market values",
                   (h["market_value"] for h in parsed["holdings"]), total)
    out += adds_up("holdings, securities and cash",
                   (total, parsed["cash_balance"]),
                   parsed["total_priced_portfolio"])
    if total != securities[1] or \
            parsed["total_priced_portfolio"] != value[1]:
        out.append("holdings: the totals differ from the account summary")
    if any(h["market_value"] and None in (h["quantity"], h["price"])
           for h in parsed["holdings"]):
        out.append("holdings: a quantity or price is missing")

    for section, rows in parsed["movements"].items():
        printed = parsed["totals"].get(section)
        if printed is None or len(printed) != 2:
            out.append(f"{section}: no total line")
            continue
        for column, stated in zip(("debit", "credit"), printed, strict=True):
            out += adds_up(f"{section}, {column}s",
                           (r[column] or Decimal(0) for r in rows), stated)

    # A statement without the activity table says that no cash moved.
    moved = parsed["totals"].get(ACTIVITY, (Decimal(0), Decimal(0)))
    if moved is not None and len(moved) == 2 and \
            None not in (net[1], *moved):
        out += adds_up("opening net balance and activity",
                       (net[0] or Decimal(0), -moved[0], moved[1]), net[1])
    return out
