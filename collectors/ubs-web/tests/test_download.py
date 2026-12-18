"""Tests for download.py's bronze-persistence discipline.

The load-bearing guarantee: ``download --dry-run`` is the read-only
walk (root AGENTS.md §2) and must persist NOTHING under the bronze
``--bronze-dir``, not even a ``run.json`` shell. These tests pin that
invariant plus the real-run counterpart.

``--debug`` is covered here too, since it writes into that same tree:
its captures must land inside the run dir on a real run, and must not
resurrect a bronze write under ``--dry-run``, where there is no run dir
to hold them.
"""
from __future__ import annotations

import itertools
import json
import sys
import types
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest

import download
import export_load
import landmarks
import login


# --------------------------------------------------------------------
# _open_run: the run-dir-target decision in isolation
# --------------------------------------------------------------------

def test_open_run_dry_run_creates_nothing(tmp_path):
    dest = tmp_path / "bronze"
    run = download._open_run(dest, dry_run=True)
    assert run.dir is None
    run.finish({"dry_run": True})
    # --bronze-dir must be left entirely untouched (not even created).
    assert not dest.exists()


def test_open_run_real_run_writes_in_progress_marker(tmp_path):
    dest = tmp_path / "bronze"
    run = download._open_run(dest, dry_run=False)
    assert run.dir is not None
    assert run.dir.parent == dest
    run_json = run.dir / "run.json"
    assert run_json.is_file()
    assert json.loads(run_json.read_text()) == {"status": "in-progress"}


def test_open_run_refuses_a_run_dir_that_exists(tmp_path, monkeypatch):
    # Two runs minted in the same second never share a dir.
    dest = tmp_path / "bronze"
    monkeypatch.setattr(download.bronze, "ts_slug",
                        lambda now=None: "20260101T000000Z")
    download._open_run(dest, dry_run=False)
    with pytest.raises(FileExistsError):
        download._open_run(dest, dry_run=False)


def test_write_run_json_finishes_complete_or_partial(tmp_path):
    for only, status in ((None, "complete"), ("rates", "partial")):
        run = download._open_run(tmp_path / str(only), dry_run=False)
        download.write_run_json(run, date(2026, 1, 1), date(2026, 2, 1),
                                {"documents": [{"filename": "a.pdf"}]}, only)
        meta = json.loads((run.dir / "run.json").read_text())
        assert meta["status"] == status
        assert meta["dry_run"] is False
        assert meta["window"] == {"since": "2026-01-01",
                                  "until": "2026-02-01"}
        assert meta["documents"]["count"] == 1
        assert ("partial_pass" in meta) is (only is not None)
        # The run's start, which names its dir; and no block for a pass
        # that gave no result.
        assert meta["dump_started_at"] == run.dir.name
        assert "portfolio_transactions" not in meta


# --------------------------------------------------------------------
# End-to-end dry-run: main() with the Playwright layer mocked
# --------------------------------------------------------------------

class _FakePage:
    url = "https://bank.test/app/#/home"

    def set_default_navigation_timeout(self, _ms):
        pass

    # The two calls debugcap.capture_page drives.
    def content(self):
        return "<html>synthetic home</html>"

    def screenshot(self, *, path, full_page=False):
        Path(path).write_bytes(b"\x89PNG synthetic")


class _FakeContext:
    def __init__(self):
        # download.py registers a request listener to harvest the card
        # API's apikey header; the fake records the registration so the
        # control flow under test is the real one.
        self.listeners = {}

    def on(self, event, handler):
        self.listeners.setdefault(event, []).append(handler)

    def new_page(self):
        return _FakePage()

    def close(self):
        pass


class _FakeBrowser:
    def close(self):
        pass


class _FakeSyncPlaywright:
    """Stand-in for playwright.sync_api.sync_playwright()."""

    def __enter__(self):
        return object()  # the `pw` handle; _new_context is mocked away

    def __exit__(self, *_a):
        return False


def _mock_playwright_layer(monkeypatch):
    """Neutralize the browser layer so main() exercises pure control
    flow: no real Chromium, no network, no live UBS session."""
    fake_mod = types.ModuleType("playwright.sync_api")
    fake_mod.sync_playwright = lambda: _FakeSyncPlaywright()
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_mod)
    monkeypatch.setattr(
        download, "_new_context", lambda _pw, _sp: (_FakeBrowser(), _FakeContext())
    )
    monkeypatch.setattr(download, "_verify_session", lambda _page: None)
    monkeypatch.setattr(download, "enumerate_accounts", lambda _page, _sd: [])


def test_dry_run_download_persists_nothing_to_bronze(tmp_path, monkeypatch):
    _mock_playwright_layer(monkeypatch)
    dest = tmp_path / "bronze"
    state = tmp_path / "state.json"
    state.write_text("{}")

    rc = download.main(
        ["--state-path", str(state), "--bronze-dir", str(dest), "--dry-run"]
    )

    assert rc == 0
    # The core regression: no run dir — and nothing at all — under
    # --bronze-dir.
    if dest.exists():
        assert list(dest.iterdir()) == []
    # Belt and suspenders: no UTC-timestamped dump dir anywhere below it.
    assert list(Path(dest).glob("*/run.json")) == []


def test_dry_run_with_debug_still_persists_nothing(tmp_path, monkeypatch):
    # --debug must not resurrect a bronze write under --dry-run: there is
    # no run dir for captures to live in, and materializing one would
    # write to bronze. The gate warns instead.
    _mock_playwright_layer(monkeypatch)
    dest = tmp_path / "bronze"
    state = tmp_path / "state.json"
    state.write_text("{}")

    rc = download.main(
        ["--state-path", str(state), "--bronze-dir", str(dest),
         "--dry-run", "--debug"]
    )

    assert rc == 0
    if dest.exists():
        assert list(dest.iterdir()) == []
    assert list(Path(dest).glob("*/screenshots")) == []


# --------------------------------------------------------------------
# --debug: bronze-resident landmark captures
# --------------------------------------------------------------------

def _mock_export_layer(monkeypatch):
    """Stub the exports so a real run reaches write_run_json without a
    browser. enumerate_accounts already returns [], so the transaction
    loop is empty and only the 10-home capture fires."""
    monkeypatch.setattr(download, "export_positions", lambda *a, **k: [])
    monkeypatch.setattr(download, "export_portfolio_transactions",
                        lambda *a, **k: [])
    monkeypatch.setattr(download, "harvest_documents", lambda *a, **k: [])
    monkeypatch.setattr(download.rates, "capture",
                        lambda *a, **k: {"api": {"attempted": []}})
    monkeypatch.setattr(download, "_capture_cards",
                        lambda *a, **k: {"accounts": [], "errors": []})


def _real_run(tmp_path, monkeypatch, *flags, **stubs):
    """A real run with every export stubbed; `stubs` replaces some."""
    _mock_playwright_layer(monkeypatch)
    _mock_export_layer(monkeypatch)
    for name, stub in stubs.items():
        monkeypatch.setattr(download, name, stub)
    dest = tmp_path / "bronze"
    state = tmp_path / "state.json"
    state.write_text("{}")
    rc = download.main(
        ["--state-path", str(state), "--bronze-dir", str(dest), *flags])
    return rc, dest


def test_debug_off_writes_no_captures(tmp_path, monkeypatch):
    # The default: a routine dump holds only what `load` reads.
    rc, dest = _real_run(tmp_path, monkeypatch)
    assert rc == 0
    assert list(dest.glob("*/run.json"))     # a real dump was written
    assert list(dest.glob("*/screenshots")) == []


