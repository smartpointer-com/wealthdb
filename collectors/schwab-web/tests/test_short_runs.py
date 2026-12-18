"""
What a download misses is counted, so the run exits 4 (login.py): a
statements walk counts each failed format, each row that raised and each
row of Schwab's stated count it never saw, and a tx-history capture
whose date range did not take is marked failed. Its debug captures are
masked like every other capture, and its More-detail sidecar is written
whole. Synthetic mocks only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402
import landmarks as schwab  # noqa: E402

ACCOUNT = {"label": "Brokerage", "suffix": "000", "entry_id": "e0"}


def _row(n: int, formats=("pdf",)) -> dict:
    document = f"Statement {n}"
    buttons = []
    for fmt in formats:
        button = MagicMock()
        button.document = document
        buttons.append((fmt, button))
    return {"date": f"01/0{n}/2026", "type": "Statements",
            "account": "Brokerage …000", "document": document,
            "download_buttons": buttons}


def _walk(monkeypatch, tmp_path, *, expected, pages, flips=None,
          fetch=None):
    """download_account over stub pages: `pages` lists each result
    page's rows, `flips` what each page flip returns (by default True
    until the last page), and `fetch(row, fmt)` stands in for one
    format's download (a path, or it raises)."""
    for name in ("select_account", "configure_doc_type_filter",
                 "select_date_range", "click_search", "maybe_screenshot"):
        monkeypatch.setattr(download, name, lambda *a, **k: None)
    monkeypatch.setattr(download, "wait_for_results", lambda p: expected)
    shown = iter(pages)
    monkeypatch.setattr(download, "iter_visible_rows",
                        lambda p: iter(next(shown, [])))
    flips = iter(flips if flips is not None
                 else [True] * (len(pages) - 1) + [False])
    monkeypatch.setattr(download, "click_next_page",
                        lambda p, pid: next(flips, False))

    def default_fetch(document, fmt):
        target = tmp_path / f"{document}.{fmt}"
        target.write_bytes(b"%PDF synthetic")
        return target

    fetch = fetch or default_fetch
    monkeypatch.setattr(
        download, "_fetch_one_format",
        lambda page, button, fmt, target_dir, is_tax: fetch(button.document,
                                                            fmt))
    return download.download_account(MagicMock(), ACCOUNT, tmp_path,
                                     False, None, "Last3Months")


def test_a_whole_walk_misses_nothing(monkeypatch, tmp_path):
    got = _walk(monkeypatch, tmp_path, expected=3,
                pages=[[_row(1), _row(2)], [_row(3)]])
    assert (got["downloaded"], got["skipped"], got["missing"]) == (3, 0, 0)
    assert got["expected"] == got["downloaded"] + got["skipped"]


def test_a_format_that_always_fails_is_missing(monkeypatch, tmp_path):
    def fetch(document, fmt):
        if fmt == "csv":
            raise TimeoutError("synthetic download timeout")
        target = tmp_path / f"{document}.{fmt}"
        target.write_bytes(b"synthetic")
        return target

    got = _walk(monkeypatch, tmp_path, expected=1,
                pages=[[_row(1, formats=("pdf", "xml", "csv"))]],
                fetch=fetch)
    # The row counts as downloaded, and its lost format as missing.
    assert (got["downloaded"], got["files"], got["missing"]) == (1, 2, 1)


def test_a_page_flip_that_fails_leaves_the_rest_missing(monkeypatch,
                                                        tmp_path):
    got = _walk(monkeypatch, tmp_path, expected=5,
                pages=[[_row(1), _row(2)], [_row(3), _row(4)], [_row(5)]],
                flips=[False])
    assert (got["downloaded"], got["missing"]) == (2, 3)


def test_a_row_that_raises_is_missing(monkeypatch, tmp_path):
    def download_one(page, row, target_dir):
        if row["document"] == "Statement 2":
            raise RuntimeError("synthetic")
        return [{"format": "pdf"}]

    monkeypatch.setattr(download, "download_one", download_one)
    got = _walk(monkeypatch, tmp_path, expected=2,
                pages=[[_row(1), _row(2)]])
    assert (got["downloaded"], got["skipped"], got["missing"]) == (1, 1, 1)


