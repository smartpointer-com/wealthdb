"""
run()'s run dir and manifest, with the browser and each step of the walk
stubbed.

A run opens its dir with an in-progress run.json and ends it with the
complete manifest. A document that does not arrive as a PDF is left out and
the run is short; a run that finds no customer id does not finish. A crash
in between leaves the in-progress dir for the crash-cleanup trap, which
removes it, or keeps it under --debug. A run never writes into a dir of the
same name, and a dry run checks its landmarks and writes nothing. Nothing is
launched and nothing reaches the network; ids and files are invented.
"""

from __future__ import annotations

import contextlib
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402
import landmarks as sq  # noqa: E402
from collectorkit import bronze, cli  # noqa: E402

# The walk fixture stubs fetch_document; the document tests put it back.
_REAL_FETCH_DOCUMENT = download.fetch_document

LOOKBACK = "2025-01-01"
CUSTOMER = "000000"
ACCOUNTS = [{"account_product": "Trading", "account_external_id": CUSTOMER}]
DOC = {"doc_id": "AAAA-0001", "doc_type": "Statement", "customer_id": CUSTOMER,
       "contract_no": None, "date": "20250131", "target_user": "PERSON",
       "fetch_url": "https://example.invalid/getPdfDocument/AAAA-0001"}


class _Page:
    def __init__(self):
        self.visited = []

    def goto(self, url, **_kwargs):
        self.visited.append(url)

    def wait_for_selector(self, _selector, **_kwargs):
        pass


class _Context:
    def __init__(self, page):
        self._page = page

    def new_page(self):
        return self._page

    def close(self):
        pass


class _Browser:
    def close(self):
        pass


def _write(run_dir: Path, name: str, data: bytes = b"synthetic") -> Path:
    path = run_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def walk(monkeypatch, tmp_path):
    """A browser that starts nothing, a session that is valid, and a walk
    whose every step writes an invented file. `walk.page` is the page;
    `walk.main(*flags)` runs a download into `walk.bronze`."""
    fake = types.ModuleType("playwright.sync_api")
    fake.sync_playwright = lambda: contextlib.nullcontext(object())
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)

    page = _Page()
    monkeypatch.setattr(download, "_new_context",
                        lambda _p, _state: (_Browser(), _Context(page)))
    monkeypatch.setattr(download, "_verify_session", lambda _page: None)

    def scrape_accounts(_page, run_dir):
        _write(run_dir, "accounts.json", json.dumps(ACCOUNTS).encode())
        return ACCOUNTS

    def export_transactions_window(_page, run_dir, since, until):
        _write(run_dir, "transactions_000.csv")
        return {"file": "transactions_000.csv",
                "window_start": since.isoformat(),
                "window_end": until.isoformat(),
                "source_filename": "transactions.csv"}

    steps = {
        "scrape_accounts": scrape_accounts,
        "export_positions": lambda _page, run_dir: (
            _write(run_dir, "positions.xls"), CUSTOMER),
        "export_list_of_assets": lambda _page, run_dir: _write(
            run_dir, "list_of_assets.xls"),
        "export_account_overview": lambda _page, run_dir: _write(
            run_dir, "account_overview.pdf"),
        "scrape_position_details": lambda _page, run_dir: [],
        "export_transactions_window": export_transactions_window,
        "navigate_to_documents": lambda _page: None,
        "set_documents_period": lambda _page, since, until: None,
        "discover_documents": lambda _page: [DOC],
        "fetch_document": lambda _context, _doc, target: _write(
            target.parent, target.name, b"%PDF-1.4 synthetic"),
    }
    for name, step in steps.items():
        monkeypatch.setattr(download, name, step)

    bronze_dir = tmp_path / "bronze"
    bronze_dir.mkdir()

    def main(*flags):
        return download.main(["--bronze-dir", str(bronze_dir),
                              "--lookback", LOOKBACK, *flags])

    return types.SimpleNamespace(page=page, bronze=bronze_dir, main=main)


