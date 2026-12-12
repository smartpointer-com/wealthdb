"""The monthly statement of a Trump account, read from its PDF.

A statement covers one account and one month (DESIGN.md §E). Its text, as
`pdftotext -layout` prints it, carries on the first page the masked
account number and the period:

    Trump Account #: ********1234
    ...                                         11/01/2026 to 11/30/2026

then three summary blocks, each a label with two figures:

    Account Summary            Opening Balance   Closing Balance
    Net Account Balance                    N/A         $1,000.00
    Total Securities                       N/A             $0.00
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

The parse keeps every figure as the printed text read into a Decimal.
:func:`problems` is the import gate: a statement whose own arithmetic does
not hold was misread, and nothing of it is kept. The checks are the
summary's (securities plus net balance is the portfolio value), the
holdings' (their values add up to the total securities, and with the cash
to the total priced portfolio), each table's (its rows add up to its
total), and the cash's (the opening net balance plus the credits less the
debits is the closing one).
"""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from collectorkit import pdftotext

_PERIOD_RE = re.compile(r"(\d\d/\d\d/\d{4}) to (\d\d/\d\d/\d{4})")
_ACCOUNT_RE = re.compile(r"Trump Account #:\s*\*+(\d{4})\b")
# A money figure: "$1,234.56", with a minus sign or in parentheses when
# negative.
_MONEY = r"\(?-?\$-?[\d,]+\.\d{2}\)?"
_FIGURE = rf"(N/A|{_MONEY})"
_SUMMARY_ROW_RE = re.compile(
    rf"^\s*(\S.*?\S)\s{{2,}}{_FIGURE}\s+{_FIGURE}\s*$")
# A figure: money, a percentage or a date. A column of figures can sit
# one space from the next, so a figure is always a cell of its own.
_FIGURE_RE = re.compile(rf"{_MONEY}|-?[\d,.]+%|\d\d/\d\d/\d{{4}}")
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
_MONEY_COLUMNS = {"Price", "Mkt Value", "Debit", "Credit"}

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
    """A printed quantity or percentage as a Decimal, or None."""
    if not text:
        return None
    try:
        return Decimal(text.replace(",", "").rstrip("%"))
    except InvalidOperation:
        return None


def _day(text: str | None) -> date | None:
    try:
        return datetime.strptime(text, "%m/%d/%Y").date() if text else None
    except ValueError:
        return None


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


def _summary(lines: list[str], header: int, start: int, end: int | None,
             ) -> dict[str, tuple[Decimal | None, Decimal | None]] | None:
    """The rows of a summary block that starts after line `header`, read
    in the columns `start` to `end` of each line. The block ends at the
    first line those columns hold that is no summary row. None when a row
    repeats a label: two rows of one name cannot both be kept."""
    rows: dict[str, tuple[Decimal | None, Decimal | None]] = {}
    for line in lines[header + 1:]:
        part = line[start:end]
        if not part.strip():
            continue
        m = _SUMMARY_ROW_RE.match(part)
        if m is None:
            break
        if m[1] in rows:
            return None
        rows[m[1]] = (money(m[2]), money(m[3]))
    return rows


def _find(lines: list[str], pattern: str, start: int = 0) -> int | None:
    for i in range(start, len(lines)):
        if re.search(pattern, lines[i]):
            return i
    return None


def _table(lines: list[str], header: int, total_label: str) -> dict:
    """The table whose header is line `header`: its rows as dicts by
    column name, the figures of its closing line, and its unreadable
    lines. A row is unreadable when two of its cells fall in one column.
    The table ends at its total line; without one, every line after the
    header is read and `total` is None."""
    columns = _cells(lines[header])
    names = [name for _, name in columns]
    rows: list[dict] = []
    unreadable: list[str] = []
    total = None
    for line in lines[header + 1:]:
        if not line.strip() or _PAGE_RE.match(line) or \
                line.strip().startswith("These transactions"):
            continue
        cells = _cells(line)
        if cells and cells[0][1] == total_label:
            total = [text for _, text in cells[1:]]
            break
        if [text for _, text in cells] == names:
            continue                        # the header again, on a new page
        row: dict[str, str] = {}
        for at, text in cells:
            column = max((i for i, (start, _) in enumerate(columns)
                          if start <= at + _COLUMN_SLACK), default=0)
            name = names[column]
            if name in row:
                unreadable.append(line.strip())
                break
            row[name] = text
        else:
            rows.append(row)
    return {"columns": names, "rows": rows, "total": total,
            "unreadable": unreadable}


def _holding(row: dict, columns: list[str]) -> dict:
    return {
        "description": row.get(columns[0]),
        "symbol": row.get("Sym/Cusip"),
        "acct_type": row.get("Acct Type"),
        "quantity": number(row.get("Qty")),
        "price": money(row.get("Price")),
        "market_value": money(row.get("Mkt Value")),
        "portfolio_pct": number(row.get("% of Total Portfolio")),
    }


