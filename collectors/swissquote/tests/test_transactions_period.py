"""
The period steps of the walk, against a fake page: the transactions period
is set, read back and applied, with a warning where one of these does not
work; and the documents view counts as there when its default period lists
no document. Nothing is launched.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest
from playwright.sync_api import TimeoutError as PWTimeout

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402
import landmarks as sq  # noqa: E402

START, END = date(2025, 1, 1), date(2025, 3, 31)
DEFAULT = [["01", "03", "2025"], ["31", "03", "2025"]]


class _Apply:
    def __init__(self, page):
        self._page = page

    def is_enabled(self, timeout=None):
        if self._page.apply == "missing":
            raise PWTimeout("no Apply button")
        return self._page.apply != "disabled"

    def click(self, **_kwargs):
        if self._page.apply == "dead":
            raise PWTimeout("Timeout exceeded.")
        self._page.applied = [list(p) for p in self._page.pickers]


class _Page:
    """A page with two date pickers and an "Apply" button. `apply` is
    "ok", "disabled", "missing" or "dead"; `sticky` pickers keep their
    dates when set."""

    def __init__(self, apply="ok", sticky=False, pickers=DEFAULT):
        self.apply, self.sticky = apply, sticky
        self.pickers = [p and list(p) for p in pickers]
        self.applied = None

    def evaluate(self, js, arg=None):
        if js == download._READ_DATE_PICKER_JS:
            return self.pickers[arg]
        if isinstance(arg, dict) and not self.sticky:   # _set_date_picker
            self.pickers[arg["idx"]] = [arg["day"], arg["month"], arg["year"]]
        return 0

    def get_by_role(self, role, name):
        assert (role, name) == ("button", "Apply")
        return _Apply(self)

    def wait_for_load_state(self, *_args, **_kwargs):
        pass


def test_the_period_is_set_and_applied(caplog):
    page = _Page()
    assert download.apply_transactions_period(page, START, END) is True
    assert page.applied == [["01", "01", "2025"], ["31", "03", "2025"]]
    assert caplog.text == ""


@pytest.mark.parametrize("apply", ["disabled", "missing"])
def test_a_page_that_lists_the_period_already_gives_no_warning(caplog, apply):
    # Its "Apply" button can stay disabled: the period does not change.
    page = _Page(apply=apply,
                 pickers=[["1", "1", "2025"], ["31", "3", "2025"]])
    assert download.apply_transactions_period(page, START, END) is True
    assert page.applied is None
    assert page.pickers == [["01", "01", "2025"], ["31", "03", "2025"]]
    assert caplog.text == ""


@pytest.mark.parametrize("page, reason", [
    (_Page(sticky=True), "the date pickers do not read back as set"),
    (_Page(apply="disabled"), 'the "Apply" button is disabled'),
    (_Page(apply="missing"), 'the "Apply" button is missing or took no click'),
    (_Page(apply="dead"), 'the "Apply" button is missing or took no click'),
])
def test_a_period_that_may_not_be_applied_is_a_warning(caplog, page, reason):
    assert download.apply_transactions_period(page, START, END) is False
    (record,) = caplog.records
    assert record.levelname == "WARNING"
    assert "2025-01-01..2025-03-31 may not be applied" in record.getMessage()
    assert reason in record.getMessage()


def test_pickers_that_cannot_be_read_are_a_warning(caplog):
    page = _Page(sticky=True, pickers=[None, None])
    assert download.apply_transactions_period(page, START, END) is False
    assert "do not read back" in caplog.text


class _DocumentsPage:
    """The eBanking SPA on #documents, listing no document. `pickers` is
    the number of day inputs its Period filter shows."""

    def __init__(self, pickers: int):
        self._pickers = pickers

    def goto(self, *_args, **_kwargs):
        pass

    def wait_for_load_state(self, *_args, **_kwargs):
        pass

    def evaluate(self, _js):
        pass

    def wait_for_selector(self, selector, **_kwargs):
        assert selector == sq.DOC_ROW
        raise PWTimeout("Timeout exceeded.")

    def locator(self, selector):
        assert selector == sq.DATE_PICKER_DAY_INPUT
        page = self

        class _Inputs:
            def count(self):
                return page._pickers
        return _Inputs()


def test_a_documents_view_without_a_document_is_there():
    download.navigate_to_documents(_DocumentsPage(pickers=2))


def test_a_documents_view_that_did_not_render_fails():
    with pytest.raises(PWTimeout):
        download.navigate_to_documents(_DocumentsPage(pickers=0))