def test_debug_captures_home_inside_run_dir(tmp_path, monkeypatch):
    # The homepage is scraped for anchors it may simply not have, and a
    # miss only warns — so the capture is the only record of what the DOM
    # held. It must land INSIDE the run dir, beside the load inputs, so
    # prune reclaims it with the dump.
    rc, dest = _real_run(tmp_path, monkeypatch, "--debug")
    assert rc == 0
    run_dirs = [p.parent for p in dest.glob("*/run.json")]
    assert len(run_dirs) == 1
    shots = run_dirs[0] / "screenshots"
    assert {p.name for p in shots.iterdir()} == {"10-home.html", "10-home.png"}
    assert (shots / "10-home.html").read_text() == "<html>synthetic home</html>"


def _results(**changed):
    """What the passes return for one cash account, all of it there."""
    return {"positions": [], "rates": {"errors": [{}]},
            "transactions": [{"csv_gaps": [], "mt940_gaps": []}],
            "portfolio_transactions": [], "documents": [],
            "cards": {"errors": []}, **changed}


@pytest.mark.parametrize("changed", [
    {"transactions": []},
    {"transactions": [{"csv_gaps": ["2026-01-01..2026-01-31"],
                       "mt940_gaps": []}]},
    {"cards": None},
    {"cards": {"error": "synthetic"}},
    {"cards": {"errors": [{}]}},
])
def test_a_part_of_the_history_that_is_missing_makes_the_run_short(changed):
    args = download.parse_args([])
    assert not download.came_back_short(args, 1, _results(), [])
    assert download.came_back_short(args, 1, _results(**changed), [])


def test_a_missing_mt940_file_is_no_gap_in_the_history():
    # Nothing reads the MT940 files; the CSV has every booking.
    results = _results(transactions=[
        {"csv_gaps": [], "mt940_gaps": ["2026-01-01..2026-01-31"]}])
    assert not download.came_back_short(
        download.parse_args([]), 1, results, [])


def test_a_missing_positions_view_makes_the_run_short(tmp_path, monkeypatch):
    def _one_view_missing(*_a, missing, **_kw):
        missing.append("positions: default")
        return []
    rc, dest = _real_run(tmp_path, monkeypatch,
                         export_positions=_one_view_missing)
    assert rc == download.cli.EXIT_SHORT
    [manifest] = dest.glob("*/run.json")
    assert json.loads(manifest.read_text())["missing"] == [
        "positions: default"]


@pytest.mark.parametrize("portfolios, missing", [
    ([{"portfolio_uid": "UID-1", "banking_relation_id": "REL-1"}],
     ["positions: default", "positions: {short}"]),
    ([], []),  # no portfolio on the homepage: there may be no positions
])
def test_a_positions_view_with_no_file_is_captured_and_named(
        tmp_path, monkeypatch, portfolios, missing):
    class _Page:
        url = "https://example.invalid/app#/home"
        first = property(lambda self: self)

        def goto(self, *_a, **_kw):
            pass

        def locator(self, _selector):
            return self

        def wait_for(self, **_kw):
            raise TimeoutError("synthetic")

    monkeypatch.setattr(download, "_enumerate_portfolios",
                        lambda *_a: portfolios)
    monkeypatch.setattr(download, "_dismiss_open_overlays", lambda _p: None)
    shots, named = [], []
    assert download.export_positions(
        _Page(), tmp_path, None, missing=named,
        capture=lambda _page, name: shots.append(name)) == []
    short = download.bronze.short_token("UID-1")
    assert named == [m.format(short=short) for m in missing]
    # Both tries of both views; the only view of a login without a
    # portfolio is tried once.
    assert shots == (["15-positions-default-no-csv",
                      f"15-positions-{short}-no-csv"] * 2 if portfolios
                     else ["15-positions-default-no-csv"])


def test_a_positions_view_with_no_file_is_tried_again_for_longer(
        tmp_path, monkeypatch):
    short = download.bronze.short_token("UID-1")
    tries, missing = [], []

    def _home(*_a):
        tries.append("home")
        return [{"portfolio_uid": "UID-1", "banking_relation_id": "REL-1"}]

    def _download(_page, _route, out, *, filename, label, timeout_ms, **_kw):
        tries.append((label, timeout_ms))
        if label == "default" and timeout_ms == 60_000:
            return None
        (out / filename).write_bytes(_positions_export(f"PF-{label}"))
        return {"filename": filename}
    monkeypatch.setattr(download, "_enumerate_portfolios", _home)
    monkeypatch.setattr(download, "_download_positions_csv", _download)
    monkeypatch.setattr(download, "_reload_document",
                        lambda _p: tries.append("reload"))
    results = download.export_positions(object(), tmp_path, None,
                                        missing=missing)
    # The document is loaded anew after the view without a file.
    assert tries == ["home", ("default", 60_000), "reload", (short, 60_000),
                     ("default", 180_000)]
    assert missing == []
    assert results == [
        {"filename": "positions.csv"},
        {"filename": f"positions_{short}.csv", "portfolio_uid": "UID-1",
         "banking_relation_id": "REL-1"}]


# --------------------------------------------------------------------
# The positions pass against a page whose exports follow a script
# --------------------------------------------------------------------

_SPA = "https://bank.invalid/app"


def _positions_export(portfolio: str, isin: str = "XX0000000022") -> bytes:
    """An invented positions export: its head, one row, its footer. An
    empty `isin` makes the row a cash account's."""
    row = {"Banking relationship": "1234 00000001", "Portfolio": portfolio,
           "Group of products": "Equities", "Product": "Share",
           "Ccy.": "CHF", "Number/Amt.": "10", "ISIN": isin,
           "Market value": "1500.00"}
    cols = export_load.POSITIONS_COLS
    lines = [";".join(cols), ";".join(row.get(c, "") for c in cols),
             "Valued in: CHF"]
    return ("\ufeff" + "\r\n".join(lines) + "\r\n").encode("utf-8")


class _Download:
    def __init__(self, body: bytes, *, breaks: bool = False):
        self.body, self.breaks = body, breaks
        self.suggested_filename = "export.csv"

    def save_as(self, path):
        if self.breaks:
            Path(path).write_bytes(self.body[:10])
            raise RuntimeError("synthetic: the download was canceled")
        Path(path).write_bytes(self.body)


class _ExportPage:
    """A positions page whose CSV exports follow a script.

    `script` maps a view (`default`, or a portfolioUid) to what each
    click there exports, in click order: bytes that arrive within the
    wait; `("late", bytes)` for an export that misses its wait and
    arrives at the next one; `("breaks", bytes)` for a download that
    breaks off while it is saved; None for no export at all. The views
    are routes of one document, so an export under way survives a route
    change, and only leaving the document (`about:blank`) ends it.
    `calls` records each navigation, button wait, download wait and
    click."""

    first = property(lambda self: self)

    def __init__(self, uids, script):
        self.url = f"{_SPA}#/home"
        self.uids = uids
        self.script = {view: list(items) for view, items in script.items()}
        self.pending: list[list] = []   # [the wait it arrives at, item]
        self.waits = 0
        self.calls: list = []

    def goto(self, url, **_kw):
        self.calls.append(("goto", url))
        if url == "about:blank":
            self.pending.clear()
        self.url = url

    def wait_for_selector(self, _selector, **_kw):
        if not self.uids:
            raise TimeoutError("synthetic: no portfolio link")

    def evaluate(self, _script, _arg=None):
        return [landmarks.positions_url_for_portfolio(uid, f"REL-{uid}")
                for uid in self.uids]

    def locator(self, _selector):
        return self

    def wait_for(self, **_kw):
        self.calls.append("button")

    def _view(self):
        return (download._extract_query_param(self.url, "portfolioUid")
                or "default")

    def click(self, **_kw):
        view = self._view()
        self.calls.append(("click", view))
        item = self.script[view].pop(0)
        if item is not None:
            late = isinstance(item, tuple) and item[0] == "late"
            self.pending.append([self.waits + late, item])

    @contextmanager
    def expect_download(self, **_kw):
        self.calls.append("download")
        info = types.SimpleNamespace()
        yield info
        ready = [p for p in self.pending if p[0] <= self.waits]
        self.waits += 1
        if not ready:
            raise TimeoutError("synthetic: no download")
        self.pending.remove(ready[0])
        item = ready[0][1]
        breaks = isinstance(item, tuple) and item[0] == "breaks"
        body = item[1] if isinstance(item, tuple) else item
        info.value = _Download(body, breaks=breaks)


