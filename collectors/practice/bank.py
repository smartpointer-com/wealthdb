"""The practice bank: two invented accounts, generated in code.

Nothing here is read from anywhere, and no name is a real one. Every
figure is a function of the seed and the calendar day, in whole cents, so
a day's statement is the same on every computer and on every run. The
caller names "today"; nothing here reads a clock.

The bank keeps its books from EPOCH. A statement shows the last
HISTORY_DAYS of them, up to the day before "today": a later day's
statement agrees with an earlier one on every day both show, and adds the
days between.

- A checking account: a salary, rent, bills, card payments, interest and
  a monthly transfer to the investment account.
- An investment account: four funds held from EPOCH, one purchase a month
  from the transfer, a dividend a quarter, and the cash left over.
"""
from __future__ import annotations

import calendar
import hashlib
from dataclasses import dataclass, field
from datetime import date, timedelta

BANK = "Practice Bank"
SEED = "wealthdb-practice-bank"

# The first day of the bank's books, and how far back a statement reaches.
EPOCH = date(2024, 1, 1)
HISTORY_DAYS = 365

CHECKING = "practice-checking"
INVESTMENT = "practice-investment"

# The bank's own words for what a transaction is.
DEPOSIT = "Deposit"
PAYMENT = "Payment"
TRANSFER = "Transfer"
INTEREST = "Interest"
BUY = "Buy"
DIVIDEND = "Dividend"

# The checking account's balance at EPOCH, and the investment account's
# cash, in cents.
OPENING_CASH = {CHECKING: 400_000, INVESTMENT: 50_000}

SALARY = 480_000
# The monthly transfer to the investment account, and so the most a
# month's purchase costs.
SAVINGS = 100_000


@dataclass(frozen=True)
class Security:
    """One of the bank's funds.

    `price` is the EPOCH price in cents. A business day moves the price by
    `drift` and by up to `swing` either way, both in millionths of the
    price. `dividend` is a year's dividend in ten-thousandths of the
    price; 0 pays none. `opening` is the units held at EPOCH.
    """
    symbol: str
    name: str
    kind: str
    price: int
    drift: int
    swing: int
    dividend: int
    opening: int


SECURITIES = (
    Security("PB-WORLD", "Practice World Equity Fund", "Equity fund",
             10_000, 300, 9_000, 180, 60),
    Security("PB-BOND", "Practice Bond Fund", "Bond fund",
             5_000, 120, 2_000, 320, 80),
    Security("PB-HOMES", "Practice Property Fund", "Property fund",
             8_000, 200, 6_000, 260, 25),
    Security("PB-GOLD", "Practice Gold Fund", "Gold fund",
             6_000, 250, 7_000, 0, 20),
)
BY_SYMBOL = {s.symbol: s for s in SECURITIES}

# (day of the month, description, payee, category, least, most): the
# payments that leave the checking account once a month, in cents. One
# whose least and most differ varies month by month.
MONTHLY_BILLS = (
    (1, "Rent", "Practice Homes", "Rent", 185_000, 185_000),
    (3, "Monthly pass", "Practice Transit", "Public transport", 8_500, 8_500),
    (5, "Electricity bill", "Practice Power", "Electricity", 6_200, 9_800),
    (8, "Phone and internet", "Practice Telecom", "Phone and internet",
     5_990, 5_990),
    (12, "Insurance premium", "Practice Insurance", "Insurance",
     31_000, 31_000),
    (15, "Subscription", "Practice Streaming", "Streaming", 1_290, 1_290),
    (18, "Membership", "Practice Gym", "Gym", 4_500, 4_500),
)

# Every category the checking account's rows carry. The engine's reading
# of each is in wealthdb/internal/spending/vocab_practice.go; a test holds
# the two lists together.
CATEGORIES = tuple(sorted(
    {bill[3] for bill in MONTHLY_BILLS}
    | {"Groceries", "Restaurants", "Salary", "Interest"}))


