"""Unit tests for robinhood.py, the browserless wire contract: the token
parses, the URL gates (the bearer's hosts, an account's positions, the
documents' download call and links), the code dialog's selector, the
endpoint builders, the paging rule and the projections. Synthetic values
only."""
from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest

import robinhood as rh
from synth import ACCOUNT, INSTRUMENT, OTHER


def _query(url: str) -> dict:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


# --- tokens ---------------------------------------------------------------

def test_bearer_from_header():
    assert rh.bearer_from_header("Bearer abc") == "abc"
    assert rh.bearer_from_header("bearer  abc ") == "abc"
    for value in (None, "", "Basic abc", "Bearer "):
        assert rh.bearer_from_header(value) is None


def test_token_from_answer_reads_the_access_token_only():
    assert rh.token_from_answer({"access_token": "t", "refresh_token": "r"}) == "t"
    # The 403 that opens the challenge carries a workflow, not a token.
    assert rh.token_from_answer({"verification_workflow": {"id": "x"}}) is None
    assert rh.token_from_answer(["t"]) is None


def test_token_from_auth_state():
    assert rh.token_from_auth_state(json.dumps({"access_token": "t"})) == "t"
    for raw in (None, "", "not json", json.dumps({"x": 1}), 5):
        assert rh.token_from_auth_state(raw) is None


def test_signin_error_is_the_answers_detail_verbatim():
    assert rh.signin_error({"detail": " Unable to log in. "}) == "Unable to log in."
    assert rh.signin_error({"detail": ""}) is None
    assert rh.signin_error("x") is None


def test_workflow_screen_names_the_sms_challenge():
    body = {"route": {"replace": {"screen": {
        "name": "SMS_CHALLENGE",
        "smsChallengeScreenParams": {"sheriffChallenge": {
            "id": "c", "remainingAttempts": 3}}}}}}
    name, challenge = rh.workflow_screen(body)
    assert name == "SMS_CHALLENGE" and challenge["remainingAttempts"] == 3


def test_workflow_screen_of_another_check_has_no_sms_challenge():
    name, challenge = rh.workflow_screen(
        {"route": {"replace": {"screen": {"name": "SELFIE"}}}})
    assert name == "SELFIE" and challenge is None


def test_workflow_exit_routes_to_no_screen():
    assert rh.workflow_screen(
        {"route": {"exit": {"status": "WORKFLOW_STATUS_APPROVED"}}}) == (None, None)
    assert rh.workflow_screen(None) == (None, None)


def test_the_code_submit_is_the_code_dialogs_own():
    assert rh.SEL_CODE_SUBMIT == (
        "[role='dialog']:has(input[data-testid='MfaCodeInput']) "
        "button[type='submit']")


def test_challenge_outcome():
    assert rh.challenge_outcome(
        {"status": "validated", "remaining_attempts": 2}) == ("validated", 2)
    assert rh.challenge_outcome({"remaining_attempts": True}) == (None, None)
    assert rh.challenge_outcome("x") == (None, None)


# --- the bearer's hosts ---------------------------------------------------

def test_the_bearer_goes_to_the_api_hosts_over_https_only():
    # A URL with a user part, built here so that no address sits in the
    # source.
    with_user = "https://" + "@".join(("user", "api.robinhood.com/orders/"))
    for url in ("https://api.robinhood.com/orders/",
                "https://bonfire.robinhood.com/rad/statements"):
        assert rh.is_api_url(url), url
    for url in ("http://api.robinhood.com/orders/",
                "https://api.robinhood.com.evil.example/",
                "https://cashier.robinhood.com/ach/relationships/",
                "https://bucket.s3.amazonaws.com/doc.pdf",
                "https://trumpaccount.com/", None, 5,
                # Where this parser and the browser's disagree on the host.
                "https://evil.example\\@api.robinhood.com/orders/",
                with_user,
                "https://api.robinhood.com/orders/\tx",
                "https://api.robinhood.com /orders/"):
        assert not rh.is_api_url(url), url


def test_next_url_is_followed_only_on_the_api_hosts():
    url = "https://api.robinhood.com/orders/?cursor=c"
    assert rh.next_url({"next": url}) == url