def _export_positions(monkeypatch, tmp_path, page):
    monkeypatch.setattr(download, "_dismiss_open_overlays", lambda _p: None)
    missing: list[str] = []
    results = download.export_positions(page, tmp_path, None,
                                        missing=missing)
    held = {r["filename"]: (tmp_path / "positions" / r["filename"]).read_bytes()
            for r in results}
    return results, held, missing


def test_a_walk_where_every_view_gives_its_file_navigates_as_before(
        tmp_path, monkeypatch):
    # The calls of a run that needs no second try: the homepage, then
    # each view's address, button and click, and nothing else.
    page = _ExportPage(["UID-1", "UID-2"], {
        "default": [_positions_export("PF-0")],
        "UID-1": [_positions_export("PF-1")],
        "UID-2": [_positions_export("PF-2")]})
    results, _held, missing = _export_positions(monkeypatch, tmp_path, page)
    view = ["button", "download"]
    assert page.calls == [
        ("goto", f"{_SPA}#/home"),
        ("goto", _SPA + landmarks.ROUTE_POSITIONS_DEFAULT), *view,
        ("click", "default"),
        ("goto", _SPA + landmarks.positions_url_for_portfolio(
            "UID-1", "REL-UID-1")), *view, ("click", "UID-1"),
        ("goto", _SPA + landmarks.positions_url_for_portfolio(
            "UID-2", "REL-UID-2")), *view, ("click", "UID-2")]
    assert len(results) == 3 and missing == []


def test_a_late_export_does_not_arrive_at_the_next_view(tmp_path,
                                                         monkeypatch):
    # UID-1's export misses its wait. Without a fresh document it would
    # reach UID-2's click and be kept as UID-2's file.
    page = _ExportPage(["UID-1", "UID-2"], {
        "default": [_positions_export("PF-0")],
        "UID-1": [("late", _positions_export("PF-1")),
                  _positions_export("PF-1")],
        "UID-2": [_positions_export("PF-2")]})
    _results, held, missing = _export_positions(monkeypatch, tmp_path, page)
    assert ("goto", "about:blank") in page.calls
    for uid, portfolio in (("UID-1", b"PF-1"), ("UID-2", b"PF-2")):
        short = download.bronze.short_token(uid)
        assert portfolio in held[f"positions_{short}.csv"]
    assert missing == []


@pytest.mark.parametrize("second, named", [
    (_positions_export("PF-2"), False),
    (_positions_export("PF-1"), True),
], ids=["its-own-on-the-second-try", "the-other-again"])
def test_a_view_whose_file_names_another_views_portfolio_is_tried_again(
        tmp_path, monkeypatch, second, named):
    page = _ExportPage(["UID-1", "UID-2"], {
        "default": [_positions_export("PF-0")],
        "UID-1": [_positions_export("PF-1")],
        "UID-2": [_positions_export("PF-1"), second]})
    _results, held, missing = _export_positions(monkeypatch, tmp_path, page)
    short = download.bronze.short_token("UID-2")
    if named:
        assert missing == [f"positions: {short}"]
        assert f"positions_{short}.csv" not in held
        assert not (tmp_path / "positions" / f"positions_{short}.csv").exists()
    else:
        assert missing == []
        assert b"PF-2" in held[f"positions_{short}.csv"]


def test_a_file_that_is_no_positions_export_counts_as_none(tmp_path,
                                                            monkeypatch):
    cash = b"\xef\xbb\xbfAccount number:;0000;\r\nIBAN:;XX00;\r\n"
    page = _ExportPage(["UID-1"], {
        "default": [cash, _positions_export("PF-0")],
        "UID-1": [_positions_export("PF-1")]})
    _results, held, missing = _export_positions(monkeypatch, tmp_path, page)
    assert b"PF-0" in held["positions.csv"]
    assert missing == []


def test_a_download_that_breaks_off_is_tried_again(tmp_path, monkeypatch):
    page = _ExportPage(["UID-1"], {
        "default": [_positions_export("PF-0")],
        "UID-1": [("breaks", _positions_export("PF-1")),
                  ("breaks", _positions_export("PF-1"))]})
    results, _held, missing = _export_positions(monkeypatch, tmp_path, page)
    short = download.bronze.short_token("UID-1")
    assert [r["filename"] for r in results] == ["positions.csv"]
    assert missing == [f"positions: {short}"]
    assert not (tmp_path / "positions" / f"positions_{short}.csv").exists()


@pytest.mark.parametrize("isin, missing", [
    ("XX0000000022", ["positions: no portfolio links on the homepage"]),
    ("", []),   # cash accounts alone: there is no portfolio to link
])
def test_a_homepage_without_portfolio_links_is_judged_by_the_default_view(
        tmp_path, monkeypatch, isin, missing):
    page = _ExportPage([], {"default": [_positions_export("PF-0", isin)]})
    results, _held, named = _export_positions(monkeypatch, tmp_path, page)
    assert [r["filename"] for r in results] == ["positions.csv"]
    assert named == missing


def test_a_positions_pass_that_raises_leaves_the_rest_of_the_dump(
        tmp_path, monkeypatch):
    def _fail(*_a, **_kw):
        raise RuntimeError("synthetic")
    rc, dest = _real_run(tmp_path, monkeypatch, "--debug",
                         export_positions=_fail)
    assert rc == download.cli.EXIT_SHORT
    [manifest] = dest.glob("*/run.json")
    meta = json.loads(manifest.read_text())
    assert meta["status"] == "complete"
    assert meta["positions"]["count"] == 0
    shots = {p.name for p in (manifest.parent / "screenshots").iterdir()}
    assert "15-positions-failed.html" in shots


def test_documents_that_could_not_be_fetched_are_counted(tmp_path,
                                                         monkeypatch):
    def _walk(_page, _context, _since, _until, seen, harvested, *_a, **_kw):
        seen.update({"tok-a", "tok-b", "tok-c"})
        harvested.append({"token": "tok-a"})
    monkeypatch.setattr(download, "_walk_window", _walk)
    monkeypatch.setattr(download, "_dismiss_open_overlays", lambda _p: None)
    page = types.SimpleNamespace(url="https://example.invalid/app#/home",
                                 goto=lambda *_a, **_k: None,
                                 wait_for_selector=lambda *_a, **_k: None)
    day, missing = date(2026, 1, 1), []
    download.harvest_documents(page, day, day, tmp_path, None, None,
                               missing=missing)
    assert missing == ["documents: 2"]


class _DocsPage:
    """The documents list over a synthetic archive: the heading counts
    the documents of the period the filter holds, and the list shows
    `shown` of them (all by default)."""

    url = "https://example.invalid/app#/documents"

    def __init__(self, days, shown=None):
        self.days, self.shown, self.window = days, shown, None

    def rows(self):
        held = [d for d in self.days if self.window[0] <= d <= self.window[1]]
        return held[:self.shown] if self.shown is not None else held

    def evaluate(self, _script, _selector):
        return [{"href": f"/api/v1/digital-banking/files/tok{d:%Y%m%d}{i}"
                         "?Accept=application/pdf",
                 "label": ""} for i, d in enumerate(self.rows())]


