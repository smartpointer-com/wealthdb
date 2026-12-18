"""
More-detail walk liveness tests: the SIGALRM lap deadline (the only
escape from a protocol call queued behind a wedged page main thread),
the reload-and-resume recovery, its cap, and the filter re-application
helper's probe gating.
"""

from __future__ import annotations

import sys
import time
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402


# ============================================================
# _deadline — the SIGALRM watchdog
# ============================================================

def test_deadline_raises_out_of_a_blocked_call():
    with pytest.raises(download._WalkStalled, match="lap"):
        with download._deadline(1, "lap"):
            time.sleep(3)


def test_deadline_no_op_when_fast():
    with download._deadline(5, "lap"):
        pass  # returns without firing


def test_the_alarm_escapes_a_call_that_swallows_exceptions():
    # The alarm fires once. Caught by an `except Exception` around a page
    # call, it would leave the rest of the lap with no time limit.
    with pytest.raises(download._WalkStalled, match="lap"):
        with download._deadline(1, "lap"):
            try:
                time.sleep(3)
            except Exception:
                pass


# ============================================================
# _scrape_more_details — stall recovery
# ============================================================

def _walk_page():
    page = MagicMock()
    page.locator.return_value.all.return_value = []  # no rows
    return page


def test_stall_recovers_and_resumes(monkeypatch):
    page = _walk_page()
    scrolls = []
    monkeypatch.setattr(download, "_scroll_tx_table",
                        lambda p: scrolls.append(1))
    flips = iter([download._WalkStalled("more-detail page 1"), False])
    def _flip(p, pid):
        v = next(flips)
        if isinstance(v, BaseException):
            raise v
        return v
    monkeypatch.setattr(download, "click_next_page", _flip)
    recovered = []
    monkeypatch.setattr(download, "_recover_tx_page",
                        lambda p, r: recovered.append(r) or True)
    reapply = MagicMock()
    out = download._scrape_more_details(page, "999", reapply=reapply)
    assert out == []
    assert recovered == [reapply]
    assert len(scrolls) == 2  # original lap + post-recovery restart


def test_recovery_cap_keeps_partials(monkeypatch):
    page = _walk_page()
    scrolls = []
    monkeypatch.setattr(download, "_scroll_tx_table",
                        lambda p: scrolls.append(1))
    def _always_stall(p, pid):
        raise download._WalkStalled("more-detail page 1")
    monkeypatch.setattr(download, "click_next_page", _always_stall)
    recovered = []
    monkeypatch.setattr(download, "_recover_tx_page",
                        lambda p, r: recovered.append(1) or True)
    out = download._scrape_more_details(page, "999", reapply=MagicMock())
    assert out == []
    # Initial lap + one restart per allowed recovery, then stop.
    assert len(recovered) == download.MAX_DETAIL_RECOVERIES
    assert len(scrolls) == 1 + download.MAX_DETAIL_RECOVERIES


def test_a_stall_inside_a_guarded_click_still_recovers(monkeypatch):
    # The More click sits in `except Exception`; a stall raised inside it
    # reaches the walk's handler, which reloads the page.
    btn = MagicMock()
    btn.count.return_value = 1
    btn.click.side_effect = download._WalkStalled("more-detail page 1")
    row = MagicMock()
    row.locator.return_value.first = btn
    page = MagicMock()
    page.locator.return_value.all.return_value = [row]
    monkeypatch.setattr(download, "_extract_tx_row_cells",
                        lambda r: ["01/02/2026", "-1.00", "Bought", "VTI",
                                   "Buy"])
    monkeypatch.setattr(download, "_scroll_tx_table", lambda p: None)
    dismissals = []
    monkeypatch.setattr(download, "_dismiss_open_modal",
                        lambda p, **kw: dismissals.append(1))
    monkeypatch.setattr(download, "click_next_page",
                        lambda p, pid: pytest.fail("the lap ran on"))
    recovered = []
    monkeypatch.setattr(download, "_recover_tx_page",
                        lambda p, r: recovered.append(r) or False)
    reapply = MagicMock()
    assert download._scrape_more_details(page, "999", reapply=reapply) == []
    assert recovered == [reapply]
    assert dismissals == []         # not taken for an intercepted click


def test_stall_without_reapply_stops_immediately(monkeypatch):
    page = _walk_page()
    monkeypatch.setattr(download, "_scroll_tx_table", lambda p: None)
    def _stall(p, pid):
        raise download._WalkStalled("more-detail page 1")
    monkeypatch.setattr(download, "click_next_page", _stall)
    recover = MagicMock()
    monkeypatch.setattr(download, "_recover_tx_page", recover)
    assert download._scrape_more_details(page, "999") == []
    recover.assert_not_called()


# ============================================================
# _recover_tx_page
# ============================================================

def test_recover_reloads_and_reapplies():
    page = MagicMock()
    reapply = MagicMock()
    assert download._recover_tx_page(page, reapply) is True
    page.reload.assert_called_once()
    reapply.assert_called_once()


def test_recover_reports_reload_failure():
    page = MagicMock()
    page.reload.side_effect = RuntimeError("gone")
    assert download._recover_tx_page(page, MagicMock()) is False


def test_recover_reports_its_own_stall():
    page = MagicMock()
    reapply = MagicMock(side_effect=download._WalkStalled("recovery"))
    assert download._recover_tx_page(page, reapply) is False


# ============================================================
# _apply_tx_filter — window preference
# ============================================================

def test_apply_filter_prefers_exact_window(monkeypatch):
    page = MagicMock()
    filled = []
    monkeypatch.setattr(download, "fill_custom_date_range",
                        lambda p, s, u: filled.append((s, u)))
    preset = MagicMock()
    monkeypatch.setattr(download, "select_date_range", preset)
    window = (date(2024, 1, 1), date(2026, 7, 17))
    download._apply_tx_filter(page, "999", "All", window)
    assert filled == [window]
    preset.assert_not_called()


def test_apply_filter_reports_a_filter_that_took(monkeypatch):
    monkeypatch.setattr(download, "select_date_range", MagicMock())
    assert download._apply_tx_filter(MagicMock(), "999", "All", None) is True


def test_a_custom_range_that_falls_back_to_the_preset_still_took(
        monkeypatch):
    # The preset covers the window asked for: nothing is short.
    monkeypatch.setattr(download, "fill_custom_date_range",
                        MagicMock(side_effect=RuntimeError("no picker")))
    monkeypatch.setattr(download, "select_date_range", MagicMock())
    window = (date(2024, 1, 1), date(2026, 7, 17))
    assert download._apply_tx_filter(MagicMock(), "999", "All",
                                     window) is True


def test_apply_filter_reports_a_range_it_could_not_set(monkeypatch):
    monkeypatch.setattr(download, "select_date_range",
                        MagicMock(side_effect=RuntimeError("no option")))
    page = MagicMock()
    assert download._apply_tx_filter(page, "999", "All", None) is False
    # Search still runs: the page's export is kept.
    page.locator.return_value.first.click.assert_called_once()


def test_apply_filter_reports_a_search_it_could_not_click(monkeypatch):
    monkeypatch.setattr(download, "select_date_range", MagicMock())
    page = MagicMock()
    page.locator.return_value.first.click.side_effect = RuntimeError(
        "covered")
    assert download._apply_tx_filter(page, "999", "All", None) is False
