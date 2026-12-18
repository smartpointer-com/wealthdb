"""Unit tests for download.py's browserless surface: the bronze-run helpers
(history pagination, the statement window, the manifest), export-format
resolution, and argument parsing. The REST fetch itself needs a live
authenticated session and is validated separately (DESIGN.md §4.2).

Synthetic values only.
"""
from __future__ import annotations

import contextlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402
import login  # noqa: E402
import q2client  # noqa: E402


# ============================================================
# _fetch_history — paginates to exhaustion (stubbed transport)
# ============================================================

def _fake_history(total, page_size=q2client.HISTORY_PAGE_SIZE, seen=None):
    """A stub for login.q2_get_json that serves `total` synthetic
    transactions across pages of `page_size`, reading page[number] from the
    URL — no browser. If `seen` is a list, appends each requested URL."""
    def q2_get_json(context, url):
        import re
        if seen is not None:
            seen.append(url)
        pg = int(re.search(r"page\[number\]=(\d+)", url).group(1))
        start = (pg - 1) * page_size
        txs = [{"transactionId": f"t{i}"} for i in range(start,
                                                          min(start + page_size, total))]
        return 200, {"data": {"transactions": txs, "transactionCount": total,
                              "oldestTransactionDate": "2023-08-15T00:00:00Z"}}
    return q2_get_json


def test_fetch_history_collects_all_pages(monkeypatch):
    monkeypatch.setattr(login, "q2_get_json", _fake_history(250))
    merged = download._fetch_history(None, "A1")
    assert merged["transactionCount"] == 250
    assert len(merged["transactions"]) == 250          # 100 + 100 + 50
    assert merged["oldestTransactionDate"].startswith("2023-08-15")
    assert merged["truncated"] is False


def test_a_history_cut_off_by_a_failed_page_is_truncated(monkeypatch):
    served = _fake_history(250)

    def q2_get_json(context, url):
        return (500, None) if "page[number]=2" in url else served(context, url)
    monkeypatch.setattr(login, "q2_get_json", q2_get_json)
    merged = download._fetch_history(None, "A1")
    assert len(merged["transactions"]) == 100
    assert merged["truncated"] is True


def test_a_history_stopped_by_the_page_cap_is_truncated(monkeypatch):
    monkeypatch.setattr(download, "MAX_HISTORY_PAGES", 2)
    monkeypatch.setattr(login, "q2_get_json", _fake_history(250))
    assert download._fetch_history(None, "A1")["truncated"] is True


def test_fetch_history_exact_multiple_of_page_size(monkeypatch):
    # A full last page must still terminate (count guard, not just short page).
    monkeypatch.setattr(login, "q2_get_json", _fake_history(200))
    merged = download._fetch_history(None, "A1")
    assert len(merged["transactions"]) == 200


def test_fetch_history_page1_failure_returns_none(monkeypatch):
    monkeypatch.setattr(login, "q2_get_json", lambda ctx, url: (500, None))
    assert download._fetch_history(None, "A1") is None


def test_fetch_history_passes_posted_date_window(monkeypatch):
    # The --lookback window must ride every page request.
    seen: list = []
    monkeypatch.setattr(login, "q2_get_json", _fake_history(5, seen=seen))
    pd = q2client.posted_date_range(__import__("datetime").date(2026, 7, 1),
                                    __import__("datetime").date(2026, 8, 14))
    download._fetch_history(None, "A1", posted_date=pd)
    assert seen and all("postedDate=" in u for u in seen)


# ============================================================
# _statement_in_window — document date filter
# ============================================================

def test_statement_in_window():
    from datetime import date
    since = date(2026, 7, 1)
    assert download._statement_in_window("07/31/2026", since)     # in window
    assert not download._statement_in_window("06/30/2026", since)  # before
    assert download._statement_in_window("06/30/2026", None)       # no window → keep
    assert download._statement_in_window("not-a-date", since)      # unparseable → keep


# ============================================================
# Bronze file names
# ============================================================