def test_an_unread_count_adds_nothing_by_itself(monkeypatch, tmp_path):
    got = _walk(monkeypatch, tmp_path, expected=-1,
                pages=[[_row(1), _row(2)]])
    assert got["missing"] == 0


def test_an_unread_count_still_counts_a_failed_format(monkeypatch,
                                                      tmp_path):
    def fetch(document, fmt):
        raise TimeoutError("synthetic download timeout")

    got = _walk(monkeypatch, tmp_path, expected=-1, pages=[[_row(1)]],
                fetch=fetch)
    assert got["missing"] == 1


# ============================================================
# capture_transactions
# ============================================================

def _capture(monkeypatch, tmp_path, *, filtered=True, debug=False,
             details=None, html="<html></html>"):
    monkeypatch.setattr(download, "select_account", lambda *a: None)
    monkeypatch.setattr(download, "_apply_tx_filter",
                        lambda *a: filtered)
    monkeypatch.setattr(download, "_export_tx_history",
                        lambda page, suffix, out: [{"format": "json"}])
    monkeypatch.setattr(download, "_scrape_more_details",
                        lambda *a, **k: list(details or []))
    page = MagicMock()
    page.content.return_value = html
    page.context.cookies.return_value = [
        {"name": "session", "value": "synthetic-session-token-0123456789"}]
    return download.capture_transactions(
        page, ACCOUNT, tmp_path, None, "Last3Months",
        with_more_detail=details is not None, debug=debug)


def test_a_range_that_did_not_take_marks_the_account_failed(monkeypatch,
                                                            tmp_path):
    entry = _capture(monkeypatch, tmp_path, filtered=False)
    assert entry["error"] == "the date range could not be set"
    assert entry["exports"] == [{"format": "json"}]   # kept all the same


def test_a_range_that_took_marks_nothing(monkeypatch, tmp_path):
    assert "error" not in _capture(monkeypatch, tmp_path)


def test_the_landing_capture_masks_the_credentials_and_session(
        monkeypatch, tmp_path):
    monkeypatch.setenv(schwab.LOGIN_ID_ENV, "example-login")
    monkeypatch.setenv(schwab.PASSWORD_ENV, "example-password")
    html = ("<div>example-login example-password "
            "synthetic-session-token-0123456789</div>")
    entry = _capture(monkeypatch, tmp_path, debug=True, html=html)
    assert entry["landing_html"] == 1
    text = (tmp_path / "screenshots" / "tx-000-landing.html").read_text()
    for secret in ("example-login", "example-password",
                   "synthetic-session-token-0123456789"):
        assert secret not in text


def test_the_more_detail_sidecar_reads_back(monkeypatch, tmp_path):
    details = [{"row_key": "k1", "row_cells": ["01/02/2026"],
                "fields": {}, "raw_text": "Settle Date 01/05/2026 é"}]
    entry = _capture(monkeypatch, tmp_path, details=details)
    out = tmp_path / "transactions" / "000"
    assert entry["more_details_count"] == 1
    assert json.loads((out / "more-details.json").read_text()) == details
    assert [p.name for p in out.iterdir()] == ["more-details.json"]


def test_a_wedged_dialog_capture_is_masked(monkeypatch, tmp_path):
    monkeypatch.setenv(schwab.LOGIN_ID_ENV, "example-login")
    page = MagicMock()
    page.locator.return_value.first.evaluate.return_value = (
        '<div role="dialog">example-login '
        'synthetic-session-token-0123456789</div>')
    page.context.cookies.return_value = [
        {"name": "session", "value": "synthetic-session-token-0123456789"}]
    download._capture_dialog_html(page, tmp_path)
    (path,) = tmp_path.glob("*-wedged-dialog.html")
    text = path.read_text()
    assert "example-login" not in text
    assert "synthetic-session-token-0123456789" not in text
