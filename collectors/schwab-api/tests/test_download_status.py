"""Status-lifecycle tests for download.py's run.json manifest.

download.run() drops a ``{"status": "in-progress"}`` marker at run-dir
creation and atomically overwrites it with ``{"status": "complete", ...}``
at the end. These tests drive run() with the Schwab client and every
network fetch stubbed (no network), asserting:
  * a clean run leaves run.json status=complete + all load inputs, each
    data artifact zstd-compressed in place (.json.zst) while run.json
    itself stays uncompressed
  * a mid-walk crash leaves run.json status=in-progress (so prune can
    reclaim the dump once quiescent) and no terminal manifest, and so
    does a `--debug` walk that dies at the token refresh
  * --dry-run creates no run dir at all (nothing for prune to see)

Synthetic account hash / values only.
"""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402

ACCT_PLAIN = "00000001"
ACCT_HASH = "HASH00000000000000000001"


def _stub_schwab(monkeypatch, *, open_orders_raises: bool = False) -> None:
    """Install a fake ``schwab`` module + stub every network boundary
    download.run() touches, so run() executes end-to-end offline. The
    client secret comes from the environment, as the wrapper's env file
    sets it."""
    monkeypatch.setenv("SCHWAB_CLIENT_SECRET", "synthetic-secret")
    fake = types.ModuleType("schwab")
    fake.auth = types.SimpleNamespace(
        client_from_access_functions=lambda *_a, **_kw: object())
    monkeypatch.setitem(sys.modules, "schwab", fake)

    monkeypatch.setattr(download, "configure_timeout", lambda *_a, **_k: None)
    monkeypatch.setattr(download, "fetch_account_numbers",
                        lambda _c, **_k: [{"accountNumber": ACCT_PLAIN,
                                           "hashValue": ACCT_HASH}])
    monkeypatch.setattr(download, "fetch_user_preference",
                        lambda _c, **_k: {"accounts": []})
    monkeypatch.setattr(download, "fetch_accounts_with_positions",
                        lambda _c, **_k: [])
    monkeypatch.setattr(download, "fetch_transactions",
                        lambda _c, _h, _s, _e, **_k: [])

    def _open_orders(_c, _s, _e, **_k):
        if open_orders_raises:
            raise RuntimeError("simulated crash fetching open orders")
        return []
    monkeypatch.setattr(download, "fetch_open_orders", _open_orders)


def _argv(token: Path, dest: Path, *extra: str) -> list[str]:
    # --no-instruments: the instrument lookup is default-on, but these tests
    # cover the run-status lifecycle, not the marketdata fetch — skip it so
    # they stay offline and their terminal-artifact assertions hold.
    return ["--token-path", str(token), "--bronze-dir", str(dest),
            "--client-id", "synthetic-id",
            "--no-instruments", *extra]


def _run_dirs(dest: Path) -> list[Path]:
    return [p for p in dest.iterdir() if p.is_dir()]


def test_complete_run_writes_status_complete(tmp_path, monkeypatch):
    _stub_schwab(monkeypatch)
    token = tmp_path / "token.json"
    token.write_text("{}")
    dest = tmp_path / "bronze"
    dest.mkdir()

    assert download.main(_argv(token, dest)) == 0

    dirs = _run_dirs(dest)
    assert len(dirs) == 1
    run_dir = dirs[0]
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["status"] == "complete"
    assert meta["accounts"] == 1
    # Each data artifact is zstd-compressed in place as it lands: the
    # .json.zst twin exists, the plain .json does not, and load resolves
    # the on-disk variant transparently. open_orders.json is the terminal
    # data artifact (last one a complete run writes unconditionally).
    from collectorkit import compress
    for name in ("account_numbers.json", "user_preference.json",
                 "accounts_positions.json", "transactions_000.json",
                 "open_orders.json"):
        assert (run_dir / (name + ".zst")).is_file()
        assert not (run_dir / name).exists()
        assert compress.resolve_variant(run_dir / name) == \
            run_dir / (name + ".zst")
    # run.json is NEVER compressed: the status-lifecycle manifest stays
    # uncompressed + greppable for prune/load to read directly.
    assert (run_dir / "run.json").is_file()
    assert not (run_dir / "run.json.zst").exists()
    # No --debug ⇒ no capture dir: debug artifacts are opt-in.
    assert not (run_dir / "screenshots").exists()


def _transactions_until_refused(monkeypatch, refused):
    """Schwab refuses the windows whose start year `refused` names."""
    def fetch(_c, _h, start, _e, **_k):
        if refused(start.year):
            raise download.BadRequest("Schwab API returned HTTP 400: synthetic")
        return []
    monkeypatch.setattr(download, "fetch_transactions", fetch)
    monkeypatch.setattr(download, "TRANSACTION_WINDOW_PAUSE_S", 0)


def test_years_before_what_schwab_serves_are_left_out(tmp_path, monkeypatch):
    """`--lookback all` asks for thirty years. The ones Schwab refuses at
    the start cost the account none of its other years."""
    _stub_schwab(monkeypatch)
    _transactions_until_refused(monkeypatch, lambda year: year < 2020)
    token = tmp_path / "token.json"
    token.write_text("{}")
    dest = tmp_path / "bronze"
    dest.mkdir()

    assert download.main(_argv(token, dest, "--lookback", "2010-01-01")) == 0

    [run_dir] = _run_dirs(dest)
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["status"] == "complete"
    assert meta["transaction_windows"] == len(
        list(run_dir.glob("transactions_*.json.zst"))) > 0


