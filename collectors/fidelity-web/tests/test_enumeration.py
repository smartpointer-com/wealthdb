"""The account enumeration: which account-selector links it takes, and
what it says about the links it leaves out. A fake page stands in for
Playwright and answers the enumeration's script; the ids are invented.
"""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402

LINK = "ap143528-accounts-selector-account-link-"


class FakePage:
    """Answers the enumeration's script with ``answer`` and keeps the
    script it was sent."""

    def __init__(self, answer):
        self.answer = answer
        self.scripts = []

    def evaluate(self, js, *args):
        self.scripts.append(js)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _link_patterns():
    """The testid patterns of the enumeration's script, as Python
    regexes: JavaScript reads these the same way."""
    page = FakePage({"accounts": [], "unmatched": 0})
    download.enumerate_account_dimensions(page)
    (js,) = page.scripts
    patterns = re.findall(r"tid\.match\(\s*/(.+?)/\s*\)", js)
    assert len(patterns) == 2
    return [re.compile(p) for p in patterns]


def test_the_enumeration_takes_digits_and_one_leading_letter():
    for pattern in _link_patterns():
        for aid in ("100000001", "Z12345678", "7000001"):
            m = pattern.match(LINK + aid)
            assert m and m.group(1) == aid
        for aid in ("ZZ1234567", "z12345678", "12345678Z", ""):
            assert pattern.match(LINK + aid) is None


def test_links_of_no_known_form_are_counted_without_their_ids(caplog):
    accounts = [{"account_id": "100000001", "portfolio": "A",
                 "nickname": "Nick A"}]
    page = FakePage({"accounts": accounts, "unmatched": 2})
    with caplog.at_level(logging.WARNING):
        assert download.enumerate_account_dimensions(page) == accounts
    assert "2 account link(s)" in caplog.text
    assert "100000001" not in caplog.text


def test_every_link_of_a_known_form_says_nothing(caplog):
    page = FakePage({"accounts": [], "unmatched": 0})
    with caplog.at_level(logging.WARNING):
        assert download.enumerate_account_dimensions(page) == []
    assert caplog.text == ""


def test_a_script_that_fails_enumerates_nothing():
    page = FakePage(RuntimeError("synthetic failure"))
    assert download.enumerate_account_dimensions(page) == []