@dataclass(frozen=True)
class Transaction:
    """One row of an account's history. `amount` is in cents, signed from
    the account's side. `seq` orders the rows of one account on one day.
    A purchase names its fund, the units and the price in cents; a
    dividend names its fund."""
    id: str
    account: str
    day: date
    seq: int
    type: str
    description: str
    amount: int
    payee: str = ""
    category: str = ""
    security: str = ""
    quantity: int = 0
    price: int = 0


@dataclass(frozen=True)
class Position:
    """One fund in the investment account at a day's close: the units, the
    day's price, their value and what they cost, in cents."""
    day: date
    account: str
    security: str
    quantity: int
    price: int
    value: int
    cost: int


@dataclass(frozen=True)
class Balance:
    """An account's cash at a day's close, in cents."""
    day: date
    account: str
    amount: int


@dataclass
class Statement:
    """What the bank exports on one day: the days `since` to `as_of`."""
    since: date
    as_of: date
    transactions: list[Transaction] = field(default_factory=list)
    balances: list[Balance] = field(default_factory=list)
    positions: list[Position] = field(default_factory=list)


def _draw(*parts: object) -> int:
    """A whole number that depends on the seed and `parts` alone."""
    text = "|".join(str(p) for p in (SEED, *parts))
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")


def _between(least: int, most: int, *parts: object) -> int:
    return least + _draw(*parts) % (most - least + 1)


def _is_business_day(day: date) -> bool:
    return day.weekday() < 5


def _business_day_before(day: date) -> date:
    """`day`, or the last business day before it."""
    while not _is_business_day(day):
        day -= timedelta(days=1)
    return day


def _business_day_after(day: date) -> date:
    """`day`, or the first business day after it."""
    while not _is_business_day(day):
        day += timedelta(days=1)
    return day


# Each fund's price on every day from EPOCH, in hundredths of a cent, as
# far as a call has asked so far.
_WALKS: dict[str, list[int]] = {}


def price(security: Security, day: date) -> int:
    """The fund's price at the close of `day`, in cents. A weekend keeps
    Friday's price."""
    index = (day - EPOCH).days
    if index < 0:
        raise ValueError(f"{day} is before the bank's first day, {EPOCH}")
    walk = _WALKS.setdefault(security.symbol, [security.price * 100])
    while len(walk) <= index:
        at = EPOCH + timedelta(days=len(walk))
        last = walk[-1]
        if _is_business_day(at):
            move = security.drift + _between(
                -security.swing, security.swing, "price", security.symbol, at)
            last = last * (1_000_000 + move) // 1_000_000
        walk.append(last)
    return (walk[index] + 50) // 100


def _checking_rows(day: date) -> list[tuple]:
    """The checking account's rows of `day`, in the bank's order, each
    (slot, type, description, payee, category, amount)."""
    rows = []
    last_day = calendar.monthrange(day.year, day.month)[1]
    if day == _business_day_before(day.replace(day=25)):
        rows.append(("salary", DEPOSIT, "Salary", "Practice Employer",
                     "Salary", SALARY))
    for on, description, payee, category, least, most in MONTHLY_BILLS:
        if day.day == on:
            rows.append((category.lower().replace(" ", "-"), PAYMENT,
                         description, payee, category,
                         -_between(least, most, "bill", category, day)))
    if day.weekday() in (1, 5):
        rows.append(("groceries", PAYMENT, "Card payment", "Practice Market",
                     "Groceries", -_between(3_800, 12_500, "groceries", day)))
    if _draw("eats out", day) % 6 == 0:
        payee = ("Practice Diner", "Practice Cafe")[_draw("where", day) % 2]
        rows.append(("restaurant", PAYMENT, "Card payment", payee,
                     "Restaurants", -_between(1_600, 7_200, "restaurant", day)))
    if day.day == 26:
        rows.append(("transfer", TRANSFER, "To investment account", "", "",
                     -SAVINGS))
    if day.day == last_day:
        rows.append(("interest", INTEREST, "Interest", BANK, "Interest",
                     _between(90, 260, "interest", day)))
    return rows


