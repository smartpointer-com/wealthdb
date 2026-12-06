"""What the collector and the engine must agree on, held together.

- The engine files the checking account's rows by the bank's category
  (wealthdb/internal/spending/vocab_practice.go). Every category the bank
  writes has a reading there.
- Every word the adapter reads as a kind of transaction or of fund
  (wealthdb/internal/silver/practice/classmap.go) is one the bank writes,
  and the adapter has a word for each account type the bank writes.

shared/collectorkit/tests/test_go_schema_copies.py holds the adapter's
copy of the silver schema to migrations/. The engine's tree is not part
of an installed copy; there these tests are skipped.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import bank
import download

COLLECTOR = Path(__file__).resolve().parent.parent
ENGINE = COLLECTOR.parent.parent / "wealthdb" / "internal"
GO_VOCABULARY = ENGINE / "spending" / "vocab_practice.go"
GO_CLASSMAP = ENGINE / "silver" / "practice" / "classmap.go"

pytestmark = pytest.mark.skipif(not ENGINE.is_dir(),
                                reason="no engine tree beside the collector")


def _go_map_keys(text: str, name: str) -> set[str]:
    """The string keys of the Go map literal `name` in `text`."""
    body = re.search(rf"\b{name} = map\[string\][^{{]*\{{(.*?)\n\}}", text,
                     re.S)
    assert body, f"no map {name}"
    return set(re.findall(r'^\s*"([^"]+)":', body.group(1), re.M))


def test_every_category_has_a_reading_in_the_engine():
    text = GO_VOCABULARY.read_text(encoding="utf-8")
    spending = _go_map_keys(text, "practiceCategories")
    income = _go_map_keys(text, "practiceIncomeCategories")
    assert spending | income == set(bank.CATEGORIES)
    assert income == {"Salary", "Interest"}
    assert not spending & income


def test_the_adapter_reads_the_words_the_bank_writes():
    text = GO_CLASSMAP.read_text(encoding="utf-8")
    assert _go_map_keys(text, "txKinds") == {
        bank.DEPOSIT, bank.PAYMENT, bank.INTEREST, bank.BUY, bank.DIVIDEND}
    assert f'"{bank.TRANSFER}"' in text
    account_types = set(re.findall(r'^\s*type\w+\s*=\s*"([^"]+)"', text,
                                   re.M))
    assert {kind for _, kind in download.ACCOUNT_NAMES.values()} <= account_types
    assert _go_map_keys(text, "fundTaxonomy") == {s.kind for s in bank.SECURITIES}
