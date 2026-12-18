"""Unit tests for download.walk() against a fake data API: the run layout
and its manifest, the roster and history paging, the lookback stop, the
statement render wait, --dry-run, the roster answers that fail a run (no
list, a page not asked for, the page cap, fewer rows than declared, a card
roster of more than one page), a bearer refused mid-run, and the
histories, listings, PDFs and roster rows that make a run short. Synthetic
values only."""
from __future__ import annotations

import json
import logging
import re
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import download
import george_client as george
from synth import ACCOUNT, ACCOUNT_ROW, CARD, DEBIT_CARD, SHADOW, noon_ms

PRODUCT = f"{SHADOW}-{CARD}"
PDF = b"%PDF-1.4 synthetic"
CARD_ROWS = [DEBIT_CARD,
             {"id": CARD, "type": "CREDIT",
              "creditCardShadowAccountId": SHADOW}]


def _rows(prefix: str, days: list[date]) -> list[dict]:
    return [{"id": f"{prefix}{i}", "bookingDate": noon_ms(d),
             "amount": {"value": -1000, "precision": 2, "currency": "EUR"}}
            for i, d in enumerate(days)]


class FakeApi:
    """Routes the walk's calls to canned bodies and records them."""

    def __init__(self, *, history: dict[str, list[list[dict]]],
                 render_pending: int = 0):
        self.history = history
        self.render_pending = render_pending
        self.gets: list[str] = []
        self.posts: list[str] = []

    def get_json(self, url):
        self.gets.append(url)
        parts = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        path = parts.path
        if path.endswith("/my/accounts"):
            return 200, {"pageNumber": 0, "pageCount": 1, "pageSize": 1,
                         "pageTotalSize": 1,
                         "accounts": [ACCOUNT_ROW]}
        if path.endswith("/my/cards"):
            return 200, {"cards": CARD_ROWS}
        if path.endswith("/transactions"):
            pages = self.history[q["id"]]
            page = int(q["page"])
            return 200, {"collection": pages[page], "totalPages": len(pages),
                         "totalElements": sum(map(len, pages))}
        if path.endswith("/statements"):
            return 200, {"pageNumber": 0, "pageCount": 1, "statements": [
                {"id": "100000000000000000001", "maxBookingDate": "2026-03-31",
                 "statementDate": "2026-04-01T00:00:00Z"},
                {"id": "100000000000000000002", "maxBookingDate": "2020-03-31",
                 "statementDate": "2020-04-01T00:00:00Z"}]}
        if path.endswith("/invoices"):
            return 200, [{"billId": "2000001",
                          "to": noon_ms(date(2026, 3, 20)),
                          "billingDate": noon_ms(date(2026, 3, 21))}]
        raise AssertionError(f"unexpected GET {url}")

    def post_token_form(self, url):
        self.posts.append(url)
        if "/statements/download" in url and self.render_pending:
            self.render_pending -= 1
            return 422, b"{}", {"errors": [{"scope": "ASYNCHRON",
                                            "error": "FIELD_INVALID"}]}
        return 200, PDF, None


def _history():
    return {
        ACCOUNT: [_rows("a", [date(2026, 4, 2), date(2026, 3, 2)]),
                  _rows("b", [date(2026, 1, 2), date(2025, 6, 1)]),
                  _rows("c", [date(2024, 1, 1)])],
        PRODUCT: [_rows("k", [date(2026, 3, 10)])],
    }


