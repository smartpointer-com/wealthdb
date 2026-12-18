"""Unit tests for cointracking download.py's argument parsing and manifest.

The browser/export paths are exercised live, not here. This covers the
shared-flag surface: cointracking always exports the complete trade history
(its holdings replay needs every row), so it accepts --lookback purely for
fleet uniformity and treats it as a no-op (logs a warning); and
--debug, which gates the bronze-resident DOM/screenshot captures. It also
covers the terminal run.json write, the masked id in a logged error and the
exit status.
"""
from __future__ import annotations

import contextlib
import sys
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
COLLECTOR = HERE.parent
sys.path.insert(0, str(COLLECTOR))

import download  # noqa: E402
from collectorkit import bronze, cli  # noqa: E402


def test_lookback_flag():
    # Accepted for fleet uniformity; the value is still validated
    # against the shared presets so a typo fails loudly.
    assert download.parse_args(["--lookback", "2y"]).lookback == "2y"
    assert download.parse_args([]).lookback is None
    with pytest.raises(SystemExit):
        download.parse_args(["--lookback", "1m"])  # not a preset


def test_debug_flag():
    # Gates the DOM + screenshot captures under <run>/screenshots/ (the
    # discovery page, and any portfolio that failed). Off by default: a
    # routine dump holds only what `load` reads.
    assert download.parse_args(["--debug"]).debug is True
    assert download.parse_args([]).debug is False


def test_a_failure_is_logged_without_the_portfolio_id():
    # Playwright quotes the URL it was navigating to.
    error = RuntimeError(
        "Timeout 30000ms exceeded at https://cointracking.info/"
        "overview.php?change_user=100000001")
    assert download._masked(error, 100000001) == (
        "Timeout 30000ms exceeded at https://cointracking.info/"
        "overview.php?change_user=…0001")


def test_write_manifest_finishes_the_run(tmp_path):
    # The terminal manifest overwrites the in-progress marker and lists
    # the files each downloaded portfolio left on disk.
    run = bronze.open_run(tmp_path, "20260101T000000Z")
    assert bronze.read_manifest(run.dir / "run.json") == {"status": "in-progress"}
    for kind in ("trades", "balance", "overview"):
        path = run.dir / "cu_7" / f"{kind}.csv"
        path.parent.mkdir(exist_ok=True)
        path.write_text("a,b\n")
    download.write_manifest(run, [{"id": 7, "name": "Example"}],
                            "20260101T000000Z", 1767225600,
                            failures=[{"id": "8", "name": "Other",
                                       "error": "boom"}])
    meta = bronze.read_manifest(run.dir / "run.json")
    assert meta["status"] == "complete"
    assert meta["utc"] == "20260101T000000Z"
    assert meta["snapshot_at"] == 1767225600
    assert meta["files"] == {"cu_7": {"trades": "cu_7/trades.csv",
                                      "balance": "cu_7/balance.csv",
                                      "overview": "cu_7/overview.csv"}}
    assert meta["failures"] == [{"id": "8", "name": "Other", "error": "boom"}]


ONE, TWO = {"id": "1", "name": "One"}, {"id": "2", "name": "Two"}


@pytest.mark.parametrize("listed, cached, broken, status", [
    ([ONE, TWO], [], (), cli.EXIT_OK),
    ([ONE, TWO], [], ("2",), cli.EXIT_SHORT),
    ([ONE, TWO], [], ("1", "2"), cli.EXIT_FAILED),
    # No longer linked: the cache alone knows it, in every run to come.
    ([ONE], [TWO], ("2",), cli.EXIT_OK),
    # Missed by the discovery, but there.
    ([ONE], [TWO], (), cli.EXIT_OK),
    ([ONE], [TWO], ("1",), cli.EXIT_SHORT),
])
@pytest.mark.parametrize("flags", [[], ["--dry-run"]])
def test_a_failed_portfolio_sets_the_exit_status(
        monkeypatch, tmp_path, listed, cached, broken, status, flags):
    def download_portfolio(page, portfolio, run_dir, dry_run):
        if portfolio["id"] in broken:
            raise RuntimeError("no Export button")
    _wire(monkeypatch)
    monkeypatch.setattr(download, "discover_portfolios", lambda page: listed)
    monkeypatch.setattr(download, "download_portfolio", download_portfolio)
    download.save_known_portfolios(tmp_path, cached)
    assert _main(tmp_path, *flags) == status


def test_a_signed_out_session_needs_a_person(monkeypatch, tmp_path, caplog):
    class Page:
        def goto(self, *a, **kw):
            pass

        def locator(self, selector):
            return types.SimpleNamespace(
                count=lambda: int(selector == download.UNAUTH_MARKER))
    _wire(monkeypatch, Page())
    assert _main(tmp_path) == cli.EXIT_NEEDS_PERSON
    assert "cointracking login" in caplog.text
    (run_dir,) = bronze.iter_run_dirs(tmp_path)
    assert bronze.read_manifest(run_dir / "run.json") == {
        "status": "in-progress"}


def _main(tmp_path, *flags) -> int:
    return download.main(["--bronze-dir", str(tmp_path), "--profile-dir",
                          str(tmp_path / "profile"), *flags])


def _wire(monkeypatch, page=None) -> None:
    """A fake Playwright whose browser opens `page`."""
    context = types.SimpleNamespace(new_page=lambda: page, close=lambda: None)

    @contextlib.contextmanager
    def sync_playwright():
        yield types.SimpleNamespace(firefox=types.SimpleNamespace(
            launch_persistent_context=lambda **kw: context))
    stub = types.ModuleType("playwright.sync_api")
    stub.sync_playwright = sync_playwright
    monkeypatch.setitem(sys.modules, "playwright",
                        types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", stub)
    monkeypatch.setattr(download.launch, "prepare_profile_dir", lambda p: p)