def _walk_docs(monkeypatch, tmp_path, page, since, until, *, takes=True):
    """Run `_walk_window` over `page`, the filter and the fetch stubbed.
    `takes=False` is a filter whose Apply never enables and whose label
    shows another period."""
    def _apply(p, s, u, _dir):
        if takes:
            p.window = (s, u)
        return s, u, takes
    monkeypatch.setattr(download, "_navigate_to_docs_fresh", lambda _p: None)
    monkeypatch.setattr(download, "_apply_docs_period_custom", _apply)
    monkeypatch.setattr(download, "_docs_period_shown", lambda *_a: False)
    monkeypatch.setattr(download, "_read_doc_count",
                        lambda p: sum(1 for d in p.days
                                      if p.window[0] <= d <= p.window[1]))
    monkeypatch.setattr(download, "_fetch_document",
                        lambda _c, _h, token, _l, _d: {"token": token})
    seen, harvested, gaps = set(), [], []
    download._walk_window(page, None, since, until, seen, harvested,
                          tmp_path, None, depth=0, gaps=gaps)
    return harvested, gaps


def test_a_documents_window_at_the_cap_that_cannot_be_split_is_named(
        tmp_path, monkeypatch):
    day = date(2026, 5, 4)
    page = _DocsPage([day] * download.ubs.DOC_LIST_CAP)
    harvested, gaps = _walk_docs(monkeypatch, tmp_path, page, day, day)
    assert harvested == []
    assert gaps == ["2026-05-04..2026-05-04"]


def test_a_two_day_documents_window_at_the_cap_is_split(tmp_path,
                                                        monkeypatch):
    first, second = date(2026, 5, 4), date(2026, 5, 5)
    page = _DocsPage([first] * 600 + [second] * 600)
    harvested, gaps = _walk_docs(monkeypatch, tmp_path, page, first, second)
    assert len(harvested) == 1200
    assert gaps == []


def test_a_documents_window_past_the_depth_limit_is_named(tmp_path,
                                                          monkeypatch):
    monkeypatch.setattr(download, "WINDOW_MAX_DEPTH", -1)
    day = date(2026, 5, 4)
    _harvested, gaps = _walk_docs(monkeypatch, tmp_path, _DocsPage([day]),
                                  day, day)
    assert gaps == ["2026-05-04..2026-05-04"]


def test_a_documents_period_the_filter_did_not_take_is_logged(
        tmp_path, monkeypatch, caplog):
    since, until = date(2026, 5, 1), date(2026, 5, 31)
    page = _DocsPage([date(2026, 4, 30)])
    page.window = (date(2026, 4, 1), date(2026, 4, 30))   # the former one
    harvested, gaps = _walk_docs(monkeypatch, tmp_path, page, since, until,
                                 takes=False)
    # What the list shows is still harvested. The label's form was never
    # seen live, so the window is logged and not named.
    assert len(harvested) == 1
    assert gaps == []
    assert "its label does not show the window" in caplog.text


def test_a_heading_count_the_list_does_not_show_is_logged(tmp_path,
                                                         monkeypatch, caplog):
    day = date(2026, 5, 4)
    page = _DocsPage([day] * 3, shown=2)
    harvested, gaps = _walk_docs(monkeypatch, tmp_path, page, day, day)
    assert len(harvested) == 2 and gaps == []
    assert "the heading counts 3 document(s), the list shows 2" in caplog.text


def test_documents_windows_that_were_not_listed_are_named(tmp_path,
                                                          monkeypatch):
    def _walk(*_a, gaps, **_kw):
        gaps.append("2026-05-04..2026-05-04")
    monkeypatch.setattr(download, "_walk_window", _walk)
    monkeypatch.setattr(download, "_dismiss_open_overlays", lambda _p: None)
    page = types.SimpleNamespace(url="https://example.invalid/app#/home",
                                 goto=lambda *_a, **_k: None,
                                 wait_for_selector=lambda *_a, **_k: None)
    day, missing = date(2026, 5, 4), []
    download.harvest_documents(page, day, day, tmp_path, None, None,
                               missing=missing)
    assert missing == ["documents: 2026-05-04..2026-05-04"]


def test_only_the_passes_that_ran_count():
    cards = download.parse_args(["--only", "cards"])
    assert not download.came_back_short(
        cards, 1, {"cards": {"errors": []}}, [])
    none = download.parse_args(["--no-cards"])
    assert not download.came_back_short(none, 1, _results(cards=None), [])


def test_a_pass_that_fails_makes_the_run_short(tmp_path, monkeypatch):
    def _fail(*a, **k):
        raise RuntimeError("synthetic")
    rc, dest = _real_run(tmp_path, monkeypatch,
                         export_portfolio_transactions=_fail)
    assert rc == download.cli.EXIT_SHORT == 4
    [manifest] = dest.glob("*/run.json")
    assert json.loads(manifest.read_text())["status"] == "complete"


@pytest.mark.parametrize("missing", ["button", "file"])
def test_an_export_with_no_file_is_captured_before_a_dialog_closes(
        tmp_path, monkeypatch, missing):
    class _Page:
        first = property(lambda self: self)

        def locator(self, _selector):
            return self

        def wait_for(self, **_kw):
            if missing == "button":
                raise TimeoutError("synthetic")

        def expect_download(self, **_kw):
            raise TimeoutError("synthetic")

    did = []
    monkeypatch.setattr(download, "_dismiss_open_overlays",
                        lambda page: did.append("dialogs closed"))
    day = date(2026, 1, 1)
    assert download._export_csv(
        _Page(), _ACCOUNT, tmp_path, day, day,
        capture=lambda page, name: did.append(name)) is None
    token = download.bronze.short_token(_ACCOUNT["account_id"])
    assert did[0] == f"20-txn-{token}-no-csv"
    assert did[1:] == ([] if missing == "button" else ["dialogs closed"])


def test_debug_flag_defaults_off():
    assert download.parse_args(["--dry-run"]).debug is False
    assert download.parse_args(["--dry-run", "--debug"]).debug is True


# --------------------------------------------------------------------
# _fetch_document: content-addressed naming
# --------------------------------------------------------------------

class _FakeResp:
    def __init__(self, body, ok=True, status=200):
        self._body, self.ok, self.status = body, ok, status

    def body(self):
        return self._body


class _FakeReqContext:
    """A Playwright context whose request.get returns a fixed body."""

    def __init__(self, body):
        self._body = body

        class _Req:
            def get(_self, _href, timeout=None):
                return _FakeResp(self._body)

        self.request = _Req()


def test_fetch_document_named_by_content_hash(tmp_path):
    import hashlib
    docs = tmp_path / "documents"
    docs.mkdir()
    body = b"%PDF-1.4 synthetic statement bytes\n"
    sha = hashlib.sha256(body).hexdigest()

    meta = download._fetch_document(
        _FakeReqContext(body),
        "https://ubs.example/doc?apikey=TENANTSECRET&Accept=application/pdf",
        "persessiontoken0000", "Account statement 01.02.2026", docs)

    # Named by content, not by the per-session token.
    assert meta["filename"] == f"{sha}.pdf"
    assert "persessiontoken" not in meta["filename"]
    assert (docs / f"{sha}.pdf").read_bytes() == body
    assert meta["content_sha256"] == sha
    assert meta["label"] == "Account statement 01.02.2026"
    # The tenant apikey secret is never persisted in the recorded url.
    assert "apikey" not in meta["url"] and "TENANTSECRET" not in meta["url"]


def test_fetch_document_identical_bytes_collapse_to_one_file(tmp_path):
    # Two different session tokens, identical bytes → one content-addressed
    # file (the old token naming would have written two copies).
    docs = tmp_path / "documents"
    docs.mkdir()
    body = b"%PDF-1.4 same statement\n"
    ctx = _FakeReqContext(body)
    m1 = download._fetch_document(ctx, "https://u?apikey=K", "tokenAAAA", "L", docs)
    m2 = download._fetch_document(ctx, "https://u?apikey=K", "tokenBBBB", "L", docs)
    assert m1["filename"] == m2["filename"]
    assert len(list(docs.glob("*.pdf"))) == 1


