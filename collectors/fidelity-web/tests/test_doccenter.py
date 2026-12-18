"""Unit tests for the document-center walk.

The doc center is API-driven: clicking a '(pdf)' row fires a POST whose
JSON response carries the PDF as base64, and the walk waits for that
response by predicate. Tax forms are served from a host other than the
one serving the page, so the browser preflights that URL — the
regression guarded here. A year the walk could not read is a gap of the
phase. Browserless: no live session, no Camoufox.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402

DOC_URL = ("https://dpservice.fidelity.com/retail-am-financialdoc/v1/"
           "financial-documents/download")


class FakeRequest:
    def __init__(self, method):
        self.method = method


class FakeResponse:
    def __init__(self, url, method="POST"):
        self.url = url
        self.request = FakeRequest(method)


def test_the_download_post_matches():
    assert download._is_docapi_download_response(FakeResponse(DOC_URL))


def test_the_cors_preflight_does_not_match():
    # The OPTIONS answers 200 with an empty body ahead of the real POST.
    # Taken for the response, it decodes to no PDF and the row fails as if
    # the endpoint had changed shape.
    assert not download._is_docapi_download_response(
        FakeResponse(DOC_URL, method="OPTIONS"))


def test_an_unrelated_response_does_not_match():
    assert not download._is_docapi_download_response(FakeResponse(
        "https://digitalservices.fidelity.com/navigate/ent-documentcenter/"
        "documents"))


def test_a_misshaped_response_is_not_a_match():
    # The predicate runs inside Playwright's matcher; raising there would
    # abort the wait rather than skip the response.
    class NoRequest:
        url = DOC_URL

    assert not download._is_docapi_download_response(NoRequest())


# ------------------------------------------------- a year that was not read

class FakeLocator:
    """A locator whose ``count`` and ``click`` answer as told."""

    def __init__(self, n=1, click_error=None, count_error=None):
        self.n, self.click_error, self.count_error = n, click_error, count_error

    @property
    def first(self):
        return self

    def count(self):
        if self.count_error:
            raise self.count_error
        return self.n

    def click(self, timeout=None):
        if self.click_error:
            raise self.click_error


class FakeYearPage:
    """The document center's year filter. ``refuses`` lists the years
    its select does not take; ``apply`` is its Apply button."""

    def __init__(self, refuses=(), apply=None):
        self.refuses = set(refuses)
        self.apply = apply or FakeLocator()

    def select_option(self, selector, label):
        if label in self.refuses:
            raise TimeoutError(f"no option {label}")

    def locator(self, selector):
        assert selector == download.SEL_DOCCENTER_APPLY
        return self.apply


def _stub_type(monkeypatch, years):
    """A document type that offers ``years``: the walk's steps around
    the year filter are stubbed."""
    monkeypatch.setattr(download.time, "sleep", lambda s: None)
    monkeypatch.setattr(download, "_doccenter_settle", lambda page: None)
    monkeypatch.setattr(download, "_doccenter_goto_type",
                        lambda *a, **k: True)
    monkeypatch.setattr(download, "_doccenter_year_options",
                        lambda page: years)


@pytest.fixture
def two_years(monkeypatch):
    """A document type that offers 2026 and 2025, and lists one row a
    year."""
    _stub_type(monkeypatch, ["2026", "2025"])
    visible = []

    def rows(page, context, docs_dir, capture_dir, min_year, seen, tag):
        visible.append(tag)
        return [{"row_label": f"row {len(visible)}", "ok": True}]
    monkeypatch.setattr(download, "_doccenter_download_visible_rows", rows)

    def walk(page):
        return download.scrape_statements(page, None, None, None, 2025)
    return walk


def _gaps(results):
    cov = download.phase_coverage(download.PASSES, {"documents_results": {
        "status": "walked", "statements": results}})
    return cov["documents"]["gaps"]


def test_a_year_the_select_did_not_take_is_a_gap(two_years):
    results = two_years(FakeYearPage(refuses={"2025"}))
    assert results[-1] == {"row_label": "statements 2025", "ok": False,
                           "error": "year filter not applied"}
    assert _gaps(results) == ["statements 2025"]


def test_a_year_whose_apply_failed_is_a_gap(two_years):
    # The previous year's rows are still on screen: they are not read
    # again as this year's.
    apply = FakeLocator(click_error=TimeoutError("Apply not clickable"))
    results = two_years(FakeYearPage(apply=apply))
    assert [r["row_label"] for r in results] == [
        "statements 2026", "statements 2025"]
    assert _gaps(results) == ["statements 2026", "statements 2025"]


def test_a_year_whose_rows_were_not_counted_is_a_gap(monkeypatch):
    _stub_type(monkeypatch, ["2026"])
    monkeypatch.setattr(download, "_doccenter_pdf_rows", lambda page: (
        FakeLocator(count_error=RuntimeError("detached"))))
    results = download.scrape_statements(FakeYearPage(), None, None, None,
                                         2025)
    assert results == [{"row_label": "statements 2026", "ok": False,
                        "error": "rows not counted"}]
    assert _gaps(results) == ["statements 2026"]


def test_years_the_filter_took_are_read(two_years):
    """The non-vacuity check: both years read, no gap."""
    results = two_years(FakeYearPage())
    assert _gaps(results) == []
    assert len(results) == 2