def test_load_finds_a_statement_where_download_puts_it(tmp_path, monkeypatch):
    # download files a statement PDF under its account and its cycle date;
    # load resolves that path from the account id and the file name, and
    # reads the statement date back from the name.
    from datetime import datetime, timezone

    import load

    class _Resp:
        status = 200

        def body(self):
            return b"%PDF-synthetic"

    class _Request:
        def post(self, url, headers=None, multipart=None):
            return _Resp()

    class _Context:
        request = _Request()

    monkeypatch.setattr(login, "q2_get_json", lambda ctx, url: (200, {}))
    monkeypatch.setattr(login, "q2_headers", lambda ctx: {})
    monkeypatch.setattr(q2client, "parse_statement_list", lambda body: [
        {"period": "07/31/2026", "doc_id": "D1"}])
    run_dir = tmp_path / "bronze" / "20260801T000000Z"
    assert download._download_statements(
        _Context(), {"id": "7000001"}, run_dir) == {
            "statements": 1, "expected": 1, "complete": True}

    [pdf] = (run_dir / "statements").rglob("*.pdf")
    assert load._statement_path(tmp_path / "bronze", run_dir.name,
                                "7000001", pdf.name) == pdf
    assert load._statement_date_from_name(pdf.name) == int(
        datetime(2026, 7, 31, tzinfo=timezone.utc).timestamp())


class _PdfContext:
    """Answers the statement-PDF POSTs from `bodies`, in order: bytes for a
    200, an int for that status."""

    def __init__(self, bodies):
        self._bodies = list(bodies)
        self.request = self

    def post(self, url, headers=None, multipart=None):
        answer = self._bodies.pop(0)

        class _Resp:
            status = answer if isinstance(answer, int) else 200

            def body(self):
                return answer if isinstance(answer, bytes) else b""
        return _Resp()


def _statements(monkeypatch, tmp_path, listing, bodies, *, status=200):
    """`_download_statements` for one account against a stub listing and
    stub PDF answers. Returns (coverage row, names of the files written)."""
    monkeypatch.setattr(login, "q2_get_json", lambda ctx, url: (status, listing))
    monkeypatch.setattr(login, "q2_headers", lambda ctx: {})
    run_dir = tmp_path / "20260801T000000Z"
    row = download._download_statements(_PdfContext(bodies),
                                        {"id": "7000001"}, run_dir)
    return row, sorted(p.name for p in (run_dir / "statements").rglob("*.pdf"))


def _listing(*periods):
    return {"data": [{"period": p, "value": f"D{i}"}
                     for i, p in enumerate(periods)]}


@pytest.mark.parametrize("answer", [500, b"<html>error"])
def test_a_statement_that_is_not_a_pdf_is_missing(monkeypatch, tmp_path,
                                                  answer):
    # An error page served with a 200 is no more a statement than a 500 is.
    row, names = _statements(monkeypatch, tmp_path,
                             _listing("07/31/2030", "06/30/2030"),
                             [answer, b"%PDF-synthetic"])
    assert row == {"statements": 1, "expected": 2, "complete": False}
    assert names == ["06-30-2030.pdf"]


@pytest.mark.parametrize("status, listing", [(500, None), (200, {})])
def test_a_statement_listing_that_did_not_read_is_a_gap(
        monkeypatch, tmp_path, status, listing):
    row, names = _statements(monkeypatch, tmp_path, listing, [],
                             status=status)
    assert row == {"statements": 0, "expected": None, "complete": False}
    assert names == []


@pytest.mark.parametrize("listing", [{"data": []}, {"data": None}])
def test_an_account_without_statements_is_whole(monkeypatch, tmp_path,
                                                listing):
    row, _ = _statements(monkeypatch, tmp_path, listing, [])
    assert row == {"statements": 0, "expected": 0, "complete": True}


def test_two_statements_of_one_period_are_both_kept(monkeypatch, tmp_path,
                                                    caplog):
    import load

    row, names = _statements(monkeypatch, tmp_path,
                             _listing("07/31/2026", "07/31/2026"),
                             [b"%PDF-one", b"%PDF-two"])
    assert row == {"statements": 2, "expected": 2, "complete": True}
    assert names == ["07-31-2026.pdf", "07-31-2026_2.pdf"]
    assert "a second statement of this period" in caplog.text
    # load reads the same statement date from both names.
    assert len({load._statement_date_from_name(n) for n in names}) == 1