@pytest.mark.parametrize("body", [{"next": None}, {"next": ""}, {}, []])
def test_no_next_page_ends_the_listing(body):
    assert rh.next_url(body) is None


@pytest.mark.parametrize("nxt", [
    "/orders/?cursor=c", "http://api.robinhood.com/orders/?cursor=c",
    "https://elsewhere.example/?cursor=c", 5])
def test_a_next_page_off_the_api_hosts_is_refused(nxt):
    with pytest.raises(ValueError):
        rh.next_url({"next": nxt})


@pytest.mark.parametrize("body, named", [
    ({"next": "https://bonfire.robinhood.com/psp/gifts/history/?c=2"}, True),
    ({"nextCursor": "c2"}, True),
    ({"next": None, "nextCursor": ""}, False),
    ({"results": []}, False),
    ([], False),
])
def test_names_next_page(body, named):
    assert rh.names_next_page(body) is named


def test_a_document_download_asks_for_the_link_as_json():
    base = ("https://api.robinhood.com/documents/edocs_v2/custodial/download/"
            f"?edoc_type={rh.TRADE_CONFIRM}&account_id={ACCOUNT}&date=2026-01-02")
    for url in (base, base + "&redirect=true"):
        q = parse_qs(urlsplit(rh.json_download_url(url)).query)
        assert q["redirect"] == ["false"]
        assert q["account_id"] == [ACCOUNT] and q["date"] == ["2026-01-02"]
    assert rh.is_document_download_url(rh.json_download_url(base))


def test_a_document_is_downloaded_by_the_custodial_download_call_only():
    assert rh.is_document_download_url(
        "https://api.robinhood.com/documents/edocs_v2/custodial/download/"
        "?date=2026-01-02")
    for url in ("https://api.robinhood.com/user/",
                "https://api.robinhood.com/documents/edocs_v2/custodial/",
                "https://api.robinhood.com/documents/edocs_v2/custodial/"
                "download/../../../user/",
                "https://bonfire.robinhood.com/documents/edocs_v2/custodial/"
                "download/",
                "http://api.robinhood.com/documents/edocs_v2/custodial/"
                "download/", None):
        assert not rh.is_document_download_url(url), url


def test_download_link_is_a_presigned_s3_link():
    link = "https://bucket.s3.amazonaws.com/doc.pdf?X-Amz-Signature=synthetic"
    assert rh.download_link({"download_url": link}) == link
    for url in ("http://bucket.s3.amazonaws.com/doc.pdf",
                "https://elsewhere.example/doc.pdf",
                "https://s3.amazonaws.com.evil.example/doc.pdf",
                "https://api.robinhood.com/doc.pdf", None):
        assert rh.download_link({"download_url": url}) is None, url
    assert rh.download_link({}) is None


def test_is_pdf():
    assert rh.is_pdf(b"%PDF-1.4")
    assert not rh.is_pdf(b"<html>") and not rh.is_pdf(None)


# --- endpoints ------------------------------------------------------------

def test_every_data_endpoint_is_on_an_api_host():
    for url in (rh.accounts_url(), rh.orders_url(ACCOUNT),
                rh.dividends_url(ACCOUNT), rh.transfers_url(),
                rh.contribution_url(INSTRUMENT), rh.instruments_url([INSTRUMENT]),
                rh.performance_url(ACCOUNT),
                rh.documents_url(ACCOUNT, edoc_type=rh.TRADE_CONFIRM,
                                 day="2026-01-02"),
                rh.statements_url(),
                rh.gift_history_url(ACCOUNT), rh.gifting_url()):
        assert rh.is_api_url(url), url


def test_the_queries_are_the_apps_own():
    assert _query(rh.orders_url(ACCOUNT)) == {
        "account_numbers": ACCOUNT, "include_managed": "true",
        "page_size": "10"}
    assert _query(rh.contribution_url("t1")) == {
        "transferId": "t1", "accountType": "PLAN_530A_TRUMP"}
    assert _query(rh.performance_url(ACCOUNT))["display_span"] == "all"
    assert urlsplit(rh.performance_url(ACCOUNT)).path.endswith(f"/{ACCOUNT}")
    assert _query(rh.statements_url()) == {
        "accountTypeSelector.plan530aTrump.documentCategory.statement"
        ".selected": "true"}