def _run_dir(tmp_path: Path) -> Path:
    (run,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    return run


def test_walk_writes_the_run_and_stops_history_at_the_lookback(
        tmp_path, caplog):
    api = FakeApi(history=_history())
    summary = download.walk(api, tmp_path, since=date(2026, 1, 1),
                            until=date(2026, 4, 30))
    run = _run_dir(tmp_path)
    manifest = json.loads((run / "run.json").read_text())
    assert manifest["status"] == "complete"
    assert manifest["account_ids"] == [ACCOUNT]
    assert manifest["card_products"] == [PRODUCT]

    hist = json.loads((run / "history" / f"{ACCOUNT}.json").read_text())
    # Page 1 reaches before the window, so page 2 is never read.
    assert [r["id"] for r in hist["transactions"]] == ["a0", "a1", "b0", "b1"]
    assert hist["complete"] is True
    assert hist["kind"] == "account"
    assert not any("page=2" in u and ACCOUNT in u for u in api.gets)

    card = json.loads((run / "history" / f"{PRODUCT}.json").read_text())
    assert card["kind"] == "card" and len(card["transactions"]) == 1

    # Only the statement inside the window is downloaded.
    pdfs = sorted(p.name for p in (run / "statements" / ACCOUNT).glob("*.pdf"))
    assert pdfs == ["2026-04-01_100000000000000000001.pdf"]
    assert (run / "statements" / ACCOUNT / "listing.json").exists()
    inv = sorted(p.name for p in (run / "invoices" / PRODUCT).glob("*.pdf"))
    assert inv == ["2026-03-21_2000001.pdf"]
    assert summary["transactions"] == 5
    assert summary["statements"] == 1 and summary["card_statements"] == 1
    assert summary["incomplete_histories"] == 0
    assert summary["short"] is False
    assert json.loads((run / "cards.json").read_text())[0]["card_id"] == CARD
    assert "declares no total" not in caplog.text


def test_the_manifest_is_stamped_with_the_runs_own_slug(tmp_path,
                                                         monkeypatch):
    # The run opens at the first instant and finishes later: created_at
    # names the opening, which is also the run dir's name.
    slugs = iter(["20260401T080000Z", "20260401T080500Z",
                  "20260401T081000Z"])
    monkeypatch.setattr(download.bronze, "ts_slug", lambda: next(slugs))
    download.walk(FakeApi(history=_history()), tmp_path,
                  since=date(2026, 1, 1), until=date(2026, 4, 30))
    run = _run_dir(tmp_path)
    manifest = json.loads((run / "run.json").read_text())
    assert run.name == manifest["created_at"] == "20260401T080000Z"


def test_lookback_all_reads_every_page(tmp_path):
    api = FakeApi(history=_history())
    download.walk(api, tmp_path, since=date(1990, 1, 1), until=date(2026, 4, 30))
    hist = json.loads(
        (_run_dir(tmp_path) / "history" / f"{ACCOUNT}.json").read_text())
    assert len(hist["transactions"]) == 5 and hist["complete"]


def test_a_rendering_statement_is_asked_again(tmp_path):
    waits = []
    api = FakeApi(history=_history(), render_pending=2)
    download.walk(api, tmp_path, since=date(2026, 1, 1),
                  until=date(2026, 4, 30), pump=waits.append)
    assert waits == [download.RENDER_WAIT_MS] * 2
    run = _run_dir(tmp_path)
    assert len(list((run / "statements" / ACCOUNT).glob("*.pdf"))) == 1


def test_a_slow_render_is_fetched_on_the_late_retry(tmp_path):
    waits = []
    api = FakeApi(history=_history(),
                  render_pending=download.RENDER_ATTEMPTS + 1)
    summary = download.walk(api, tmp_path, since=date(2026, 1, 1),
                            until=date(2026, 4, 30), pump=waits.append)
    assert download.LATE_RETRY_WAIT_MS in waits
    assert summary["statements"] == 1 and summary["documents_failed"] == 0
    # The late retry comes after the card statements.
    kinds = ["card" if "/cards/" in u else "statement" for u in api.posts]
    assert kinds.index("card") < len(kinds) - 1 and kinds[-1] == "statement"


def test_a_statement_that_never_renders_is_counted_as_failed(tmp_path):
    api = FakeApi(history=_history(), render_pending=100)
    summary = download.walk(api, tmp_path, since=date(2026, 1, 1),
                            until=date(2026, 4, 30))
    assert summary["statements"] == 0 and summary["documents_failed"] == 1
    assert summary["card_statements"] == 1 and summary["short"] is True
    assert sum("/statements/download" in u for u in api.posts) == \
        2 * download.RENDER_ATTEMPTS


def test_a_refused_document_is_not_retried(tmp_path):
    class Refusing(FakeApi):
        def post_token_form(self, url):
            self.posts.append(url)
            return 404, b"", {"errors": [{"error": "NOT_FOUND"}]}

    api = Refusing(history=_history())
    summary = download.walk(api, tmp_path, since=date(2026, 1, 1),
                            until=date(2026, 4, 30))
    assert len(api.posts) == 2 and summary["documents_failed"] == 2


def test_no_documents_keeps_the_listings(tmp_path):
    api = FakeApi(history=_history())
    download.walk(api, tmp_path, since=date(2026, 1, 1),
                  until=date(2026, 4, 30), documents=False)
    run = _run_dir(tmp_path)
    assert api.posts == []
    assert (run / "statements" / ACCOUNT / "listing.json").exists()
    assert (run / "invoices" / PRODUCT / "listing.json").exists()


def test_dry_run_reads_the_rosters_only(tmp_path):
    api = FakeApi(history=_history())
    download.walk(api, tmp_path, since=date(2026, 1, 1),
                  until=date(2026, 4, 30), dry_run=True)
    run = _run_dir(tmp_path)
    assert json.loads((run / "run.json").read_text())["status"] == "dry-run"
    assert not any("/transactions" in u for u in api.gets)
    assert api.posts == []
    assert not (run / "history").exists()


# A history page that fails: an error status, or a 200 without its
# transaction list, which would otherwise read as the end of the history.
FAILED_PAGES = [(500, None), (200, {"totalPages": 3}),
                (200, {"collection": None, "totalPages": 3})]
FAILED_PAGE_IDS = ["http-500", "no-list", "null-list"]


def _failing_history_page(failing_page: int, answer):
    class Flaky(FakeApi):
        def get_json(self, url):
            q = parse_qs(urlsplit(url).query)
            if (urlsplit(url).path.endswith("/transactions")
                    and q["id"] == [ACCOUNT]
                    and q["page"] == [str(failing_page)]):
                self.gets.append(url)
                return answer
            return super().get_json(url)

    return Flaky(history=_history())


@pytest.mark.parametrize("answer", FAILED_PAGES, ids=FAILED_PAGE_IDS)
def test_a_failed_later_history_page_marks_it_incomplete(tmp_path, answer):
    api = _failing_history_page(1, answer)
    summary = download.walk(api, tmp_path, since=date(1990, 1, 1),
                            until=date(2026, 4, 30), documents=False)
    hist = json.loads(
        (_run_dir(tmp_path) / "history" / f"{ACCOUNT}.json").read_text())
    assert hist["complete"] is False
    assert [r["id"] for r in hist["transactions"]] == ["a0", "a1"]
    assert summary["incomplete_histories"] == 1 and summary["short"] is True
    assert not any("page=2" in u and ACCOUNT in u for u in api.gets)


@pytest.mark.parametrize("answer", FAILED_PAGES, ids=FAILED_PAGE_IDS)
def test_a_failed_first_history_page_writes_no_history(tmp_path, caplog,
                                                       answer):
    summary = download.walk(_failing_history_page(0, answer), tmp_path,
                            since=date(1990, 1, 1), until=date(2026, 4, 30),
                            documents=False)
    run = _run_dir(tmp_path)
    assert not (run / "history" / f"{ACCOUNT}.json").exists()
    assert (run / "history" / f"{PRODUCT}.json").exists()
    assert summary["incomplete_histories"] == 1 and summary["short"] is True
    assert "fetch failed" in caplog.text


def _walked_history(tmp_path, history_pages, api_class=FakeApi):
    """Walk the account's `history_pages` back to 1990. Returns (its
    history file, the summary)."""
    api = api_class(history={**_history(), ACCOUNT: history_pages})
    summary = download.walk(api, tmp_path, since=date(1990, 1, 1),
                            until=date(2026, 4, 30), documents=False)
    hist = json.loads(
        (_run_dir(tmp_path) / "history" / f"{ACCOUNT}.json").read_text())
    return hist, summary


def test_an_empty_history_page_ends_the_history_complete(tmp_path):
    # The rows held are all the history states.
    hist, summary = _walked_history(
        tmp_path, [_rows("a", [date(2026, 4, 2)]), [], []])
    assert hist["complete"] is True
    assert [r["id"] for r in hist["transactions"]] == ["a0"]
    assert summary["short"] is False


def test_an_empty_page_short_of_the_stated_total_is_incomplete(
        tmp_path, caplog):
    hist, summary = _walked_history(
        tmp_path, [_rows("a", [date(2026, 4, 2)]), [],
                   _rows("c", [date(2024, 1, 1)])])
    assert hist["complete"] is False
    assert [r["id"] for r in hist["transactions"]] == ["a0"]
    assert summary["incomplete_histories"] == 1 and summary["short"] is True
    assert "ended at 1 of the 2 rows it states" in caplog.text
    assert ACCOUNT not in caplog.text


class _NoPageCount(FakeApi):
    """A history answer that states no `totalPages`, so nothing says a
    later page exists; `totalElements` is kept or dropped per test."""
    keep_total = True

    def get_json(self, url):
        status, body = super().get_json(url)
        if "/transactions" in url:
            body = {k: v for k, v in body.items() if k != "totalPages"
                    and (self.keep_total or k != "totalElements")}
        return status, body


def test_a_history_without_its_page_count_is_held_to_its_total(tmp_path):
    hist, summary = _walked_history(
        tmp_path, [_rows("a", [date(2026, 4, 2)]),
                   _rows("b", [date(2025, 1, 2)])], _NoPageCount)
    assert hist["complete"] is False and summary["short"] is True


def test_a_history_that_states_no_total_is_taken_as_it_ends(tmp_path):
    class Unstated(_NoPageCount):
        keep_total = False

    hist, summary = _walked_history(
        tmp_path, [_rows("a", [date(2026, 4, 2)]),
                   _rows("b", [date(2025, 1, 2)])], Unstated)
    assert hist["complete"] is True and summary["short"] is False


def test_a_history_that_ignores_the_page_is_incomplete(tmp_path, caplog):
    # The server answers page 0 to every page: the rows would repeat until
    # the stated page count, and reach the stated total.
    class Repeating(FakeApi):
        def get_json(self, url):
            if "/transactions" in url and ACCOUNT in url:
                url = re.sub(r"\bpage=\d+", "page=0", url)
            return super().get_json(url)

    hist, summary = _walked_history(
        tmp_path, [_rows("a", [date(2026, 4, 2)]),
                   _rows("b", [date(2025, 1, 2)]), []], Repeating)
    assert hist["complete"] is False and summary["short"] is True
    assert [r["id"] for r in hist["transactions"]] == ["a0"]
    assert "page 1: repeats an earlier page" in caplog.text


def test_a_roster_that_ignores_the_page_parameter_fails_the_run(tmp_path):
    class Repeating(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/my/accounts"):
                self.gets.append(url)
                return 200, {"pageNumber": 0, "pageCount": 3,
                             "accounts": [ACCOUNT_ROW]}
            return super().get_json(url)

    with pytest.raises(RuntimeError, match="ignored page=1"):
        download.walk(Repeating(history=_history()), tmp_path,
                      since=date(2026, 1, 1), until=date(2026, 4, 30))
    manifest = json.loads((_run_dir(tmp_path) / "run.json").read_text())
    assert manifest["status"] == "in-progress"


def test_a_roster_short_of_its_declared_count_fails_the_run(tmp_path):
    class Short(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/my/accounts"):
                return 200, {"pageNumber": 0, "pageCount": 1,
                             "pageTotalSize": 2,
                             "accounts": [ACCOUNT_ROW]}
            return super().get_json(url)

    with pytest.raises(RuntimeError, match="declares 2"):
        download.walk(Short(history=_history()), tmp_path,
                      since=date(2026, 1, 1), until=date(2026, 4, 30))


def test_a_roster_row_of_another_type_is_neither_read_nor_a_shortfall(
        tmp_path):
    class Mixed(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/my/accounts"):
                return 200, {"pageNumber": 0, "pageCount": 1,
                             "pageTotalSize": 2,
                             "accounts": [ACCOUNT_ROW,
                                          {"id": "other", "type": "SAVING"}]}
            return super().get_json(url)

    api = Mixed(history=_history())
    download.walk(api, tmp_path, since=date(2026, 1, 1),
                  until=date(2026, 4, 30))
    assert not any("other" in u for u in api.gets + api.posts)
    # The load reads accounts.json, so the row never reaches silver.
    accounts = json.loads((_run_dir(tmp_path) / "accounts.json").read_text())
    assert [a["id"] for a in accounts] == [ACCOUNT]


@pytest.mark.parametrize("body", [
    {"pageNumber": 0, "pageCount": 1},
    {"pageNumber": 0, "pageCount": 1, "accounts": None},
], ids=["no-list", "null-list"])
def test_a_roster_page_without_its_list_fails_the_run(tmp_path, body):
    # Read as an empty roster, it would end every account in gold.
    class Listless(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/my/accounts"):
                return 200, body
            return super().get_json(url)

    with pytest.raises(RuntimeError, match="holds no account list"):
        download.walk(Listless(history=_history()), tmp_path,
                      since=date(2026, 1, 1), until=date(2026, 4, 30))
    run = _run_dir(tmp_path)
    assert json.loads((run / "run.json").read_text())["status"] == \
        "in-progress"
    assert not (run / "accounts.json").exists()


def test_a_roster_without_a_declared_total_is_logged(tmp_path, caplog):
    class Undeclared(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/my/accounts"):
                return 200, {"pageNumber": 0, "pageCount": 1,
                             "accounts": [ACCOUNT_ROW]}
            return super().get_json(url)

    download.walk(Undeclared(history=_history()), tmp_path,
                  since=date(2026, 1, 1), until=date(2026, 4, 30))
    assert "declares no total (pageTotalSize)" in caplog.text


@pytest.mark.parametrize("body, match", [
    ({}, "holds no card list"),
    ({"cards": None}, "holds no card list"),
    ({"pageNumber": 0, "pageCount": 2, "cards": CARD_ROWS},
     "declares 2 pages"),
    ({"pageTotalSize": 3, "cards": CARD_ROWS}, "holds 2 row.* declares 3"),
], ids=["no-list", "null-list", "more-pages", "short-of-total"])
def test_a_card_roster_that_is_not_whole_fails_the_run(tmp_path, body,
                                                       match):
    # The cards past what was read would end in gold, their debt with them.
    class Cards(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/my/cards"):
                return 200, body
            return super().get_json(url)

    with pytest.raises(RuntimeError, match=match):
        download.walk(Cards(history=_history()), tmp_path,
                      since=date(2026, 1, 1), until=date(2026, 4, 30))
    run = _run_dir(tmp_path)
    assert json.loads((run / "run.json").read_text())["status"] == \
        "in-progress"
    assert not (run / "cards.json").exists()


def test_a_card_roster_of_one_page_that_holds_its_total_is_whole(tmp_path):
    class Cards(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/my/cards"):
                return 200, {"pageNumber": 0, "pageCount": 1,
                             "pageTotalSize": 2, "cards": CARD_ROWS}
            return super().get_json(url)

    summary = download.walk(Cards(history=_history()), tmp_path,
                            since=date(2026, 1, 1), until=date(2026, 4, 30))
    assert summary["short"] is False
    cards = json.loads((_run_dir(tmp_path) / "cards.json").read_text())
    assert [c["card_id"] for c in cards] == [CARD]


def test_a_roster_past_the_page_cap_fails_the_run(tmp_path):
    class Endless(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/my/accounts"):
                page = int(parse_qs(urlsplit(url).query).get("page", [0])[0])
                return 200, {"pageNumber": page, "pageCount": 10 ** 6,
                             "accounts": [{"id": f"A{page}"}]}
            return super().get_json(url)

    with pytest.raises(RuntimeError, match="page"):
        download.walk(Endless(history=_history()), tmp_path,
                      since=date(2026, 1, 1), until=date(2026, 4, 30))


def test_a_refused_bearer_stops_the_run(tmp_path):
    class Lapsing(FakeApi):
        def get_json(self, url):
            if "/transactions" in url:
                raise george.BearerEnded("HTTP 401")
            return super().get_json(url)

    with pytest.raises(george.BearerEnded):
        download.walk(Lapsing(history=_history()), tmp_path,
                      since=date(2026, 1, 1), until=date(2026, 4, 30))
    manifest = json.loads((_run_dir(tmp_path) / "run.json").read_text())
    assert manifest["status"] == "in-progress"


def test_a_refused_bearer_on_a_document_is_not_swallowed(tmp_path):
    class Lapsing(FakeApi):
        def post_token_form(self, url):
            raise george.BearerEnded("HTTP 403")

    with pytest.raises(george.BearerEnded):
        download.walk(Lapsing(history=_history()), tmp_path,
                      since=date(2026, 1, 1), until=date(2026, 4, 30))


def test_a_failed_statement_listing_is_written_nowhere(tmp_path):
    class NoListing(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/statements"):
                return 500, None
            return super().get_json(url)

    summary = download.walk(NoListing(history=_history()), tmp_path,
                            since=date(2026, 1, 1), until=date(2026, 4, 30))
    run = _run_dir(tmp_path)
    assert not (run / "statements" / ACCOUNT / "listing.json").exists()
    assert (run / "invoices" / PRODUCT / "listing.json").exists()
    assert summary["listings_failed"] == 1 and summary["short"] is True


def test_a_failed_card_listing_is_written_nowhere(tmp_path):
    class NoInvoices(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/invoices"):
                return 500, None
            return super().get_json(url)

    summary = download.walk(NoInvoices(history=_history()), tmp_path,
                            since=date(2026, 1, 1), until=date(2026, 4, 30))
    assert not (_run_dir(tmp_path) / "invoices" / PRODUCT
                / "listing.json").exists()
    assert summary["listings_failed"] == 1 and summary["short"] is True


@pytest.mark.parametrize("body", [
    {"pageNumber": 0, "pageCount": 1},
    {"pageNumber": 0, "pageCount": 1, "statements": None},
], ids=["no-list", "null-list"])
def test_a_statement_listing_without_its_list_is_written_nowhere(
        tmp_path, caplog, body):
    # Written as [], it would read as an account without statements.
    class Listless(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/statements"):
                return 200, body
            return super().get_json(url)

    summary = download.walk(Listless(history=_history()), tmp_path,
                            since=date(2026, 1, 1), until=date(2026, 4, 30))
    run = _run_dir(tmp_path)
    assert not (run / "statements" / ACCOUNT / "listing.json").exists()
    assert summary["listings_failed"] == 1 and summary["short"] is True
    assert "no statement list" in caplog.text


@pytest.mark.parametrize("accounts, cards", [
    ([ACCOUNT_ROW, {"id": "ACCT0000000000A2", "type": "CURRENT"}],
     CARD_ROWS),
    ([ACCOUNT_ROW, {"type": "CURRENT",
                    "accountno": {"iban": "ATkkBBBBBRRRRRRR5678"}}],
     CARD_ROWS),
    ([ACCOUNT_ROW], [*CARD_ROWS, {"id": "CARD0000000000C2",
                                  "type": "CREDIT"}]),
], ids=["no-iban", "no-id", "card-without-shadow"])
def test_a_roster_row_without_its_ids_makes_the_run_short(
        tmp_path, caplog, accounts, cards):
    # Gold reads the roster as the whole one: a row the load cannot key
    # would read as an account that ended.
    class Unkeyed(FakeApi):
        def get_json(self, url):
            path = urlsplit(url).path
            if path.endswith("/my/accounts"):
                return 200, {"pageNumber": 0, "pageCount": 1,
                             "accounts": accounts}
            if path.endswith("/my/cards"):
                return 200, {"cards": cards}
            return super().get_json(url)

    summary = download.walk(Unkeyed(history=_history()), tmp_path,
                            since=date(2026, 1, 1), until=date(2026, 4, 30),
                            dry_run=True)
    assert summary["unkeyed_rows"] == 1 and summary["short"] is True
    assert "1 roster row(s) without the id or IBAN" in caplog.text
    assert "A2" not in caplog.text and "C2" not in caplog.text


def _statement_pages(pages_declared: int, *, honor_page: bool):
    class Paged(FakeApi):
        def get_json(self, url):
            if urlsplit(url).path.endswith("/statements"):
                self.gets.append(url)
                page = int(parse_qs(urlsplit(url).query)["page"][0])
                return 200, {
                    "pageNumber": page if honor_page else 0,
                    "pageCount": pages_declared,
                    "statements": [{"id": f"10000000000000000000{page}",
                                    "maxBookingDate": "2026-03-31"}]}
            return super().get_json(url)

    return Paged(history=_history())


def test_a_statement_listing_that_ignores_the_page_is_written_nowhere(
        tmp_path, caplog):
    summary = download.walk(_statement_pages(3, honor_page=False), tmp_path,
                            since=date(2026, 1, 1), until=date(2026, 4, 30))
    run = _run_dir(tmp_path)
    assert not (run / "statements" / ACCOUNT / "listing.json").exists()
    assert summary["listings_failed"] == 1 and summary["short"] is True
    assert "ignored the page asked for" in caplog.text


def test_a_statement_listing_past_the_page_cap_is_written_nowhere(
        tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(download, "MAX_STATEMENT_PAGES", 3)
    api = _statement_pages(10 ** 6, honor_page=True)
    summary = download.walk(api, tmp_path, since=date(2026, 1, 1),
                            until=date(2026, 4, 30))
    run = _run_dir(tmp_path)
    assert not (run / "statements" / ACCOUNT / "listing.json").exists()
    assert sum("/statements?" in u for u in api.gets) == 3
    assert summary["listings_failed"] == 1 and summary["short"] is True
    assert "stopped at the 3-page cap" in caplog.text


def test_a_document_whose_request_raises_is_counted_as_failed(
        tmp_path, caplog):
    class Broken(FakeApi):
        def post_token_form(self, url):
            self.posts.append(url)
            raise RuntimeError("request failed\nCall log:\n  - "
                               "authorization: Bearer synthetic-bearer")

    caplog.set_level(logging.DEBUG, logger="erstebank_at.download")
    api = Broken(history=_history())
    summary = download.walk(api, tmp_path, since=date(2026, 1, 1),
                            until=date(2026, 4, 30))
    # Not a rendering answer, so each document is asked for once.
    assert len(api.posts) == 2
    assert summary["documents_failed"] == 2 and summary["short"] is True
    assert list(_run_dir(tmp_path).rglob("*.pdf")) == []
    assert "document failed" in caplog.text
    assert "synthetic-bearer" not in caplog.text


def test_a_body_that_is_not_a_pdf_is_not_written(tmp_path):
    class Html(FakeApi):
        def post_token_form(self, url):
            self.posts.append(url)
            return 200, b"<html>session expired</html>", None

    summary = download.walk(Html(history=_history()), tmp_path,
                            since=date(2026, 1, 1), until=date(2026, 4, 30))
    run = _run_dir(tmp_path)
    assert list(run.rglob("*.pdf")) == []
    assert summary["documents_failed"] == 2 and summary["short"] is True


def test_a_failed_roster_fails_the_run(tmp_path):
    class Down(FakeApi):
        def get_json(self, url):
            return 500, None

    with pytest.raises(RuntimeError):
        download.walk(Down(history={}), tmp_path, since=date(2026, 1, 1),
                      until=date(2026, 4, 30))
    manifest = json.loads((_run_dir(tmp_path) / "run.json").read_text())
    assert manifest["status"] == "in-progress"