# ============================================================
# build_manifest
# ============================================================

def test_manifest_records_ids_not_balances():
    accounts = [{"id": "7000001", "account_external_id": "XXXXXX0000",
                 "balances": [{"description": "Available", "value": "1.00"}]}]
    m = download.build_manifest("complete", created_at="20260801T000000Z",
                                accounts=accounts,
                                counts={"exports": 2}, since=None, until=None,
                                formats=("csv", "qfx"))
    assert m["status"] == "complete"
    assert m["account_ids"] == ["7000001"]
    assert m["formats"] == ["csv", "qfx"]
    # The manifest must not embed balances (root AGENTS.md §4).
    assert "1.00" not in repr(m)


def test_the_finished_manifest_keeps_the_instant_the_run_opened(
        tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(login, "q2_get_json", lambda ctx, url: (200, {}))
    monkeypatch.setattr(q2client, "parse_accounts", lambda roster: [])
    slugs = iter(["20260801T000000Z", "20260801T010000Z"])
    monkeypatch.setattr(download.bronze, "ts_slug", lambda: next(slugs))
    summary = download.walk(object(), tmp_path, formats=("csv",))
    run = Path(summary["run_dir"])
    manifest = json.loads((run / "run.json").read_text())
    assert manifest["status"] == "complete"
    assert manifest["created_at"] == run.name == "20260801T000000Z"


# ============================================================
# _resolve_formats
# ============================================================

def test_resolve_formats_default():
    assert download._resolve_formats(None) == q2client.DEFAULT_EXPORT_FORMATS
    assert download._resolve_formats([]) == q2client.DEFAULT_EXPORT_FORMATS


def test_resolve_formats_explicit():
    assert download._resolve_formats(["ofx"]) == ("ofx",)


def test_resolve_formats_rejects_unknown():
    with pytest.raises(SystemExit):
        download._resolve_formats(["csv", "nope"])


# ============================================================
# Argument parsing
# ============================================================

def test_parse_args_requires_bronze_dir():
    with pytest.raises(SystemExit):
        download.parse_args([])


def test_parse_args_defaults():
    args = download.parse_args(["--bronze-dir", "/data"])
    assert args.bronze_dir == Path("/data")
    assert args.profile_dir == Path("/secrets/firstcitizens-profile")
    assert args.no_documents is False
    assert args.dry_run is False
    assert args.format is None


def test_format_flag_is_repeatable():
    args = download.parse_args(["--bronze-dir", "/data",
                                "--format", "csv", "--format", "ofx"])
    assert args.format == ["csv", "ofx"]


def test_no_password_flag_exists():
    with pytest.raises(SystemExit):
        download.parse_args(["--bronze-dir", "/data", "--password", "x"])


def test_no_mfa_timeout_flag():
    # download never waits on a challenge: a 2FA prompt is a hard error
    # that points at `login`.
    with pytest.raises(SystemExit):
        download.parse_args(["--bronze-dir", "/data", "--mfa-timeout", "5"])


# ============================================================
# The exit status of a run that cannot sign in unattended
# ============================================================

def _stub_sign_in(monkeypatch, outcome):
    @contextlib.contextmanager
    def _camoufox(profile_dir):
        yield object(), object()

    def _drive(context, page, args, *, two_factor):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    monkeypatch.setattr(login, "camoufox", _camoufox)
    monkeypatch.setattr(login, "drive_to_auth", _drive)


def test_an_expired_device_trust_needs_a_person(tmp_path, monkeypatch):
    _stub_sign_in(monkeypatch, login.NeedsLogin("device trust has expired"))
    args = download.parse_args(["--bronze-dir", str(tmp_path)])
    assert download.run_download(args) == download.cli.EXIT_NEEDS_PERSON == 6
    assert list(tmp_path.iterdir()) == []


def test_a_failed_sign_in_exits_one(tmp_path, monkeypatch):
    _stub_sign_in(monkeypatch, False)
    args = download.parse_args(["--bronze-dir", str(tmp_path)])
    assert download.run_download(args) == 1


@pytest.mark.parametrize("short, status", [(False, 0), (True, 4)])
def test_a_run_that_came_back_short_says_so(tmp_path, monkeypatch, short,
                                            status):
    _stub_sign_in(monkeypatch, True)
    monkeypatch.setattr(download, "walk", lambda *a, **k: {"short": short})
    args = download.parse_args(["--bronze-dir", str(tmp_path)])
    assert download.run_download(args) == status


def _history(count, *, truncated=False):
    return {"transactions": [{}], "transactionCount": count,
            "truncated": truncated}


@pytest.mark.parametrize("history, short", [
    (_history(1), False),
    (_history(2), True),
    (_history(None), False),
    # No total to measure against, but a failed page is a known gap.
    (_history(None, truncated=True), True),
    (None, True),
])
def test_an_account_without_all_its_history_makes_the_run_short(
        tmp_path, monkeypatch, history, short):
    monkeypatch.setattr(login, "q2_get_json", lambda ctx, url: (200, {}))
    monkeypatch.setattr(q2client, "parse_accounts",
                        lambda roster: [{"id": "7000001"}])
    monkeypatch.setattr(download, "_fetch_history", lambda *a, **k: history)
    monkeypatch.setattr(download, "_export_account", lambda *a, **k: 0)
    summary = download.walk(object(), tmp_path, formats=("csv",),
                            documents=False)
    assert summary["short"] is short


@pytest.mark.parametrize("row, short", [
    ({"statements": 2, "expected": 2, "complete": True}, False),
    ({"statements": 0, "expected": 0, "complete": True}, False),
    ({"statements": 1, "expected": 2, "complete": False}, True),
    ({"statements": 0, "expected": None, "complete": False}, True),
])
def test_a_missed_statement_makes_the_run_short(tmp_path, monkeypatch, row,
                                                short):
    import json

    monkeypatch.setattr(login, "q2_get_json", lambda ctx, url: (200, {}))
    monkeypatch.setattr(q2client, "parse_accounts",
                        lambda roster: [{"id": "7000001"}])
    monkeypatch.setattr(download, "_fetch_history",
                        lambda *a, **k: _history(1))
    monkeypatch.setattr(download, "_export_account", lambda *a, **k: 0)
    monkeypatch.setattr(download, "_download_statements",
                        lambda *a, **k: row)
    summary = download.walk(object(), tmp_path, formats=("csv",))
    assert summary["short"] is short
    assert summary["statements"] == row["statements"]
    manifest = json.loads((Path(summary["run_dir"]) / "run.json").read_text())
    assert manifest["statement_coverage"] == {"7000001": row}


@pytest.mark.parametrize("answer, short", [
    ((200, {"data": {"transactionCount": 3}}), False),
    ((500, None), True),
])
def test_a_dry_run_reports_a_history_it_could_not_read(
        tmp_path, monkeypatch, caplog, answer, short):
    # A dry run answers "would a download work".
    monkeypatch.setattr(login, "q2_get_json", lambda ctx, url: (
        (200, {}) if url == q2client.accounts_url() else answer))
    monkeypatch.setattr(q2client, "parse_accounts",
                        lambda roster: [{"id": "7000001"}])
    summary = download.walk(object(), tmp_path, formats=("csv",),
                            dry_run=True)
    assert summary["short"] is short
    assert ("HTTP 500" in caplog.text) is short


def test_a_refused_sign_in_is_not_followed_by_advice_to_retry(
        tmp_path, monkeypatch, caplog):
    # The bank refused the credentials; a retry with them risks a lock-out.
    _stub_sign_in(monkeypatch, False)
    args = download.parse_args(["--bronze-dir", str(tmp_path)])
    with caplog.at_level("ERROR"):
        assert download.run_download(args) == 1
    assert "retry" not in caplog.text