def test_fetch_document_non_pdf_returns_none(tmp_path):
    docs = tmp_path / "documents"
    docs.mkdir()
    meta = download._fetch_document(
        _FakeReqContext(b"<html>login</html>"),
        "https://u?apikey=K", "tok", "L", docs)
    assert meta is None
    assert list(docs.glob("*.pdf")) == []


def test_a_failed_fetch_logs_the_token_by_its_last_four(tmp_path, caplog):
    docs = tmp_path / "documents"
    docs.mkdir()
    token = "persessiontoken0000WXYZ"
    assert download._fetch_document(
        _FakeReqContext(b"<html>login</html>"),
        "https://u?apikey=K", token, "L", docs) is None
    assert "non-PDF for token …WXYZ " in caplog.text
    assert "persessiontoken" not in caplog.text


# --------------------------------------------------------------------
# The card pass is gated by its flags, and by the apikey being there
# --------------------------------------------------------------------

def _card_run(tmp_path, monkeypatch, *flags, capture=None, status=0):
    """A real run with the card pass stubbed, returning its run.json and
    one entry per invocation holding the `statements` sense it was passed.
    Recording the kwarg rather than a bare marker is what lets a test see
    --no-card-statements arrive, instead of only that the pass ran."""
    calls = []

    def _stub(*_a, **_kw):
        calls.append(_kw.get("statements"))
        return {"accounts": []} if capture is None else capture()

    rc, dest = _real_run(tmp_path, monkeypatch, *flags, _capture_cards=_stub)
    assert rc == status
    return json.loads(next(dest.glob("*/run.json")).read_text()), calls


def test_cards_are_captured_by_default(tmp_path, monkeypatch):
    manifest, calls = _card_run(tmp_path, monkeypatch)
    assert calls == [True]
    assert "cards" in manifest


def test_no_cards_skips_the_pass_entirely(tmp_path, monkeypatch):
    manifest, calls = _card_run(tmp_path, monkeypatch, "--no-cards")
    assert calls == []
    # Absent, not empty: a reader must tell "not fetched" from "none found".
    assert "cards" not in manifest


def test_no_card_statements_reaches_the_card_pass(tmp_path, monkeypatch):
    """The flag has one job and no observable effect on the run.json, so
    without this the wiring could invert — statements fetched when the run
    asked for none — and every other assertion would still hold."""
    _, calls = _card_run(tmp_path, monkeypatch, "--no-card-statements")
    assert calls == [False]


def test_the_rate_pass_runs_alone_under_only(tmp_path, monkeypatch):
    _, card_calls = _card_run(tmp_path, monkeypatch, "--only", "rates")
    assert card_calls == []
    manifest = json.loads(next((tmp_path / "bronze").glob("*/run.json"))
                          .read_text())
    assert manifest["partial_pass"] == "rates"
    assert manifest["rates"] == {"api": {"attempted": []}}


def test_a_failed_rate_pass_leaves_the_rest_of_the_dump(tmp_path,
                                                        monkeypatch):
    """The rate pass's own failure is caught inside the pass: the dump
    still finalizes, and run.json says what failed."""
    def _boom(*_a, **_kw):
        raise RuntimeError("synthetic rate failure")

    monkeypatch.setattr(download.rates, "Surface", _boom)
    rc, dest = _real_run(tmp_path, monkeypatch)
    assert rc == 0
    manifest = json.loads(next(dest.glob("*/run.json")).read_text())
    assert manifest["status"] == "complete"
    assert manifest["rates"] == {
        "error": "RuntimeError: synthetic rate failure"}


class _AssetViewPage:
    """The SPA as the rate pass drives it to the legacy entry: a route,
    two clicks, and the frame the second one renders."""

    url = "https://bank.test/app/ebanking/spa.html#/home"

    def __init__(self, src):
        self.src = src
        self.calls = []
        self.frame = _EntryFrame()

    def goto(self, url, **_kw):
        self.calls.append(("goto", url))

    def locator(self, selector):
        page = self

        class _Locator:
            first = None

            def click(self, **_kw):
                page.calls.append(("click", selector))

            def get_attribute(self, name, **_kw):
                page.calls.append(("read", selector, name))
                return page.src

            def element_handle(self, **_kw):
                return types.SimpleNamespace(
                    content_frame=lambda: page.frame)

        loc = _Locator()
        loc.first = loc
        return loc


class _EntryFrame:
    """The frame "Account balances" renders: blank, then the entry."""

    url = "about:blank"
    loaded = False

    def wait_for_url(self, predicate, **_kw):
        self.url = "https://bank.test" + _ENTRY
        assert predicate(self.url)

    def wait_for_load_state(self, *_a, **_kw):
        assert self.url != "about:blank"
        self.loaded = True


_ENTRY = ("/assetview/ebidispatcher.do?navitemid=AssetsPg"
          "&goToScreen=AO_Objects&tabControl=account_balance"
          "&assetId=PORTFOLIO-1")


def test_the_legacy_entry_frame_is_opened_as_the_spa_opens_it():
    page = _AssetViewPage(_ENTRY)
    frame = download.open_legacy_rates(page)
    assert frame is page.frame and frame.loaded
    assert page.calls == [
        ("goto", "https://bank.test/app/ebanking/spa.html"
                 + download.ubs.ROUTE_ASSET_VIEW),
        ("click", download.ubs.ASSET_VIEW_STRUCTURE_MENU_SELECTOR),
        ("click", download.ubs.ASSET_VIEW_ACCOUNT_BALANCES_SELECTOR),
        ("read", download.ubs.ASSET_VIEW_LEGACY_FRAME_SELECTOR, "src"),
    ]


def test_a_frame_without_a_source_is_a_missed_entry():
    with pytest.raises(RuntimeError, match="frames no entry"):
        download.open_legacy_rates(_AssetViewPage(None))


def test_a_frame_of_another_page_is_a_missed_entry():
    with pytest.raises(RuntimeError, match="frames another page"):
        download.open_legacy_rates(_AssetViewPage(_ENTRY + "&more=1"))


def test_an_unreachable_card_surface_leaves_the_rest_of_the_dump(tmp_path,
                                                                 monkeypatch):
    # No apikey observed is the realistic failure; the run still completes
    # and still finalizes as a complete dump, which came back short.
    manifest, _ = _card_run(tmp_path, monkeypatch, capture=lambda: None,
                            status=download.cli.EXIT_SHORT)
    assert manifest["status"] == "complete"
    assert "cards" not in manifest


# --------------------------------------------------------------------
# _export_with_split: the 1000-transaction export cap
#
# UBS refuses a transaction export whose period holds more than
# TRX_EXPORT_CAP rows, in BOTH formats: MT940 swaps its variant
# chooser for an info dialog, CSV answers the click with a dialog and
# no download. The bisect exists so no window is ever exported over
# the cap — a window that is costs DOWNLOAD_TIMEOUT_MS and yields
# nothing, reproducibly, for as long as the account stays that busy.
# --------------------------------------------------------------------

from datetime import timedelta  # noqa: E402


class _FakeTxnPage:
    """Stand-in for the transactions page: remembers the applied
    period and answers the count from a fixed synthetic ledger."""

    url = "https://example.invalid/app/#/home"

    def __init__(self, txn_dates):
        self.txn_dates = txn_dates
        self.window = None

    def goto(self, _url, **_kw):
        pass

    def wait_for_selector(self, _sel, **_kw):
        pass


def _install_fake_txn_page(monkeypatch, page):
    """Replace the three browser-driving helpers the split calls, so
    the bisect arithmetic is what's under test."""
    monkeypatch.setattr(download, "_navigate_to_account_fresh",
                        lambda _p, _account: None)

    def set_period(p, since, until, _screenshot_dir, _account_id):
        p.window = (since, until)
        return since, until

    monkeypatch.setattr(download, "_set_transaction_period_custom", set_period)
    monkeypatch.setattr(
        download, "_read_transaction_count",
        lambda p: sum(1 for d in p.txn_dates
                      if p.window[0] <= d <= p.window[1]))


