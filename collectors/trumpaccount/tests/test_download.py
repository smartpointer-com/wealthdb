"""Unit tests for download.walk() against a fake data API: the run layout
and its manifest, the 530A filter, paging by `next` and a `next` refused,
the transfers kept and their contribution detail, the positions the
orders name, the trade confirmations (listed per trade date, the
presigned download), the gift feeds read to their first page only,
--dry-run, the listings and PDFs that make a run short, the account lists
that fail a run, and a bearer refused mid-run. Synthetic values only."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import download
import robinhood as rh

ACCOUNT = "000000000001"
OTHER = "000000000002"
INSTRUMENT = "00000000-0000-4000-8000-000000000001"
POSITION = f"https://api.robinhood.com/positions/{ACCOUNT}/{INSTRUMENT}/"
LINK = "https://bucket.s3.amazonaws.com/doc.pdf?X-Amz-Signature=synthetic"
PDF = b"%PDF-1.4 synthetic"


def _order(n: int, day: str) -> dict:
    return {"id": f"order-{n}", "position": POSITION,
            "instrument_id": INSTRUMENT, "side": "buy", "state": "filled",
            "executions": [{"id": f"exec-{n}", "quantity": "0.10000000",
                            "price": "100.00", "trade_execution_date": day}]}


class FakeApi:
    """Routes the walk's calls to canned bodies and records them. `fail`
    answers HTTP 500 on paths that contain one of its parts; `answers`
    replaces the answer of an exact path."""

    def __init__(self, *, fail: tuple = (), refuse: str | None = None,
                 answers: dict | None = None):
        self.fail = fail
        self.refuse = refuse
        self.answers = answers or {}
        self.gets: list[str] = []
        self.documents: list[str] = []

    def get_json(self, url):
        assert rh.is_api_url(url), url
        self.gets.append(url)
        parts = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        path = parts.path
        if self.refuse and self.refuse in path:
            raise rh.BearerEnded("HTTP 401")
        if any(f in path for f in self.fail):
            return 500, None
        if path in self.answers:
            return self.answers[path]
        if path == "/accounts/":
            return 200, {"next": None, "results": [
                {"account_number": ACCOUNT,
                 "brokerage_account_type": "plan_530a_trump"},
                {"account_number": OTHER,
                 "brokerage_account_type": "individual"}]}
        if path == "/orders/":
            if "cursor" in q:
                return 200, {"next": None, "results": [_order(2, "2026-01-05")]}
            return 200, {"next": "https://api.robinhood.com/orders/?cursor=c2",
                         "results": [_order(1, "2026-01-02")]}
        if path.startswith("/positions/"):
            return 200, {"quantity": "0.20000000", "instrument_id": INSTRUMENT}
        if path == "/dividends/":
            return 200, {"next": None, "results": []}
        if path.startswith("/portfolio/performance/"):
            return 200, {"lines": []}
        if path == "/psp/gifts/history/":
            return 200, {"next": None, "results": []}
        if path == "/rad/gifting/gifts":
            return 200, {"nextCursor": ""}
        if path == "/documents/edocs_v2/custodial/":
            day = q["date"]
            return 200, {"next": None, "results": [{
                "edoc_id": f"doc-{day}", "date": day,
                "edoc_type": rh.TRADE_CONFIRM,
                "download_request_url":
                    "https://api.robinhood.com/documents/edocs_v2/custodial/"
                    f"download/?date={day}"}]}
        if path == "/documents/edocs_v2/custodial/download/":
            assert q.get("redirect") == "false", url
            return 200, {"download_url": LINK}
        if path == "/paymenthub/unified_transfers/":
            return 200, {"next": None, "results": [
                {"id": "t1", "originating_account_id": ACCOUNT,
                 "receiving_account_id": "bank-1"},
                {"id": "t2", "originating_account_id": OTHER,
                 "receiving_account_id": "bank-1"}]}
        if path == "/rad/windsor/transfer":
            return 200, {"transfer": {"id": q["transferId"],
                                      "direction": "CONTRIBUTION",
                                      "taxYear": 2026}}
        if path == "/instruments/":
            return 200, {"next": None, "results": [
                {"id": INSTRUMENT, "symbol": "SPYM"}]}
        raise AssertionError(f"unexpected GET {url}")

    def fetch_document(self, url):
        assert url == LINK
        self.documents.append(url)
        return PDF


def _walk(tmp_path: Path, api: FakeApi, **kw) -> tuple[dict, Path]:
    summary = download.walk(api, tmp_path, **kw)
    return summary, Path(summary["run_dir"])


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_a_whole_run_writes_the_fleet_layout(tmp_path):
    summary, run = _walk(tmp_path, FakeApi())
    assert not summary["short"]
    assert _json(run / "run.json")["status"] == "complete"
    assert _json(run / "run.json")["account_numbers"] == [ACCOUNT]
    acct = run / ACCOUNT
    for name in ("orders", "positions", "dividends", "performance",
                 "gift_history"):
        assert (acct / f"{name}.json").is_file(), name
    for name in ("accounts", "transfers", "instruments", "gifting"):
        assert (run / f"{name}.json").is_file(), name
    assert summary["orders"] == 2 and summary["positions"] == 1


def test_only_the_530a_account_is_kept(tmp_path):
    api = FakeApi()
    _, run = _walk(tmp_path, api)
    assert [a["account_number"] for a in _json(run / "accounts.json")] == [ACCOUNT]
    assert not (run / OTHER).exists()
    assert not any(f"account_numbers={OTHER}" in u for u in api.gets)


def test_orders_page_by_next(tmp_path):
    _, run = _walk(tmp_path, FakeApi())
    assert [o["id"] for o in _json(run / ACCOUNT / "orders.json")] == [
        "order-1", "order-2"]


@pytest.mark.parametrize("nxt", [
    "/orders/?cursor=c2", "http://api.robinhood.com/orders/?cursor=c2",
    "https://elsewhere.example/orders/?cursor=c2"])
def test_a_next_page_the_bearer_may_not_follow_makes_the_run_short(
        tmp_path, nxt):
    api = FakeApi(answers={"/orders/": (200, {
        "next": nxt, "results": [_order(1, "2026-01-02")]})})
    summary, run = _walk(tmp_path, api)
    assert summary["short"] and summary["listings_failed"] == 1
    assert not (run / ACCOUNT / "orders.json").exists()
    assert not any(urlsplit(u).query.endswith("cursor=c2") for u in api.gets)


def test_the_position_the_orders_name_is_read_once(tmp_path):
    api = FakeApi()
    _walk(tmp_path, api)
    assert api.gets.count(POSITION) == 1


def test_a_position_off_the_accounts_own_is_never_read(tmp_path):
    elsewhere = f"https://api.robinhood.com/positions/{OTHER}/{INSTRUMENT}/"
    order = dict(_order(1, "2026-01-02"), position=elsewhere)
    api = FakeApi(answers={"/orders/": (200, {"next": None,
                                              "results": [order]})})
    summary, run = _walk(tmp_path, api)
    assert summary["short"] and summary["listings_failed"] == 1
    assert not (run / ACCOUNT / "positions.json").exists()
    assert elsewhere not in api.gets


def test_an_order_of_another_account_names_no_position(tmp_path):
    elsewhere = f"https://api.robinhood.com/positions/{OTHER}/{INSTRUMENT}/"
    order = dict(_order(1, "2026-01-02"), position=elsewhere,
                 account_number=OTHER)
    api = FakeApi(answers={"/orders/": (200, {"next": None,
                                              "results": [order]})})
    summary, run = _walk(tmp_path, api)
    assert _json(run / ACCOUNT / "positions.json") == []
    assert elsewhere not in api.gets and not summary["short"]


def test_transfers_are_the_accounts_with_their_contribution_detail(tmp_path):
    summary, run = _walk(tmp_path, FakeApi())
    rows = _json(run / "transfers.json")
    assert [r["transfer"]["id"] for r in rows] == ["t1"]
    assert rows[0]["contribution"]["transfer"]["taxYear"] == 2026
    assert rows[0]["account_number"] == ACCOUNT
    assert summary["transfers"] == 1


def test_a_transfer_without_a_detail_keeps_none(tmp_path):
    api = FakeApi(answers={"/rad/windsor/transfer": (404, None)})
    summary, run = _walk(tmp_path, api)
    assert _json(run / "transfers.json")[0]["contribution"] is None
    assert not summary["short"]


def test_a_failed_contribution_detail_keeps_the_transfer_and_makes_the_run_short(
        tmp_path):
    summary, run = _walk(tmp_path, FakeApi(fail=("/rad/windsor/transfer",)))
    rows = _json(run / "transfers.json")
    assert [r["transfer"]["id"] for r in rows] == ["t1"]
    assert rows[0]["contribution"] is None
    assert summary["short"] and summary["listings_failed"] == 1


def test_trade_confirmations_are_listed_per_trade_date(tmp_path):
    api = FakeApi()
    summary, run = _walk(tmp_path, api)
    listing = _json(run / ACCOUNT / "documents" / "listing.json")
    assert sorted(d["date"] for d in listing) == ["2026-01-02", "2026-01-05"]
    for day in ("2026-01-02", "2026-01-05"):
        assert (run / ACCOUNT / "documents" / f"{day}_doc-{day}.pdf"
                ).read_bytes() == PDF
    assert summary["documents"] == 2 and not summary["short"]
    assert api.documents == [LINK, LINK]


def test_a_document_is_never_fetched_off_the_custodial_download(tmp_path):
    row = {"edoc_id": "doc-1", "date": "2026-01-02",
           "edoc_type": rh.TRADE_CONFIRM,
           "download_request_url": "https://api.robinhood.com/user/"}
    api = FakeApi(answers={"/documents/edocs_v2/custodial/": (
        200, {"next": None, "results": [row]})})
    summary, _ = _walk(tmp_path, api)
    assert not any(urlsplit(u).path == "/user/" for u in api.gets)
    assert api.documents == []
    assert summary["short"] and summary["documents_failed"] == 1


def test_no_documents_lists_but_downloads_nothing(tmp_path):
    api = FakeApi()
    summary, run = _walk(tmp_path, api, documents=False)
    assert (run / ACCOUNT / "documents" / "listing.json").is_file()
    assert api.documents == [] and summary["documents"] == 0


@pytest.mark.parametrize("path, written", [
    ("/dividends/", f"{ACCOUNT}/dividends.json"),
    ("/portfolio/performance/", f"{ACCOUNT}/performance.json"),
    ("/paymenthub/unified_transfers/", "transfers.json"),
    ("/rad/gifting/gifts", "gifting.json"),
])
def test_a_failed_listing_is_written_nowhere_and_makes_the_run_short(
        tmp_path, path, written):
    summary, run = _walk(tmp_path, FakeApi(fail=(path,)))
    assert summary["short"] and summary["listings_failed"] == 1
    assert not (run / written).exists()
    assert _json(run / "run.json")["status"] == "complete"


@pytest.mark.parametrize("path, body, written", [
    ("/psp/gifts/history/", {"next": "https://bonfire.robinhood.com/psp/"
                             "gifts/history/?cursor=c2", "results": []},
     f"{ACCOUNT}/gift_history.json"),
    ("/rad/gifting/gifts", {"nextCursor": "c2"}, "gifting.json"),
])
def test_a_gift_feed_that_names_another_page_is_written_nowhere(
        tmp_path, path, body, written):
    summary, run = _walk(tmp_path, FakeApi(answers={path: (200, body)}))
    assert summary["short"] and summary["listings_failed"] == 1
    assert not (run / written).exists()


def test_without_the_orders_no_positions_or_confirmations_are_written(tmp_path):
    summary, run = _walk(tmp_path, FakeApi(fail=("/orders/",)))
    assert summary["short"] and summary["listings_failed"] == 1
    for name in ("orders.json", "positions.json", "documents"):
        assert not (run / ACCOUNT / name).exists(), name
    assert (run / ACCOUNT / "dividends.json").is_file()


def test_a_failed_download_makes_the_run_short(tmp_path):
    summary, _ = _walk(tmp_path, FakeApi(
        fail=("/documents/edocs_v2/custodial/download/",)))
    assert summary["short"] and summary["documents_failed"] == 2


def test_dry_run_reads_the_account_list_only(tmp_path):
    api = FakeApi()
    summary, run = _walk(tmp_path, api, dry_run=True)
    assert [urlsplit(u).path for u in api.gets] == ["/accounts/"]
    assert _json(run / "run.json")["status"] == "dry-run"
    assert not summary["short"]


def test_an_account_list_that_fails_fails_the_run(tmp_path):
    api = FakeApi(fail=("/accounts/",))
    with pytest.raises(RuntimeError, match="account list"):
        download.walk(api, tmp_path)


@pytest.mark.parametrize("body", [
    {"detail": "synthetic"},
    {"next": "https://api.robinhood.com/accounts/?cursor=c2",
     "results": [{"account_number": ACCOUNT,
                  "brokerage_account_type": "plan_530a_trump"}]},
    {"next": "http://elsewhere.example/accounts/?cursor=c2", "results": []},
    {"next": None, "results": [{"account_number": OTHER,
                                "brokerage_account_type": "individual"}]},
], ids=["no-rows", "second-page", "refused-next", "no-530a-account"])
def test_an_account_list_short_of_the_roster_fails_the_run(tmp_path, body):
    api = FakeApi(answers={"/accounts/": (200, body)})
    with pytest.raises(RuntimeError, match="account list"):
        download.walk(api, tmp_path)
    assert [urlsplit(u).path for u in api.gets] == ["/accounts/"]


def test_an_account_list_with_no_rows_is_an_empty_roster(tmp_path):
    api = FakeApi(answers={"/accounts/": (200, {"next": None,
                                                "results": []})})
    summary, run = _walk(tmp_path, api)
    assert _json(run / "run.json")["account_numbers"] == []
    assert _json(run / "accounts.json") == []


def test_a_bearer_refused_mid_run_stops_it(tmp_path):
    with pytest.raises(rh.BearerEnded):
        download.walk(FakeApi(refuse="/dividends/"), tmp_path)
