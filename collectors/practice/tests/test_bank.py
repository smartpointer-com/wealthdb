"""The practice bank's books: invented, and the same for a given day.

The generator reads no clock. These tests name "today" and hold the
statement to its own arithmetic: balances fold the transactions, a
position's value is its units at the day's price, and a later day's
statement agrees with an earlier one wherever both show a day.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import date, timedelta

import pytest

import bank

TODAY = date(2026, 3, 10)
# The SHA-256 of the statement of TODAY (test_the_books_do_not_move).
DIGEST = "8b656ae31f6cebfd2b248e41a515b23fc169e7ad5c29d8d72f5218602f544250"


def _fresh(today: date, since: date | None = None) -> bank.Statement:
    """The statement, computed with no price remembered from a call
    before."""
    bank._WALKS.clear()
    return bank.statement(today, since)


def test_a_statement_shows_a_year_up_to_yesterday():
    s = bank.statement(TODAY)
    assert s.as_of == date(2026, 3, 9)
    assert s.since == TODAY - timedelta(days=bank.HISTORY_DAYS)
    days = {b.day for b in s.balances}
    assert min(days) == s.since and max(days) == s.as_of
    assert len(days) == bank.HISTORY_DAYS
    assert all(s.since <= t.day <= s.as_of for t in s.transactions)


def test_the_same_day_gives_the_same_statement():
    assert _fresh(TODAY) == _fresh(TODAY)


def test_the_books_do_not_move():
    """A change to the generator that moves a figure moves this digest.
    Silver built from earlier downloads then disagrees with a new one, so
    such a change is made on purpose, with the digest."""
    s = _fresh(TODAY)
    text = repr((s.transactions, s.balances, s.positions))
    assert hashlib.sha256(text.encode()).hexdigest() == DIGEST


def test_a_later_day_agrees_and_adds_days():
    early, late = _fresh(TODAY), _fresh(TODAY + timedelta(days=5))
    shared = late.since
    for name in ("transactions", "balances", "positions"):
        before = [r for r in getattr(early, name) if r.day >= shared]
        after = [r for r in getattr(late, name) if r.day <= early.as_of]
        assert before == after, name
    assert {b.day for b in late.balances if b.day > early.as_of} == {
        early.as_of + timedelta(days=n) for n in range(1, 6)}
    assert any(t.day > early.as_of for t in late.transactions)


def test_since_bounds_the_statement_and_stops_at_the_year():
    since = TODAY - timedelta(days=30)
    s = bank.statement(TODAY, since)
    assert s.since == since
    assert min(t.day for t in s.transactions) >= since
    whole = bank.statement(TODAY, date(1990, 1, 1))
    assert whole.since == TODAY - timedelta(days=bank.HISTORY_DAYS)
    # A window that starts after yesterday still shows yesterday.
    assert bank.statement(TODAY, TODAY + timedelta(days=3)).since == date(2026, 3, 9)


def test_no_statement_before_the_first_day():
    with pytest.raises(ValueError):
        bank.statement(bank.EPOCH)
    assert bank.statement(bank.EPOCH + timedelta(days=1)).as_of == bank.EPOCH


def test_each_balance_folds_the_days_transactions():
    s = bank.statement(TODAY)
    moved = defaultdict(int)
    for t in s.transactions:
        moved[(t.account, t.day)] += t.amount
    last = {}
    for b in s.balances:
        if b.account in last:
            assert b.amount - last[b.account] == moved[(b.account, b.day)], b
        last[b.account] = b.amount
    assert all(b.amount > 0 for b in s.balances)


def test_positions_hold_what_was_bought_at_the_days_price():
    s = bank.statement(TODAY)
    bought = defaultdict(int)
    paid = defaultdict(int)
    for t in s.transactions:
        if t.type == bank.BUY:
            assert t.amount == -t.quantity * t.price
            assert t.price == bank.price(bank.BY_SYMBOL[t.security], t.day)
            bought[(t.security, t.day)] += t.quantity
            paid[(t.security, t.day)] += -t.amount
    last = {}
    for p in s.positions:
        assert p.value == p.quantity * p.price
        if p.security in last:
            assert p.quantity - last[p.security].quantity == bought[(p.security, p.day)]
            assert p.cost - last[p.security].cost == paid[(p.security, p.day)]
        last[p.security] = p
    assert len(bought) >= 10


def test_a_weekend_keeps_fridays_price():
    friday = date(2026, 3, 6)
    for s in bank.SECURITIES:
        assert bank.price(s, friday + timedelta(days=2)) == bank.price(s, friday)
        assert bank.price(s, friday + timedelta(days=3)) != bank.price(s, friday)


def test_a_transfer_leaves_one_account_and_reaches_the_other():
    s = bank.statement(TODAY)
    out = {(t.day, -t.amount) for t in s.transactions
           if t.type == bank.TRANSFER and t.account == bank.CHECKING}
    into = {(t.day, t.amount) for t in s.transactions
            if t.type == bank.TRANSFER and t.account == bank.INVESTMENT}
    assert out == into and len(out) == 12


def test_the_reports_have_rows_to_show():
    s = bank.statement(TODAY)
    by_type = defaultdict(list)
    for t in s.transactions:
        by_type[(t.account, t.type)].append(t)
    assert len(by_type[(bank.CHECKING, bank.DEPOSIT)]) == 12
    assert all(t.amount == bank.SALARY and t.category == "Salary"
               for t in by_type[(bank.CHECKING, bank.DEPOSIT)])
    assert len(by_type[(bank.CHECKING, bank.INTEREST)]) == 12
    assert len(by_type[(bank.INVESTMENT, bank.DIVIDEND)]) == 12
    assert all(t.amount > 0 for t in by_type[(bank.INVESTMENT, bank.DIVIDEND)])
    payments = by_type[(bank.CHECKING, bank.PAYMENT)]
    assert all(t.amount < 0 for t in payments)
    assert {t.category for t in payments} | {"Salary", "Interest"} == set(bank.CATEGORIES)


def test_every_row_has_its_own_id_and_its_order():
    s = bank.statement(TODAY)
    assert len({t.id for t in s.transactions}) == len(s.transactions)
    seen = defaultdict(list)
    for t in s.transactions:
        seen[(t.account, t.day)].append(t.seq)
    assert all(seqs == list(range(len(seqs))) for seqs in seen.values())


def test_every_name_says_it_is_invented():
    assert bank.BANK == "Practice Bank"
    for s in bank.SECURITIES:
        assert s.name.startswith("Practice ") and s.symbol.startswith("PB-")
    for t in bank.statement(TODAY).transactions:
        assert not t.payee or t.payee.startswith("Practice ")
        assert t.account in (bank.CHECKING, bank.INVESTMENT)
    assert bank.CHECKING.startswith("practice-")
    assert bank.INVESTMENT.startswith("practice-")


def test_an_amount_prints_with_two_places():
    assert bank.decimal(123450) == "1234.50"
    assert bank.decimal(-5) == "-0.05"
    assert bank.decimal(0) == "0.00"

