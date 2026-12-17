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
from datetime import date
from pathlib import Path

import pytest

import download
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

    def _download(_page, _route, _out, *, filename, label, timeout_ms, **_kw):
        tries.append((label, timeout_ms))
        if label == "default" and timeout_ms == 60_000:
            return None
        return {"filename": filename}
    monkeypatch.setattr(download, "_enumerate_portfolios", _home)
    monkeypatch.setattr(download, "_download_positions_csv", _download)
    results = download.export_positions(object(), tmp_path, None,
                                        missing=missing)
    # By way of the homepage, which the open view is left for.
    assert tries == ["home", ("default", 60_000), (short, 60_000),
                     "home", ("default", 180_000)]
    assert missing == []
    assert results == [
        {"filename": "positions.csv"},
        {"filename": f"positions_{short}.csv", "portfolio_uid": "UID-1",
         "banking_relation_id": "REL-1"}]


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


def _portfolio_walk(monkeypatch, tmp_path, answers: dict[str, bytes]):
    """Run export_portfolio_transactions over a switcher whose entries
    answer with `answers[title]`, with the browser layer stubbed out."""
    state = {"title": None}
    page = types.SimpleNamespace(url="https://example.invalid/app#/home",
                                 goto=lambda *_a, **_k: None)
    monkeypatch.setattr(download, "_enumerate_portfolios", lambda *_a: [
        {"portfolio_uid": "UID-1", "banking_relation_id": "REL-1"}])
    monkeypatch.setattr(download, "_dismiss_open_overlays", lambda _p: None)
    monkeypatch.setattr(download, "_portfolio_switcher_options",
                        lambda _p: list(answers))
    monkeypatch.setattr(download, "_switch_portfolio",
                        lambda _p, title: state.update(title=title) or True)
    monkeypatch.setattr(download, "_apply_portfolio_window",
                        lambda *_a: True)
    monkeypatch.setattr(download, "_click_portfolio_export",
                        lambda _p: answers[state["title"]])
    run_dir = tmp_path / "run"
    results = download.export_portfolio_transactions(
        page, run_dir, date(2098, 1, 1), date(2098, 6, 30), None)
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