def _months_since_epoch(day: date) -> int:
    return (day.year - EPOCH.year) * 12 + day.month - EPOCH.month


def _purchase_of(day: date) -> Security | None:
    """The fund bought on `day`: one a month, each fund in turn, on the
    28th or the first business day after it."""
    for back in range(3):
        start = day - timedelta(days=back)
        if start.day == 28 and _business_day_after(start) == day:
            return SECURITIES[_months_since_epoch(start) % len(SECURITIES)]
    return None


def _post(rows: list[Transaction], cash: dict[str, int], day: date,
          account: str, slot: str, kind: str, description: str, amount: int,
          **more) -> None:
    """Add one row to `rows`, the rows of `day` so far, and move the
    account's cash by its amount. `slot` names the row among the day's."""
    seq = sum(1 for r in rows if r.account == account)
    rows.append(Transaction(
        id=f"{account}:{day.isoformat()}:{slot}", account=account, day=day,
        seq=seq, type=kind, description=description, amount=amount, **more))
    cash[account] += amount


def _books(through: date):
    """Walk the bank's books from EPOCH to `through`, yielding for each
    day (day, its transactions, cash by account, units by fund, cost by
    fund) at the day's close. The three mappings are the walk's own: read
    them before the next step."""
    cash = dict(OPENING_CASH)
    units = {s.symbol: s.opening for s in SECURITIES}
    cost = {s.symbol: s.opening * s.price for s in SECURITIES}
    day = EPOCH
    while day <= through:
        rows: list[Transaction] = []
        for slot, kind, description, payee, category, amount in _checking_rows(day):
            _post(rows, cash, day, CHECKING, slot, kind, description, amount,
                  payee=payee, category=category)
        if day.day == 26:
            _post(rows, cash, day, INVESTMENT, "transfer", TRANSFER,
                  "From checking account", SAVINGS)
        bought = _purchase_of(day)
        if bought is not None:
            at = price(bought, day)
            count = SAVINGS // at
            _post(rows, cash, day, INVESTMENT, "buy", BUY,
                  f"Buy {bought.name}", -count * at, security=bought.symbol,
                  quantity=count, price=at)
            units[bought.symbol] += count
            cost[bought.symbol] += count * at
        if day.day == 15 and day.month % 3 == 0:
            for s in SECURITIES:
                if s.dividend:
                    each = price(s, day) * s.dividend // 40_000
                    _post(rows, cash, day, INVESTMENT,
                          f"dividend-{s.symbol.lower()}", DIVIDEND,
                          f"Dividend {s.name}", units[s.symbol] * each,
                          security=s.symbol)
        yield day, rows, cash, units, cost
        day += timedelta(days=1)


def statement(today: date, since: date | None = None) -> Statement:
    """The bank's export on `today`: every transaction, and each day's
    closing balances and positions, from `since` to the day before
    `today`. `since` is moved up to the first day the bank still shows,
    HISTORY_DAYS before `today`; with none, the statement starts there.
    A `since` after yesterday shows yesterday alone."""
    as_of = today - timedelta(days=1)
    if as_of < EPOCH:
        raise ValueError(f"the practice bank has no data before {EPOCH}")
    floor = max(EPOCH, today - timedelta(days=HISTORY_DAYS))
    out = Statement(since=min(max(since or floor, floor), as_of), as_of=as_of)
    for day, rows, cash, units, cost in _books(as_of):
        if day < out.since:
            continue
        out.transactions.extend(rows)
        out.balances.extend(Balance(day, account, cash[account])
                            for account in (CHECKING, INVESTMENT))
        for s in SECURITIES:
            at = price(s, day)
            out.positions.append(Position(
                day, INVESTMENT, s.symbol, units[s.symbol], at,
                units[s.symbol] * at, cost[s.symbol]))
    return out


def decimal(cents: int) -> str:
    """Cents as the bank prints an amount: -1234.50."""
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"
