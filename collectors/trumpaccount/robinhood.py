#!/usr/bin/env python3
"""The Trump account wire contract — the browserless core shared by
login.py and download.py.

trumpaccount.com is a single-page app over Robinhood's API hosts
(DESIGN.md §A):

  * `api.robinhood.com` — the sign-in (§B), the accounts, orders,
    positions, dividends, instruments and documents (§C–§F);
  * `bonfire.robinhood.com` — the transfers, a contribution's detail, the
    value series and the gift feeds (§D, §F).

Every data call carries the bearer the sign-in minted, and no cookie or
captcha token.

Everything here touches no browser and no network: endpoint builders, the
URL gates, the token parses, the paging rule and the response projections.
All pure, so it is unit-tested against synthetic payloads.
"""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

# --- origins --------------------------------------------------------------

# Signed out, the site's root is the public landing page; the sign-in form
# is at /login (DESIGN.md §B). Signed in, the app opens its home from either.
START_URL = "https://trumpaccount.com/login"
APP_HOST = "trumpaccount.com"
API = "https://api.robinhood.com"
BONFIRE = "https://bonfire.robinhood.com"
# The hosts the bearer is sent to. A URL on any other host never gets it:
# a `next` link or a document's download call is checked first.
API_HOSTS = frozenset({"api.robinhood.com", "bonfire.robinhood.com"})

# The sign-in calls (§B), matched with their method: each is preceded by a
# CORS preflight to the same URL that answers 200 with an empty body.
TOKEN_PATH = "/oauth2/token/"
WORKFLOW_PATH = "/idl/v1/workflow/"
CHALLENGE_RESPOND_RE = re.compile(r"/challenge/[^/]+/respond/$")

# The localStorage entry the app keeps its tokens in (§G).
AUTH_STATE_KEY = "web:auth_state"

# The headers the app sends with every data call (§A), copied from its own
# requests so a release that moves them is followed. The time zone is the
# browser's own, read in the page.
MIRRORED_HEADERS = ("x-robinhood-api-version", "x-hyper-ex")

# --- the sign-in page (§B) ------------------------------------------------

SEL_EMAIL = "form input[name='email']"
SEL_PASSWORD = "form input[name='password'][type='password']"
SEL_SUBMIT = "form:has(input[name='password']) button[type='submit']"
# The SMS step is the page's one dialog, over the form: a six-digit field,
# and the dialog's one submit button, beside the field's form, not inside it.
SEL_DIALOG = "[role='dialog']"
SEL_CODE = "input[data-testid='MfaCodeInput']"
SEL_CODE_SUBMIT = f"{SEL_DIALOG}:has({SEL_CODE}) button[type='submit']"
CODE_DIGITS = 6
SEL_ERRORS = ("[role='alert']",)

# The workflow screen that carries the SMS challenge (§B). Another screen
# (an app push, a selfie, an ID or a bank check) is not driven from here.
SMS_SCREEN_PARAMS = "smsChallengeScreenParams"


def bearer_from_header(value: str | None) -> str | None:
    """The token of an `Authorization: Bearer …` header, or None."""
    if value and value.lower().startswith("bearer "):
        token = value.split(" ", 1)[1].strip()
        return token or None
    return None


def token_from_answer(body: object) -> str | None:
    """The access token of a token answer (§B), or None: the 403 that opens
    the challenge carries a workflow, not a token."""
    if isinstance(body, dict):
        token = body.get("access_token")
        if isinstance(token, str) and token:
            return token
    return None


def token_from_auth_state(raw: object) -> str | None:
    """The access token the app keeps in localStorage (§G), or None."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return token_from_answer(json.loads(raw))
    except ValueError:
        return None


def signin_error(body: object) -> str | None:
    """The refusal text of a token answer, verbatim (`detail`), or None."""
    if isinstance(body, dict):
        detail = body.get("detail")
        if isinstance(detail, str) and detail.strip():
            return detail.strip()
    return None


def workflow_screen(body: object) -> tuple[str | None, dict | None]:
    """The screen a workflow answer routes to: (its name, its SMS challenge
    or None). (None, None) when the answer exits the workflow or routes
    nowhere this module knows."""
    route = body.get("route") if isinstance(body, dict) else None
    replace = route.get("replace") if isinstance(route, dict) else None
    screen = replace.get("screen") if isinstance(replace, dict) else None
    if not isinstance(screen, dict):
        return None, None
    name = screen.get("name") if isinstance(screen.get("name"), str) else ""
    params = screen.get(SMS_SCREEN_PARAMS)
    challenge = (params.get("sheriffChallenge")
                 if isinstance(params, dict) else None)
    return name, challenge if isinstance(challenge, dict) else None


def challenge_outcome(body: object) -> tuple[str | None, int | None]:
    """A challenge answer's (status, remaining attempts)."""
    if not isinstance(body, dict):
        return None, None
    status = body.get("status") if isinstance(body.get("status"), str) else None
    left = body.get("remaining_attempts")
    return status, left if isinstance(left, int) and not isinstance(left, bool) else None


