"""clickdiag: what stands in a click's way, read without failing."""
from __future__ import annotations

from collectorkit import clickdiag


class FakeLocator:
    """A locator whose count and page answer are given."""

    def __init__(self, count=1, answer="button#go looks clickable", error=None):
        self._count, self._answer, self._error = count, answer, error
        self.probes = []

    def count(self):
        if isinstance(self._count, Exception):
            raise self._count
        return self._count

    @property
    def first(self):
        return self

    def evaluate(self, expression, timeout=None):
        self.probes.append((expression, timeout))
        if self._error:
            raise self._error
        return self._answer


def test_the_page_answer_is_the_line():
    loc = FakeLocator(answer="button#export is covered by div.guide-layer")
    assert (clickdiag.describe_click_target(loc)
            == "button#export is covered by div.guide-layer")


def test_the_probe_runs_on_the_first_match_with_a_bound():
    loc = FakeLocator()
    clickdiag.describe_click_target(loc, timeout_ms=1234)
    assert loc.probes == [(clickdiag._PROBE, 1234)]


def test_a_control_not_on_the_page_says_so():
    loc = FakeLocator(count=0)
    assert clickdiag.describe_click_target(loc) == "the control is not on the page"
    assert loc.probes == []


def test_a_page_that_cannot_be_read_never_raises():
    loc = FakeLocator(error=TimeoutError("page closed"))
    assert (clickdiag.describe_click_target(loc)
            == "the page could not be read (TimeoutError)")
    gone = FakeLocator(count=RuntimeError("target closed"))
    assert (clickdiag.describe_click_target(gone)
            == "the page could not be read (RuntimeError)")


def test_the_probe_names_structure_only():
    # Tag, id and class; digit runs masked; no text, value or attribute
    # beyond the disabled state.
    probe = clickdiag._PROBE
    assert "tagName" in probe and "className" in probe and ".id" in probe
    assert r"\d{4,}" in probe
    for leak in ("innerText", "textContent", "innerHTML", ".value", "outerHTML"):
        assert leak not in probe