def _crash_in_accounts(monkeypatch) -> list:
    """Make the walk's first step raise, and return the run.json it saw."""
    seen = []

    def scrape_accounts(_page, run_dir):
        seen.append(json.loads((run_dir / "run.json").read_text()))
        raise RuntimeError("synthetic export timeout")

    monkeypatch.setattr(download, "scrape_accounts", scrape_accounts)
    return seen


def test_a_run_ends_with_the_complete_manifest(walk):
    assert walk.main() == 0
    (run_dir,) = walk.bronze.iterdir()
    since, until = download.cli.resolve_lookback(download.parse_args(
        ["--lookback", LOOKBACK]))
    assert json.loads((run_dir / "run.json").read_text()) == {
        "status": "complete",
        "timestamp": run_dir.name,
        "customer_id": CUSTOMER,
        "accounts": {"file": "accounts.json", "entries": ACCOUNTS},
        "transactions": [{"file": "transactions_000.csv",
                          "window_start": since.isoformat(),
                          "window_end": until.isoformat(),
                          "source_filename": "transactions.csv"}],
        "documents": [{"file": "documents/AAAA-0001.pdf",
                       "doc_id": "AAAA-0001", "doc_type": "Statement",
                       "contract_no": None, "date": "20250131",
                       "target_user": "PERSON"}],
        "documents_window": {"start": since.isoformat(),
                             "end": until.isoformat()},
        "positions": {"file": "positions.xls"},
        "position_details": {"file": "position_details.json", "entries": []},
        "list_of_assets": {"file": "list_of_assets.xls"},
        "account_overview": {"file": "account_overview.pdf"},
    }
    assert bronze.manifest_is_complete(run_dir)


def test_a_crash_removes_the_in_progress_dir(walk, monkeypatch):
    seen = _crash_in_accounts(monkeypatch)
    with pytest.raises(RuntimeError, match="synthetic export timeout"):
        walk.main()
    assert seen == [{"status": "in-progress"}]
    assert list(walk.bronze.iterdir()) == []


def test_a_crash_under_debug_keeps_the_in_progress_dir(walk, monkeypatch):
    _crash_in_accounts(monkeypatch)
    with pytest.raises(RuntimeError, match="synthetic export timeout"):
        walk.main("--debug")
    (run_dir,) = walk.bronze.iterdir()
    assert json.loads((run_dir / "run.json").read_text()) == {
        "status": "in-progress"}


def test_a_dump_of_the_same_name_is_left_as_it_is(walk, monkeypatch):
    slug = "20250101T000000Z"
    monkeypatch.setattr(bronze, "ts_slug", lambda now=None: slug)
    _write(walk.bronze / slug, "run.json", b'{"status": "complete"}')
    with pytest.raises(FileExistsError):
        walk.main()
    assert [p.name for p in (walk.bronze / slug).iterdir()] == ["run.json"]
    assert (walk.bronze / slug / "run.json").read_bytes() == \
        b'{"status": "complete"}'


def test_another_runs_unfinished_dump_of_the_same_name_is_left(walk,
                                                               monkeypatch):
    # Two runs in one second: the second may not remove the first one's
    # dir, which is still being written.
    slug = "20250101T000000Z"
    monkeypatch.setattr(bronze, "ts_slug", lambda now=None: slug)
    _write(walk.bronze / slug, "run.json", b'{"status": "in-progress"}')
    _write(walk.bronze / slug, "accounts.json", b"[]")
    with pytest.raises(FileExistsError):
        walk.main()
    assert sorted(p.name for p in (walk.bronze / slug).iterdir()) == [
        "accounts.json", "run.json"]


def test_a_dry_run_checks_the_landmarks_and_writes_nothing(walk):
    assert walk.main("--dry-run") == 0
    base = sq.TRADING_PLATFORM_BASE_URL
    assert walk.page.visited == [base + sq.ROUTE_TRANSACTIONS,
                                 base + sq.ROUTE_PORTFOLIO_OVERVIEW]
    assert list(walk.bronze.iterdir()) == []


# ---- documents -------------------------------------------------------------

DOC_2 = {**DOC, "doc_id": "AAAA-0002",
         "fetch_url": "https://example.invalid/getPdfDocument/AAAA-0002"}