@pytest.mark.parametrize("refused", [
    lambda year: year == 2015,      # after an accepted window: a gap
    lambda year: True,              # every one: no old year's refusal
], ids=["a-gap", "every-window"])
def test_any_other_refused_window_ends_the_run(tmp_path, monkeypatch, refused):
    _stub_schwab(monkeypatch)
    _transactions_until_refused(monkeypatch, refused)
    token = tmp_path / "token.json"
    token.write_text("{}")
    dest = tmp_path / "bronze"
    dest.mkdir()

    with pytest.raises(SystemExit, match="HTTP 400"):
        download.main(_argv(token, dest, "--lookback", "2010-01-01"))
    [run_dir] = _run_dirs(dest)
    assert json.loads((run_dir / "run.json").read_text()) == {
        "status": "in-progress"}


def test_crash_mid_walk_leaves_status_in_progress(tmp_path, monkeypatch):
    _stub_schwab(monkeypatch, open_orders_raises=True)
    token = tmp_path / "token.json"
    token.write_text("{}")
    dest = tmp_path / "bronze"
    dest.mkdir()

    with pytest.raises(RuntimeError):
        download.main(_argv(token, dest))

    dirs = _run_dirs(dest)
    assert len(dirs) == 1
    run_dir = dirs[0]
    meta = json.loads((run_dir / "run.json").read_text())
    # Terminal manifest never written ⇒ marker still in-progress; prune
    # classifies this NON_COMPLETE and reclaims it once quiescent.
    assert meta == {"status": "in-progress"}
    assert not (run_dir / "open_orders.json").exists()


def test_a_failed_token_refresh_leaves_an_in_progress_shell(tmp_path,
                                                          monkeypatch):
    # --debug builds the HTTP trace before the first request; the manifest
    # lands before it, so the shell is one load skips and prune reclaims.
    _stub_schwab(monkeypatch)

    def _rejected(_c, **_k):
        raise SystemExit("Schwab rejected the stored OAuth token")
    monkeypatch.setattr(download, "fetch_account_numbers", _rejected)
    token = tmp_path / "token.json"
    token.write_text("{}")
    dest = tmp_path / "bronze"
    dest.mkdir()

    with pytest.raises(SystemExit):
        download.main(_argv(token, dest, "--debug"))

    dirs = _run_dirs(dest)
    assert len(dirs) == 1
    assert json.loads((dirs[0] / "run.json").read_text()) == {
        "status": "in-progress"}


def test_dry_run_creates_no_run_dir(tmp_path, monkeypatch):
    _stub_schwab(monkeypatch)
    token = tmp_path / "token.json"
    token.write_text("{}")
    dest = tmp_path / "bronze"
    dest.mkdir()

    assert download.main(_argv(token, dest, "--dry-run")) == 0
    # --dry-run returns before the run dir is minted, so there is no
    # shell and no run.json for prune to see.
    assert _run_dirs(dest) == []


def test_dry_run_with_debug_still_creates_no_run_dir(tmp_path, monkeypatch):
    _stub_schwab(monkeypatch)
    token = tmp_path / "token.json"
    token.write_text("{}")
    dest = tmp_path / "bronze"
    dest.mkdir()

    assert download.main(_argv(token, dest, "--dry-run", "--debug")) == 0
    # A dry-run mints no run dir, so the trace has nowhere to land:
    # HttpTrace(None) swallows the records rather than resurrecting a
    # bronze shell that load/prune would then have to reason about.
    assert _run_dirs(dest) == []


def test_an_oauth_error_in_mid_run_names_the_login(tmp_path, monkeypatch):
    """The access token can run out between two requests of one run. The
    refresh that fails then is explained like one at the first request."""
    class FakeOAuthError(Exception):
        pass

    _stub_schwab(monkeypatch)
    monkeypatch.setattr(download._tokenclient, "oauth_error_types",
                        lambda: (FakeOAuthError,))

    def _expired(_c, **_k):
        raise FakeOAuthError("invalid_grant: synthetic")
    monkeypatch.setattr(download, "fetch_accounts_with_positions", _expired)
    token = tmp_path / "token.json"
    token.write_text("{}")
    dest = tmp_path / "bronze"
    dest.mkdir()

    with pytest.raises(SystemExit) as caught:
        download.main(_argv(token, dest))
    message = str(caught.value)
    assert "Schwab rejected the stored OAuth token" in message
    assert "schwab-api login" in message
    [run_dir] = _run_dirs(dest)
    assert json.loads((run_dir / "run.json").read_text()) == {
        "status": "in-progress"}


def test_open_orders_keep_every_status_that_is_not_terminal(monkeypatch):
    """A terminal order is left out. An open one stays, and so does one
    with a status the terminal list does not know."""
    from datetime import date

    orders = [{"orderId": 1, "status": "FILLED"},
              {"orderId": 2, "status": "WORKING"},
              {"orderId": 3, "status": "SOME_LATER_STATUS"},
              {"orderId": 4, "status": "CANCELED"},
              {"orderId": 5}]
    monkeypatch.setattr(download, "_request_json",
                        lambda what, call, **_k: orders)
    kept = download.fetch_open_orders(object(), date(2024, 1, 1),
                                      date(2024, 12, 31))
    assert [o["orderId"] for o in kept] == [2, 3, 5]