class BearerEnded(Exception):
    """The API refused the bearer (HTTP 401 or 403): it expired or was
    ended. Nothing after it in the run can be read, so the run stops."""


BEARER_REFUSED = (401, 403)

# A document is a PDF only when its body starts with this.
PDF_MAGIC = b"%PDF"


def is_pdf(body: object) -> bool:
    return isinstance(body, (bytes, bytearray)) and bytes(body).startswith(PDF_MAGIC)


def _https_parts(url: object):
    """The parts of a plain https URL, or None. A URL with a user part, a
    backslash, a space, a control or a non-ASCII character is refused: on
    those this parser and the browser's can disagree on the host."""
    if not (isinstance(url, str) and url.isascii() and url.isprintable()
            and " " not in url and "\\" not in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or "@" in parts.netloc:
        return None
    return parts


def is_api_url(url: object) -> bool:
    """True for an https URL on a host the bearer may go to."""
    parts = _https_parts(url)
    return parts is not None and parts.hostname in API_HOSTS


# An order's position resource: this account's, one instrument (§F).
_POSITION_PATH = re.compile(r"/positions/([^/]+)/[0-9A-Za-z-]+/")


def is_position_url(url: object, account_number: str) -> bool:
    """True for `account_number`'s position resource on api (§F)."""
    parts = _https_parts(url)
    match = _POSITION_PATH.fullmatch(parts.path) if parts else None
    return (match is not None and parts.hostname == "api.robinhood.com"
            and match.group(1) == account_number)


def is_document_download_url(url: object) -> bool:
    """True for the custodial documents' download call on api (§E), the one
    call a listed document's `download_request_url` may make."""
    parts = _https_parts(url)
    return (parts is not None and parts.hostname == "api.robinhood.com"
            and parts.path == DOCUMENTS_PATH + "download/")


# The presigned links a document download answers with are on S3 (§E).
DOCUMENT_LINK_HOST_SUFFIX = ".s3.amazonaws.com"


def is_document_link(url: object) -> bool:
    """True for a presigned S3 link over https, the one place a document's
    bytes are fetched from (§E)."""
    parts = _https_parts(url)
    return (parts is not None
            and (parts.hostname or "").endswith(DOCUMENT_LINK_HOST_SUFFIX))


# --- data endpoints (§C–§F) -----------------------------------------------
#
# The queries are the app's own, page sizes included.

def _q(value: object) -> str:
    return quote(str(value), safe="")


def accounts_url() -> str:
    return f"{API}/accounts/?" + urlencode({
        "default_to_all_accounts": "true", "include_managed": "true",
        "include_multiple_individual": "true",
        "include_pending_ownership_transition": "true",
        "is_default": "false"})


def orders_url(account_number: str) -> str:
    return f"{API}/orders/?" + urlencode({
        "account_numbers": account_number, "include_managed": "true",
        "page_size": 10})


def dividends_url(account_number: str) -> str:
    return f"{API}/dividends/?" + urlencode({
        "account_numbers": account_number, "include_managed": "true",
        "page_size": 100})


def transfers_url() -> str:
    """Every transfer the login sees; the walk keeps a 530A account's."""
    return f"{BONFIRE}/paymenthub/unified_transfers/?" + urlencode(
        {"page_size": 50})


ACCOUNT_TYPE = "PLAN_530A_TRUMP"


def contribution_url(transfer_id: str) -> str:
    """A transfer's detail as a contribution: its direction and tax year."""
    return f"{BONFIRE}/rad/windsor/transfer?" + urlencode(
        {"transferId": transfer_id, "accountType": ACCOUNT_TYPE})


def instruments_url(ids: list[str]) -> str:
    return f"{API}/instruments/?" + urlencode(
        {"active_instruments_only": "false", "ids": ",".join(ids)})


def performance_url(account_number: str) -> str:
    """The account's value series over its whole life."""
    return f"{BONFIRE}/portfolio/performance/{_q(account_number)}?" + urlencode({
        "chart_style": "PERFORMANCE", "chart_type": "historical_portfolio",
        "display_span": "all", "exclude_event_contracts": "true",
        "include_all_hours": "false"})


DOCUMENTS_PATH = "/documents/edocs_v2/custodial/"
EDOC_FILE_TYPE = "pdf"
TRADE_CONFIRM = "plan_530a_trump_trade_confirm"
STATEMENT = "plan_530a_trump_statement"


def documents_url(account_number: str, *, edoc_type: str, day: str) -> str:
    """The account's documents of one type and date, as the app asks for
    them (§E)."""
    return f"{API}{DOCUMENTS_PATH}?" + urlencode({
        "account_id": account_number, "date": day, "edoc_type": edoc_type,
        "file_type": EDOC_FILE_TYPE})


def statements_url() -> str:
    """The statements screen's listing: every monthly statement of the
    login's 530A accounts, each with its account and its download call
    (§E). The screen's configuration comes with it, and is not kept."""
    return f"{BONFIRE}/rad/statements?" + urlencode({
        "accountTypeSelector.plan530aTrump.documentCategory.statement"
        ".selected": "true"})


def gift_history_url(account_number: str) -> str:
    return f"{BONFIRE}/psp/gifts/history/?" + urlencode(
        {"account_numbers": account_number})


def gifting_url() -> str:
    return f"{BONFIRE}/rad/gifting/gifts?" + urlencode({"pageSize": 10})


# --- projections ----------------------------------------------------------

BROKERAGE_ACCOUNT_TYPE = "plan_530a_trump"


def results(body: object) -> list[dict] | None:
    """A listing's `results` rows, or None when the answer has no list."""
    if isinstance(body, dict) and isinstance(body.get("results"), list):
        return [r for r in body["results"] if isinstance(r, dict)]
    return None


def next_url(body: object) -> str | None:
    """A listing's `next` page, or None at its end. Raises ValueError for a
    `next` the bearer may not follow (relative, http, another host): the
    listing names a page it cannot read."""
    nxt = body.get("next") if isinstance(body, dict) else None
    if not nxt:
        return None
    if not is_api_url(nxt):
        raise ValueError("the next page is off the API hosts")
    return nxt


def names_next_page(body: object) -> bool:
    """True when an answer names another page: a non-empty `next`, or the
    `nextCursor` the gift feeds page by (§D)."""
    return isinstance(body, dict) and bool(body.get("next")
                                           or body.get("nextCursor"))


def trump_accounts(rows: list[dict]) -> list[dict]:
    """The 530A accounts among the login's accounts. Any other account the
    login reaches is out of scope (AGENTS.md) and never kept."""
    return [r for r in rows
            if r.get("brokerage_account_type") == BROKERAGE_ACCOUNT_TYPE
            and isinstance(r.get("account_number"), str)
            and r["account_number"]]


def row_account(row: dict) -> str | None:
    """The account a listing row names: its `account_number`, else the last
    path segment of its `account` resource URL. None when it names none.
    The download keeps an account's rows by it, and the loader checks
    them by it."""
    number = row.get("account_number")
    if isinstance(number, str) and number:
        return number
    url = row.get("account")
    if isinstance(url, str):
        segments = [s for s in urlsplit(url).path.split("/") if s]
        if segments:
            return segments[-1]
    return None


def own_rows(rows: list[dict], account_number: str) -> list[dict]:
    """The rows of a listing that name `account_number`, or no account."""
    return [r for r in rows if row_account(r) in (None, account_number)]


def account_transfers(rows: list[dict], account_number: str) -> list[dict]:
    """The transfers that name `account_number` on either side (§D)."""
    return [r for r in rows
            if account_number in (r.get("originating_account_id"),
                                  r.get("receiving_account_id"))]


def position_urls(orders: list[dict], account_number: str) -> list[str]:
    """The position resources the orders of `account_number` name, each
    once, in order (§F). The orders are the account's own (`own_rows`).
    Raises ValueError for a position that is not this account's resource:
    reading it, or leaving it out, would misstate what the account
    holds."""
    seen: list[str] = []
    for order in orders:
        url = order.get("position")
        if not url:
            continue
        if not is_position_url(url, account_number):
            raise ValueError("an order names a position off the account's own")
        if url not in seen:
            seen.append(url)
    return seen


def instrument_ids(orders: list[dict]) -> list[str]:
    seen: list[str] = []
    for order in orders:
        iid = order.get("instrument_id")
        if isinstance(iid, str) and iid and iid not in seen:
            seen.append(iid)
    return seen


def trade_days(orders: list[dict]) -> list[str]:
    """The trade dates of the orders' executions, each once, sorted."""
    days = {e["trade_execution_date"] for o in orders
            for e in o.get("executions") or []
            if isinstance(e, dict)
            and isinstance(e.get("trade_execution_date"), str)}
    return sorted(days)


def statement_rows(body: object) -> list[dict] | None:
    """The statements of a statements answer (§E), or None when it holds
    no list."""
    rows = body.get("statements") if isinstance(body, dict) else None
    return [r for r in rows if isinstance(r, dict)] \
        if isinstance(rows, list) else None


def json_download_url(url: str) -> str:
    """A document's download URL as the app calls it: with `redirect=false`,
    so the answer is the presigned link as JSON (§E). Without it the API
    redirects to the link, a cross-origin hop the page's `fetch()` is
    refused."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k != "redirect"]
    query.append(("redirect", "false"))
    return parts._replace(query=urlencode(query)).geturl()


def download_link(body: object) -> str | None:
    """The presigned S3 link a document download answers with (§E), or
    None for an answer without one."""
    url = body.get("download_url") if isinstance(body, dict) else None
    return url if is_document_link(url) else None