def test_documents_url_asks_for_one_type_and_date():
    assert _query(rh.documents_url(ACCOUNT, edoc_type=rh.TRADE_CONFIRM,
                                   day="2026-01-02")) == {
        "account_id": ACCOUNT, "date": "2026-01-02",
        "edoc_type": rh.TRADE_CONFIRM, "file_type": "pdf"}


# --- projections ----------------------------------------------------------

def test_results_needs_a_list():
    assert rh.results({"results": [{"a": 1}, "junk"]}) == [{"a": 1}]
    assert rh.results({"results": None}) is None
    assert rh.results([]) is None


def test_statement_rows_needs_a_list():
    row = {"id": "stmt-1"}
    assert rh.statement_rows({"statements": [row, "junk", None]}) == [row]
    assert rh.statement_rows({"statements": []}) == []
    assert rh.statement_rows({"statements": {"id": "stmt-1"}}) is None
    assert rh.statement_rows({"config": {}}) is None
    assert rh.statement_rows([row]) is None


def test_only_the_530a_accounts_are_kept():
    rows = [{"account_number": ACCOUNT, "brokerage_account_type": "plan_530a_trump"},
            {"account_number": OTHER, "brokerage_account_type": "individual"},
            {"brokerage_account_type": "plan_530a_trump"}]
    assert rh.trump_accounts(rows) == [rows[0]]


def test_account_transfers_match_either_side():
    rows = [{"id": "a", "originating_account_id": ACCOUNT},
            {"id": "b", "receiving_account_id": ACCOUNT},
            {"id": "c", "originating_account_id": OTHER}]
    assert [r["id"] for r in rh.account_transfers(rows, ACCOUNT)] == ["a", "b"]


def test_position_urls_and_instruments_once_each():
    pos = f"https://api.robinhood.com/positions/{ACCOUNT}/{INSTRUMENT}/"
    orders = [{"position": pos, "instrument_id": INSTRUMENT},
              {"position": pos, "instrument_id": INSTRUMENT,
               "account_number": ACCOUNT},
              {"position": None, "instrument_id": ""}]
    assert rh.position_urls(orders, ACCOUNT) == [pos]
    assert rh.instrument_ids(orders) == [INSTRUMENT]


@pytest.mark.parametrize("row, account", [
    ({"account_number": ACCOUNT}, ACCOUNT),
    ({"account": f"https://api.robinhood.com/accounts/{OTHER}/"}, OTHER),
    # The number decides over the URL.
    ({"account_number": ACCOUNT,
      "account": f"https://api.robinhood.com/accounts/{OTHER}/"}, ACCOUNT),
    ({"account_number": "", "account": None}, None),
    ({"account": "https://api.robinhood.com/"}, None),
    ({}, None),
])
def test_row_account(row, account):
    assert rh.row_account(row) == account


def test_own_rows_leave_out_another_accounts():
    rows = [{"id": "a", "account_number": ACCOUNT},
            {"id": "b", "account": f"https://api.robinhood.com/accounts/{OTHER}/"},
            {"id": "c"},
            {"id": "d", "account_number": OTHER}]
    assert [r["id"] for r in rh.own_rows(rows, ACCOUNT)] == ["a", "c"]


@pytest.mark.parametrize("url", [
    f"https://api.robinhood.com/positions/{OTHER}/{INSTRUMENT}/",
    f"https://api.robinhood.com/positions/{ACCOUNT}/../../user/",
    f"https://api.robinhood.com/positions/{ACCOUNT}/",
    f"https://bonfire.robinhood.com/positions/{ACCOUNT}/{INSTRUMENT}/",
    "https://api.robinhood.com/user/",
    "https://elsewhere.example/p/",
])
def test_a_position_off_the_accounts_own_is_refused(url):
    with pytest.raises(ValueError):
        rh.position_urls([{"position": url}], ACCOUNT)


@pytest.mark.parametrize("executions, days", [
    ([{"trade_execution_date": "2026-01-03"},
      {"trade_execution_date": "2026-01-02"},
      {"trade_execution_date": "2026-01-03"}], ["2026-01-02", "2026-01-03"]),
    ([{"trade_execution_date": None}, "junk"], []),
])
def test_trade_days(executions, days):
    assert rh.trade_days([{"executions": executions}]) == days