def _recording_exporter(calls, page):
    """Per-window exporter that records the window it was handed and
    writes a synthetic file for it."""

    def export(_page, _account, out_dir, since, until, **_kw):
        count = sum(1 for d in page.txn_dates if since <= d <= until)
        calls.append((since, until, count))
        path = out_dir / f"cash_{since:%Y%m%d}_{until:%Y%m%d}.out"
        path.write_text("synthetic export")
        return path

    return export


_ACCOUNT = {"kind": "cash", "account_id": "synthetic-account-id",
            "route": "#/accounts?target=cash-account-transactions"}


def _run_split(monkeypatch, tmp_path, txn_dates, since, until, fmt="CSV",
               export=None):
    page = _FakeTxnPage(txn_dates)
    _install_fake_txn_page(monkeypatch, page)
    calls: list[tuple] = []
    paths, count, gaps = download._export_with_split(
        page, _ACCOUNT, since, until, tmp_path, None,
        depth=0, fmt=fmt, export=export or _recording_exporter(calls, page),
    )
    return paths, count, calls, gaps


def test_split_under_cap_exports_the_window_whole(tmp_path, monkeypatch):
    since, until = date(2026, 1, 1), date(2026, 3, 31)
    dates = [since + timedelta(days=i % 90) for i in range(50)]
    paths, count, calls, gaps = _run_split(monkeypatch, tmp_path, dates,
                                          since, until)
    assert count == 50
    assert calls == [(since, until, 50)]
    assert len(paths) == 1


def test_split_never_exports_a_window_over_the_cap(tmp_path, monkeypatch):
    """The regression: an over-cap window must be bisected, not handed
    to the exporter to wait out a download UBS will never produce."""
    since, until = date(2024, 1, 1), date(2026, 9, 7)
    span = (until - since).days
    # Dense enough that the full window is far over the cap.
    dates = [since + timedelta(days=i % span)
             for i in range(4 * download.TRX_EXPORT_CAP)]
    paths, count, calls, gaps = _run_split(monkeypatch, tmp_path, dates,
                                          since, until)
    assert count == 4 * download.TRX_EXPORT_CAP
    assert calls, "the window was never exported at all"
    assert all(c <= download.TRX_EXPORT_CAP for _s, _u, c in calls), \
        f"exported an over-cap window: {calls}"
    assert len(paths) == len(calls) > 1


def test_split_windows_tile_the_period_without_gap_or_overlap(tmp_path,
                                                              monkeypatch):
    since, until = date(2024, 1, 1), date(2026, 9, 7)
    span = (until - since).days
    dates = [since + timedelta(days=i % span)
             for i in range(3 * download.TRX_EXPORT_CAP)]
    _paths, _count, calls, _gaps = _run_split(monkeypatch, tmp_path, dates,
                                              since, until)
    windows = sorted((s, u) for s, u, _c in calls)
    assert windows[0][0] == since
    assert windows[-1][1] == until
    for (_s1, u1), (s2, _u2) in itertools.pairwise(windows):
        assert s2 == u1 + timedelta(days=1), \
            f"windows are not contiguous at {u1} -> {s2}"
    # Every transaction lands in exactly one exported window.
    assert sum(c for _s, _u, c in calls) == len(dates)


def test_split_gives_up_inside_a_one_day_window(tmp_path, monkeypatch):
    """A single day over the cap cannot be bisected further; it is
    reported and skipped rather than exported into a stall."""
    day = date(2026, 5, 4)
    dates = [day] * (download.TRX_EXPORT_CAP + 1)
    paths, count, calls, gaps = _run_split(monkeypatch, tmp_path, dates,
                                          day, day)
    assert count == download.TRX_EXPORT_CAP + 1
    assert calls == []
    assert paths == []
    assert gaps == [(day, day)], "the day it gave up on was not reported"


def test_split_reports_a_window_the_exporter_could_not_download(tmp_path,
                                                                monkeypatch):
    """Under the cap and still no file — UBS answered the click with a
    dialog, or the download timed out. The window is lost to the
    statement PDFs, so the split says which one."""
    since, until = date(2026, 1, 1), date(2026, 3, 31)
    dates = [since + timedelta(days=i % 90) for i in range(50)]
    paths, _count, _calls, gaps = _run_split(
        monkeypatch, tmp_path, dates, since, until,
        export=lambda *_a, **_kw: None)
    assert paths == []
    assert gaps == [(since, until)]


def test_split_reports_no_gap_when_every_window_lands(tmp_path, monkeypatch):
    # The field is always written, so an empty list has to mean covered.
    since, until = date(2024, 1, 1), date(2026, 9, 7)
    span = (until - since).days
    dates = [since + timedelta(days=i % span)
             for i in range(3 * download.TRX_EXPORT_CAP)]
    _p, _c, calls, gaps = _run_split(monkeypatch, tmp_path, dates,
                                     since, until)
    assert len(calls) > 1
    assert gaps == []


def test_both_formats_bisect_on_the_same_cap(tmp_path, monkeypatch):
    """Both formats bisect on the same cap, so neither exports a window
    over it."""
    since, until = date(2024, 1, 1), date(2026, 9, 7)
    span = (until - since).days
    dates = [since + timedelta(days=i % span)
             for i in range(3 * download.TRX_EXPORT_CAP)]
    _p, _c, csv_calls, _g = _run_split(monkeypatch, tmp_path, dates,
                                       since, until, fmt="CSV")
    _p, _c, mt_calls, _g = _run_split(monkeypatch, tmp_path, dates,
                                      since, until, fmt="MT940")
    assert [w[:2] for w in csv_calls] == [w[:2] for w in mt_calls]
    assert len(csv_calls) > 1


def test_split_divides_a_two_day_window_over_the_cap(tmp_path, monkeypatch):
    first, second = date(2026, 5, 4), date(2026, 5, 5)
    dates = [first] * 600 + [second] * 600
    paths, _count, calls, gaps = _run_split(monkeypatch, tmp_path, dates,
                                            first, second)
    assert [c[:2] for c in calls] == [(first, first), (second, second)]
    assert len(paths) == 2 and gaps == []


def test_the_period_popover_names_its_shots_by_the_account(tmp_path,
                                                           monkeypatch):
    seen = []
    page = _FakeTxnPage([])
    _install_fake_txn_page(monkeypatch, page)
    monkeypatch.setattr(
        download, "_set_transaction_period_custom",
        lambda _p, s, u, _d, short_id: seen.append(short_id) or (s, u))
    day = date(2026, 5, 4)
    download._export_with_split(page, _ACCOUNT, day, day, tmp_path, None,
                                depth=0, fmt="CSV",
                                export=lambda *_a, **_k: None)
    assert seen == [download._log_id(_ACCOUNT)]


def test_an_mt940_half_that_raises_costs_that_format_alone(tmp_path,
                                                          monkeypatch):
    since, until = date(2026, 1, 1), date(2026, 3, 31)
    page = _FakeTxnPage([since])
    _install_fake_txn_page(monkeypatch, page)
    monkeypatch.setattr(download, "_dismiss_open_overlays", lambda _p: None)
    monkeypatch.setattr(download, "_export_csv",
                        _recording_exporter([], page))

    def _raise(*_a, **_kw):
        raise RuntimeError("synthetic: the radio label did not show")
    monkeypatch.setattr(download, "_export_mt940", _raise)
    meta = download.export_transactions(page, _ACCOUNT, since, until,
                                        tmp_path, None)
    assert len(meta["csv_filenames"]) == 1 and meta["csv_gaps"] == []
    assert meta["mt940_filenames"] == []
    assert meta["mt940_gaps"] == ["2026-01-01..2026-03-31"]


