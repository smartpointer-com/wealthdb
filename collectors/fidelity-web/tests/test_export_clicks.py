"""The export clicks of the positions and activity pages. A click that
starts no download is reported as such, and no other control is clicked
after it: another selector can name the same control. A fake page
stands in for Playwright.
"""

from __future__ import annotations

import contextlib
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402


class FakeLocator:
    def __init__(self, page, sel):
        self.page, self.sel = page, sel

    @property
    def first(self):
        return self

    def count(self):
        return 1 if self.sel in self.page.present else 0

    def is_visible(self, timeout=None):
        return True

    def click(self, timeout=None):
        self.page.clicks.append(self.sel)

    def evaluate(self, js, *args):
        if "b.click()" in js:
            self.page.clicks.append(self.sel)
        return False                 # the Download trigger is not busy


class FakePage:
    """A page showing the controls in ``present``. A click starts a
    download only when ``downloads`` is True."""

    def __init__(self, present, downloads=False):
        self.present, self.downloads = set(present), downloads
        self.clicks = []

    def locator(self, sel):
        return FakeLocator(self, sel)

    @contextlib.contextmanager
    def expect_download(self, timeout=None):
        info = types.SimpleNamespace(value="the download")
        yield info
        if not self.downloads:
            raise TimeoutError('Timeout 30000ms exceeded while waiting for '
                               'event "download"')


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(download.time, "sleep", lambda s: None)
    monkeypatch.setattr(download, "capture", lambda *a, **k: None)


POSITIONS_ITEMS = ("role=menuitem[name=/download/i]",
                   "[role=menuitem]:has-text('Download')")


def test_a_positions_click_that_starts_no_download_says_so():
    page = FakePage(POSITIONS_ITEMS)
    with pytest.raises(RuntimeError, match="started no download"):
        download._click_positions_download(page, None, "summary")
    assert page.clicks == [POSITIONS_ITEMS[0]]


def test_a_positions_click_that_downloads_returns_it():
    page = FakePage(POSITIONS_ITEMS, downloads=True)
    assert download._click_positions_download(
        page, None, "summary") == "the download"
    assert page.clicks == [POSITIONS_ITEMS[0]]


def test_no_positions_item_is_named_as_missing():
    with pytest.raises(RuntimeError) as e:
        download._click_positions_download(FakePage(()), None, "summary")
    assert str(e.value) == "no Download menuitem in positions kebab"


ACTIVITY_TRIGGER = "button[aria-label='Download']"
ACTIVITY_ITEMS = (download.SEL_ACTIVITY_CSV_SELECTORS[0],
                  "#downloadContent button:has-text('CSV')")


def test_an_activity_click_that_starts_no_download_says_so():
    page = FakePage({ACTIVITY_TRIGGER, download.SEL_ACTIVITY_CSV_ITEM,
                     *ACTIVITY_ITEMS})
    with pytest.raises(RuntimeError, match="started no download"):
        download._click_activity_download(page, None, "w1")
    assert page.clicks == [ACTIVITY_TRIGGER, ACTIVITY_ITEMS[0]]


def test_no_activity_item_is_named_as_missing():
    # The popover opened, and none of the items in it matches.
    page = FakePage({ACTIVITY_TRIGGER, download.SEL_ACTIVITY_CSV_ITEM})
    with pytest.raises(RuntimeError) as e:
        download._click_activity_download(page, None, "w1")
    assert str(e.value) == "no CSV item in activity Download popover"
