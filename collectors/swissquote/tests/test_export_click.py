"""
The positions Export click: one that times out logs what stands in its
way (collectorkit.clickdiag), since the error guard cuts Playwright's
own call log, and still fails the run.

Run from the repo root inside the container:
    python3 -m unittest discover tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from playwright.sync_api import TimeoutError as PWTimeout  # noqa: E402

import download  # noqa: E402  (imports playwright + collectorkit; present in image)


class _Button:
    """The Export button: its click times out; the page names a cover."""

    def __init__(self):
        self.clicks = 0

    def click(self):
        self.clicks += 1
        raise PWTimeout("Timeout 60000ms exceeded.")

    def count(self):
        return 1

    @property
    def first(self):
        return self

    def evaluate(self, js, timeout=None):
        return "button#export is covered by div.guide-layer"


class _Download:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Page:
    def __init__(self):
        self.button = _Button()

    def evaluate(self, js, arg=None):  # dismiss_guide_overlays
        return 0

    def locator(self, selector):
        return self.button

    def expect_download(self, timeout=None):
        return _Download()


class ExportClickTests(unittest.TestCase):
    def test_a_click_that_times_out_says_what_covers_the_button(self):
        page = _Page()
        with self.assertLogs(download.log, level="ERROR") as logs, \
                self.assertRaises(PWTimeout):
            download.export_positions(page, Path("/nonexistent"))
        self.assertEqual(page.button.clicks, 1)
        self.assertIn("is covered by div.guide-layer", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