def test_a_cash_account_whose_export_raised_is_named(tmp_path, monkeypatch):
    def _raise(*_a, **_kw):
        raise RuntimeError("synthetic")
    monkeypatch.setattr(download, "export_transactions", _raise)
    w = download._Walk(args=download.parse_args([]), page=None, context=None,
                       run_dir=tmp_path, since=date(2026, 1, 1),
                       until=date(2026, 1, 31), accounts=[_ACCOUNT],
                       apikey_holder={}, capture=lambda *_a: None)
    assert download._run_transactions(w) == []
    short = download.bronze.short_token(_ACCOUNT["account_id"])
    assert w.missing == [f"transactions: {short}"]


def _cash_export(head: list[str]) -> bytes:
    """An invented transactions CSV: its metadata block, then the data
    header with no row."""
    return ("\ufeff" + "\r\n".join([*head, "Trade date;Booking date"])
            + "\r\n").encode("utf-8")


class _CsvPage:
    """The transactions page's CSV button, whose download is `download`."""

    first = property(lambda self: self)

    def __init__(self, download_):
        self.download = download_

    def locator(self, _selector):
        return self

    def wait_for(self, **_kw):
        pass

    def click(self, **_kw):
        pass

    @contextmanager
    def expect_download(self, **_kw):
        yield types.SimpleNamespace(value=self.download)


@pytest.mark.parametrize("head, kept", [
    (["IBAN:;XX00 0000 0000 0000 0000 0;", "From:;2026-01-01;",
      "Until:;2026-03-31;"], True),
    (["IBAN:;XX00 0000 0000 0000 0000 0;"], True),
    # The head states the span of the booked rows, not the window.
    (["IBAN:;XX00 0000 0000 0000 0000 0;", "From:;2026-02-03;",
      "Until:;2026-03-02;"], True),
    (["IBAN:;;"], True),
    (["Account number:;0000 00000000.00;"], False),
], ids=["the-window", "no-period-lines", "rows-span", "empty-iban",
        "no-iban-line"])
def test_a_cash_export_counts_only_when_its_head_has_an_iban_line(
        tmp_path, monkeypatch, head, kept):
    monkeypatch.setattr(download, "_dismiss_open_overlays", lambda _p: None)
    page = _CsvPage(_Download(_cash_export(head)))
    path = download._export_csv(page, _ACCOUNT, tmp_path, date(2026, 1, 1),
                                date(2026, 3, 31))
    assert (path is not None) is kept
    assert len(list(tmp_path.iterdir())) == kept


def test_a_cash_download_that_breaks_off_counts_as_no_file(tmp_path,
                                                           monkeypatch):
    head = ["IBAN:;XX00 0000 0000 0000 0000 0;"]
    page = _CsvPage(_Download(_cash_export(head), breaks=True))
    assert download._export_csv(page, _ACCOUNT, tmp_path, date(2026, 1, 1),
                                date(2026, 3, 31)) is None
    assert list(tmp_path.iterdir()) == []


def test_export_transactions_records_every_csv_chunk(tmp_path, monkeypatch):
    """run.json carries a list per format: a busy account's CSV is
    several files, and naming only one of them would hide the rest
    from anyone reading the dump's manifest."""
    since, until = date(2024, 1, 1), date(2026, 9, 7)
    span = (until - since).days
    dates = [since + timedelta(days=i % span)
             for i in range(3 * download.TRX_EXPORT_CAP)]
    page = _FakeTxnPage(dates)
    _install_fake_txn_page(monkeypatch, page)
    monkeypatch.setattr(download, "_dismiss_open_overlays", lambda _p: None)
    calls: list[tuple] = []
    exporter = _recording_exporter(calls, page)
    monkeypatch.setattr(download, "_export_csv", exporter)
    monkeypatch.setattr(download, "_export_mt940", exporter)

    meta = download.export_transactions(page, _ACCOUNT, since, until,
                                        tmp_path, None)

    assert meta["transaction_count"] == 3 * download.TRX_EXPORT_CAP
    assert len(meta["csv_filenames"]) > 1
    assert len(meta["mt940_filenames"]) > 1
    assert meta["csv_gaps"] == [] and meta["mt940_gaps"] == []
    written = {p.name for p in (tmp_path / "transactions").iterdir()}
    assert set(meta["csv_filenames"]) <= written


def test_export_transactions_records_a_format_that_produced_nothing(
        tmp_path, monkeypatch):
    """The silent loss this exists to stop: when one format's export
    produces nothing but the other succeeds, the manifest still reads as
    complete and the missing format goes unnoticed."""
    since, until = date(2026, 1, 1), date(2026, 3, 31)
    dates = [since + timedelta(days=i % 90) for i in range(50)]
    page = _FakeTxnPage(dates)
    _install_fake_txn_page(monkeypatch, page)
    monkeypatch.setattr(download, "_dismiss_open_overlays", lambda _p: None)
    calls: list[tuple] = []
    monkeypatch.setattr(download, "_export_csv", lambda *_a, **_kw: None)
    monkeypatch.setattr(download, "_export_mt940",
                        _recording_exporter(calls, page))

    meta = download.export_transactions(page, _ACCOUNT, since, until,
                                        tmp_path, None)

    assert meta["csv_filenames"] == []
    assert meta["csv_gaps"] == ["2026-01-01..2026-03-31"]
    assert len(meta["mt940_filenames"]) == 1
    assert meta["mt940_gaps"] == []


# --------------------------------------------------------------------
# --only: one pass, and a dump that says so
# --------------------------------------------------------------------

def test_only_runs_the_named_pass_and_skips_the_rest(tmp_path, monkeypatch):
    called = []
    for name in ("export_positions", "export_portfolio_transactions",
                 "harvest_documents"):
        monkeypatch.setattr(download, name,
                            (lambda n: lambda *a, **k: called.append(n) or [])(name))
    _mock_playwright_layer(monkeypatch)
    dest = tmp_path / "bronze"
    state = tmp_path / "state.json"
    state.write_text("{}")
    rc = download.main(["--state-path", str(state), "--bronze-dir", str(dest),
                        "--only", "portfolio-transactions", "--no-cards"])
    assert rc == 0
    assert called == ["export_portfolio_transactions"]


def test_a_one_pass_dump_is_not_called_complete(tmp_path, monkeypatch):
    # A reader must not take a dump of one surface for a record of them
    # all.
    for name in ("export_positions", "export_portfolio_transactions",
                 "harvest_documents"):
        monkeypatch.setattr(download, name, lambda *a, **k: [])
    _mock_playwright_layer(monkeypatch)
    dest = tmp_path / "bronze"
    state = tmp_path / "state.json"
    state.write_text("{}")
    download.main(["--state-path", str(state), "--bronze-dir", str(dest),
                   "--only", "documents", "--no-cards"])
    manifest = json.loads(next(dest.glob("*/run.json")).read_text())
    assert manifest["status"] == "partial"
    assert manifest["partial_pass"] == "documents"


def test_a_whole_walk_is_still_complete(tmp_path, monkeypatch):
    rc, dest = _real_run(tmp_path, monkeypatch, "--no-cards")
    assert rc == 0
    manifest = json.loads(next(dest.glob("*/run.json")).read_text())
    assert manifest["status"] == "complete"
    assert "partial_pass" not in manifest


# --------------------------------------------------------------------
# Portfolio transactions: one file per portfolio the exports name
# --------------------------------------------------------------------

def _portfolio_csv(portfolio: str, trade: str) -> bytes:
    return (f"Valuation date;Trade;Portfolio;Amount\n"
            f"01.06.2098;{trade};{portfolio};100.00\n").encode()


_ONE_PORTFOLIO = [{"portfolio_uid": "UID-1", "banking_relation_id": "REL-1"}]