class _Answer:
    def __init__(self, body: bytes, status: int = 200):
        self._body, self.status, self.status_text = body, status, "Synthetic"
        self.ok = status < 400

    def body(self):
        return self._body


@pytest.fixture
def fetch(walk, monkeypatch):
    real = _REAL_FETCH_DOCUMENT
    monkeypatch.setattr(download, "fetch_document", real)
    monkeypatch.setattr(download, "discover_documents",
                        lambda _page: [DOC, DOC_2])

    def answers(by_id: dict) -> None:
        def get(url):
            answer = by_id[url.rsplit("/", 1)[1]]
            if isinstance(answer, Exception):
                raise answer
            return answer
        monkeypatch.setattr(_Context, "request",
                            types.SimpleNamespace(get=get), raising=False)
    return answers


@pytest.mark.parametrize("bad, error", [
    # F5 answers 200 with its sign-in page once the session has ended.
    (_Answer(b"<html>Sign in</html>"), "the answer is not a PDF"),
    (_Answer(b"gone", status=404), "HTTP 404 Synthetic"),
    (RuntimeError("connection reset"), "RuntimeError: connection reset"),
])
def test_a_document_that_is_no_pdf_is_left_out_and_the_run_is_short(
        walk, fetch, caplog, bad, error):
    fetch({"AAAA-0001": bad, "AAAA-0002": _Answer(b"%PDF-1.4 synthetic")})
    assert walk.main() == cli.EXIT_SHORT
    (run_dir,) = walk.bronze.iterdir()
    assert [p.name for p in (run_dir / "documents").iterdir()] == [
        "AAAA-0002.pdf"]
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["status"] == "complete"
    assert [d["doc_id"] for d in meta["documents"]] == ["AAAA-0002"]
    assert meta["failed_documents"] == [{
        "doc_id": "AAAA-0001", "doc_type": "Statement", "date": "20250131",
        "error": error}]
    assert "AAAA-0001" not in caplog.text


def test_a_stored_file_that_is_no_pdf_is_fetched_again(walk, tmp_path):
    def dump(slug: str, status: str) -> Path:
        run_dir = walk.bronze / slug
        _write(run_dir, "run.json", json.dumps({"status": status}).encode())
        return run_dir
    done = dump("20250101T000000Z", "complete")
    _write(done, "documents/GOOD.pdf", b"%PDF-1.4 synthetic")
    _write(done, "documents/PAGE.pdf", b"<html>Sign in</html>")
    _write(dump("20250102T000000Z", "in-progress"), "documents/HALF.pdf",
           b"%PDF-1.4 synthetic")
    assert download.collect_existing_doc_ids(walk.bronze) == {"GOOD"}


# ---- the customer id -------------------------------------------------------

def _no_customer_id(monkeypatch, accounts: list) -> None:
    def scrape_accounts(_page, run_dir):
        _write(run_dir, "accounts.json", json.dumps(accounts).encode())
        return accounts
    monkeypatch.setattr(download, "scrape_accounts", scrape_accounts)
    monkeypatch.setattr(download, "export_positions", lambda _page, run_dir: (
        _write(run_dir, "positions.xls"), None))
    monkeypatch.setattr(download, "discover_documents", lambda _page: [])


def test_the_one_listed_account_gives_the_customer_id(walk, monkeypatch):
    _no_customer_id(monkeypatch, ACCOUNTS)
    assert walk.main() == 0
    (run_dir,) = walk.bronze.iterdir()
    assert json.loads((run_dir / "run.json").read_text())[
        "customer_id"] == CUSTOMER


@pytest.mark.parametrize("accounts", [[], [
    {"account_product": "Trading", "account_external_id": "000001"},
    {"account_product": "Trading", "account_external_id": "000002"}]])
def test_a_run_without_a_customer_id_does_not_finish(walk, monkeypatch,
                                                     accounts):
    # `load` refuses such a dump, and with it every later one.
    _no_customer_id(monkeypatch, accounts)
    with pytest.raises(SystemExit, match="customer id"):
        walk.main()
    assert list(walk.bronze.iterdir()) == []