def _movement(row: dict, columns: list[str]) -> dict:
    return {
        "description": row.get(columns[0]),
        "symbol": row.get("Symbol"),
        "acct_type": row.get("Acct Type"),
        "transaction": row.get("Transaction"),
        "date": _day(row.get("Date") or row.get("Trade Date")
                     or row.get("Record Date")),
        "settle_date": _day(row.get("Settle Date")),
        "quantity": number(row.get("Qty")),
        "price": money(row.get("Price")),
        "debit": money(row.get("Debit")),
        "credit": money(row.get("Credit")),
    }


def _labeled(text: str, label: str) -> Decimal | None:
    m = re.search(rf"^\s*{re.escape(label)}\s+({_MONEY})", text, re.M)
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
    - unreadable: per table, the lines the parse could not place.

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
        side = lines[i].find("Portfolio Allocation")
        out[ACCOUNT_SUMMARY] = _summary(lines, i, 0, side if side > 0 else None)
    if (i := _find(lines, r"Income and Expense Summary")) is not None:
        split = lines[i].find("Contribution Summary")
        out[INCOME] = _summary(lines, i, 0, split if split > 0 else None)
        if split > 0:
            out[CONTRIBUTIONS] = _summary(lines, i, split, None)

    at = 0
    for section, first, total_label in _TABLES:
        header = _find(lines, rf"^{re.escape(first)}\s{{2,}}\S", at)
        if header is None:
            continue
        table = _table(lines, header, total_label)
        at = header + 1
        out["totals"][section] = [money(t) if not t.endswith("%") else number(t)
                                  for t in table["total"]] \
            if table["total"] is not None else None
        out["unreadable"][section] = table["unreadable"]
        if section == HOLDINGS:
            out["holdings"] = [_holding(r, table["columns"])
                               for r in table["rows"]]
        else:
            out["movements"][section] = [_movement(r, table["columns"])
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


def _sum(values) -> Decimal | None:
    values = list(values)
    if any(v is None for v in values):
        return None
    return sum(values, Decimal(0))


def problems(parsed: dict) -> list[str]:
    """The checks a parse fails, as a list naming each by its figures'
    names, never an amount. Empty when the parse can be kept."""
    out: list[str] = []
    if parsed["period_start"] is None or parsed["period_end"] is None:
        out.append("the period does not read")
    if not parsed[ACCOUNT_SUMMARY]:
        out.append("no account summary")
    for section, lines in parsed["unreadable"].items():
        if lines:
            out.append(f"{section}: {len(lines)} line(s) do not read")
    for name in (INCOME, CONTRIBUTIONS, ACCOUNT_SUMMARY):
        if parsed[name] is None:
            out.append(f"{name}: a label prints twice")

    summary = parsed[ACCOUNT_SUMMARY] or {}
    net = summary.get("Net Account Balance", (None, None))
    securities = summary.get("Total Securities", (None, None))
    value = summary.get("Portfolio Value", (None, None))
    for side, name in ((1, "closing"), (0, "opening")):
        if side == 0 and net[0] is None and securities[0] is None \
                and value[0] is None:
            continue                        # no opening balance: a new account
        if None in (net[side], securities[side], value[side]) or \
                net[side] + securities[side] != value[side]:
            out.append(f"account summary: the {name} balances do not add up")

    held = _sum(h["market_value"] for h in parsed["holdings"])
    total = parsed["total_securities"]
    if held is None or total is None or held != total:
        out.append("holdings: the values do not add up to the total securities")
    if None in (total, parsed["cash_balance"],
                parsed["total_priced_portfolio"]) or \
            total + parsed["cash_balance"] != parsed["total_priced_portfolio"]:
        out.append("holdings: securities and cash do not add up to the total "
                   "priced portfolio")
    if total != securities[1] or \
            parsed["total_priced_portfolio"] != value[1]:
        out.append("holdings: the totals differ from the account summary")

    for section, rows in parsed["movements"].items():
        printed = parsed["totals"].get(section)
        if printed is None or len(printed) != 2:
            out.append(f"{section}: no total line")
            continue
        for column, stated in zip(("debit", "credit"), printed, strict=True):
            summed = _sum(r[column] or Decimal(0) for r in rows)
            if summed != stated:
                out.append(f"{section}: the {column}s do not add up")

    activity = parsed["movements"].get(ACTIVITY)
    printed = parsed["totals"].get(ACTIVITY)
    if activity is not None and printed and len(printed) == 2 and \
            None not in (net[1], *printed):
        opening = net[0] if net[0] is not None else Decimal(0)
        if opening - printed[0] + printed[1] != net[1]:
            out.append("activity: the opening net balance and the activity "
                       "do not give the closing one")
    return out