def _portfolio_walk(monkeypatch, tmp_path, answers: dict[str, bytes | None],
                    *, portfolios=_ONE_PORTFOLIO, no_switch=(),
                    missing=None):
    """Run export_portfolio_transactions over a switcher whose entries
    answer with `answers[title]`, with the browser layer stubbed out.
    None is an entry that gave no export; one in `no_switch` cannot be
    switched to."""
    state = {"title": None}
    page = types.SimpleNamespace(url="https://example.invalid/app#/home",
                                 goto=lambda *_a, **_k: None)
    monkeypatch.setattr(download, "_enumerate_portfolios",
                        lambda *_a: portfolios)
    monkeypatch.setattr(download, "_dismiss_open_overlays", lambda _p: None)
    monkeypatch.setattr(download, "_portfolio_switcher_options",
                        lambda _p: list(answers))
    monkeypatch.setattr(
        download, "_switch_portfolio",
        lambda _p, title: title not in no_switch
        and (state.update(title=title) or True))
    monkeypatch.setattr(download, "_apply_portfolio_window",
                        lambda *_a: True)
    monkeypatch.setattr(download, "_click_portfolio_export",
                        lambda _p: answers[state["title"]])
    run_dir = tmp_path / "run"
    results = download.export_portfolio_transactions(
        page, run_dir, date(2098, 1, 1), date(2098, 6, 30), None,
        missing=missing)
    return results, run_dir / "portfolio_transactions"


def test_a_portfolio_reported_twice_keeps_its_first_file(tmp_path,
                                                         monkeypatch):
    # A consolidated view in the switcher answers for a portfolio already
    # fetched. The file kept for that portfolio must survive, and the
    # manifest must name a file that is there.
    results, out = _portfolio_walk(monkeypatch, tmp_path, {
        "Portfolio A": _portfolio_csv("PF-A", "first"),
        "Consolidated": _portfolio_csv("PF-A", "second"),
        "Portfolio B": _portfolio_csv("PF-B", "only"),
    })
    assert [r["portfolio"] for r in results] == ["PF-A", "PF-B"]
    files = {p.name for p in out.iterdir()}
    assert files == {r["filename"] for r in results}
    kept = (out / results[0]["filename"]).read_text(encoding="utf-8")
    assert ";first;" in kept


def test_exports_that_name_no_portfolio_do_not_collide(tmp_path,
                                                       monkeypatch):
    # An export whose first row names no portfolio is filed under the
    # switcher entry it came from, so one cannot overwrite another.
    results, out = _portfolio_walk(monkeypatch, tmp_path, {
        "View 1": _portfolio_csv("", "one"),
        "View 2": _portfolio_csv("", "two"),
    })
    assert [r["portfolio"] for r in results] == [None, None]
    assert len({r["filename"] for r in results}) == 2
    assert {p.name for p in out.iterdir()} == {r["filename"] for r in results}


@pytest.mark.parametrize("positions, named", [
    (None, ["portfolio-transactions: no portfolio"]),
    ("XX0000000022", ["portfolio-transactions: no portfolio"]),
    ("", []),   # cash accounts alone: there is no portfolio
], ids=["no-positions-file", "a-security", "cash-alone"])
def test_a_homepage_without_portfolio_links_is_named_unless_cash_alone(
        tmp_path, monkeypatch, positions, named):
    if positions is not None:
        (tmp_path / "run" / "positions").mkdir(parents=True)
        (tmp_path / "run" / "positions" / "positions.csv").write_bytes(
            _positions_export("PF-0", positions))
    missing: list[str] = []
    results, _out = _portfolio_walk(monkeypatch, tmp_path, {},
                                    portfolios=[], missing=missing)
    assert results == [] and missing == named


def test_a_view_whose_switch_or_export_failed_is_counted(tmp_path,
                                                         monkeypatch):
    missing: list[str] = []
    results, _out = _portfolio_walk(monkeypatch, tmp_path, {
        "Portfolio A": _portfolio_csv("PF-A", "one"),
        "Portfolio B": None,
        "Portfolio C": _portfolio_csv("PF-C", "three"),
    }, no_switch={"Portfolio C"}, missing=missing)
    assert [r["portfolio"] for r in results] == ["PF-A"]
    assert missing == ["portfolio-transactions: 2 of 3 views"]


@pytest.mark.parametrize("portfolios, named", [
    (_ONE_PORTFOLIO + [{"portfolio_uid": "UID-2",
                        "banking_relation_id": "REL-1"}],
     ["portfolio-transactions: 1 of 2 views"]),
    (_ONE_PORTFOLIO, []),   # one portfolio and its consolidated view
], ids=["two-linked", "one-linked"])
def test_every_export_naming_one_portfolio_counts_when_more_are_linked(
        tmp_path, monkeypatch, caplog, portfolios, named):
    missing: list[str] = []
    with caplog.at_level("INFO", logger="ubs-web.download"):
        _portfolio_walk(monkeypatch, tmp_path, {
            "Portfolio A": _portfolio_csv("PF-A", "one"),
            "Portfolio B": _portfolio_csv("PF-A", "one"),
        }, portfolios=portfolios, missing=missing)
    assert missing == named
    assert "the export names a portfolio already fetched" in caplog.text


def test_a_consolidated_view_beside_its_portfolios_is_no_loss(tmp_path,
                                                              monkeypatch):
    missing: list[str] = []
    _portfolio_walk(monkeypatch, tmp_path, {
        "Portfolio A": _portfolio_csv("PF-A", "one"),
        "Consolidated": _portfolio_csv("PF-A", "one"),
        "Portfolio B": _portfolio_csv("PF-B", "two"),
    }, portfolios=_ONE_PORTFOLIO + [{"portfolio_uid": "UID-2",
                                     "banking_relation_id": "REL-1"}],
        missing=missing)
    assert missing == []


# --------------------------------------------------------------------
# --dry-run: the plan names the passes a real run would make
# --------------------------------------------------------------------

def test_the_dry_run_plan_follows_only_and_no_cards():
    plan = download.dry_run_plan(download.parse_args(["--dry-run"]), 2)
    assert "2 cash account(s)" in plan and "card roster" in plan
    assert "statement PDFs" in plan

    only_cards = download.dry_run_plan(
        download.parse_args(["--dry-run", "--only", "cards"]), 2)
    assert "card roster" in only_cards
    assert "cash account" not in only_cards
    assert "securities-transaction" not in only_cards

    no_cards = download.dry_run_plan(
        download.parse_args(["--dry-run", "--no-cards"]), 2)
    assert "card" not in no_cards

    only_rates = download.dry_run_plan(
        download.parse_args(["--dry-run", "--only", "rates"]), 2)
    assert only_rates == ("would export the interest conditions of 2 cash "
                          "account(s), and of the legacy list's other "
                          "accounts")

    assert download.dry_run_plan(download.parse_args(
        ["--dry-run", "--only", "cards", "--no-cards"]), 2) == "nothing"


class _CapturePage:
    """The slice of a page a landmark capture touches."""

    def __init__(self, html="<html></html>", *, shot_raises=False):
        self._html, self._shot_raises = html, shot_raises
        self.context = types.SimpleNamespace(cookies=lambda: [])

    def content(self):
        return self._html

    def evaluate(self, script):
        return self._html

    def screenshot(self, **kwargs):
        if self._shot_raises:
            raise RuntimeError("synthetic screenshot failure")
        Path(kwargs["path"]).write_bytes(b"png")


def test_a_failed_landmark_screenshot_never_raises(tmp_path, monkeypatch):
    # A debug capture must not take down the walk it diagnoses.
    monkeypatch.setenv(login.CONTRACT_NUMBER_ENV, "12345678")
    download.maybe_screenshot(
        _CapturePage("<div>12345678</div>", shot_raises=True),
        tmp_path, "home-rendered")
    (html,) = tmp_path.glob("*-home-rendered.html")
    assert "12345678" not in html.read_text()
