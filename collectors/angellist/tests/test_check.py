"""`download --check`: the probe of the saved session exits 0 when the
portal names the signed-in user, 1 when it turns the cookie away (a
Viewer answer with no user, or the login form), and 3 when it cannot
tell: a navigation that fails, a page that is neither, or a probe that
breaks off. A download that finds no session (no cookie jar, or a portal
that turns the cookie away) exits 6: a person has to sign in first. One
whose portal answers neither way, or answers no query, exits 3. One that
captures ends its run dir with a complete run.json, and exits 4 where it
missed an answer load reads or a position; a dry run writes nothing. A
fake browser, an invented cookie and invented slugs only.
"""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402
from collectorkit import cli  # noqa: E402

LOGIN_URL = f"{download.VENTURE}/v/login"
USER = {"slug": "demo-user", "investAccounts": [{"slugName": "demo-acct"}]}


class _Response:
    """A venture GraphQL answer to one request of operation `op`."""

    def __init__(self, data, op="ViewerQuery"):
        self.url = f"{download.VENTURE}/venture/graphql"
        self.request = types.SimpleNamespace(
            method="POST",
            post_data=json.dumps({"operationName": op, "variables": {}}))
        self._data = data

    def json(self):
        return {"data": self._data}


def _positions(n, total):
    """A PositionsTable answer: `n` positions of `total`, no next page."""
    return {"invest": {"portfolio": {"positions": {
        "edges": [{"node": {"id": f"p{i}"}} for i in range(n)],
        "totalCount": total, "pageInfo": {"hasNextPage": False}}}}}


# Each route of an invest account, by the end of its path, and the
# answers it fires: the ops load reads.
ROUTES = {
    "/portfolio/dashboard": [("PortfolioDashboardQuery", {}),
                             ("PositionsTableQuery", _positions(1, 1))],
    "/commitments": [("OpenInvestmentsQuery", {})],
    "/taxes-and-documents": [("AccountDocumentsQuery", {})],
    "/funding-accounts": [("InvestmentEntityQuery", {})],
}


class _Page:
    def __init__(self, context, *, viewer, form, goto_error, landing, routes):
        self.context, self.url = context, "about:blank"
        self._viewer, self._form, self._goto_error = viewer, form, goto_error
        self._landing, self._routes = landing, routes

    def goto(self, url, **kw):
        if self._goto_error is not None:
            raise self._goto_error
        self.url = (self._landing if self._landing and url == LOGIN_URL
                    else url)
        if self._viewer is not None:
            self.context.handler(_Response(self._viewer))
        for end, answers in self._routes.items():
            if url.endswith(end):
                for op, data in answers:
                    self.context.handler(_Response(data, op))

    def wait_for_timeout(self, ms):
        pass

    def locator(self, sel):
        shown = self._form and sel == download.LOGIN_FORM_SELECTOR
        return types.SimpleNamespace(count=lambda: 1 if shown else 0)


def _wire(monkeypatch, *, viewer=None, form=False, goto_error=None,
          page_error=None, landing=None, routes=None):
    """Install a fake Camoufox. `viewer` is the Viewer answer's data
    (None: no answer), `form` whether the login form shows, `goto_error`
    the navigation's error, `page_error` the error opening the page,
    `landing` the URL /v/login settles on (None: /v/login itself) and
    `routes` what each route answers beside it (ROUTES' shape)."""

    class _Context:
        handler = None

        def add_cookies(self, cookies):
            pass

        def on(self, event, handler):
            self.handler = handler

        def new_page(self):
            if page_error is not None:
                raise page_error
            return _Page(self, viewer=viewer, form=form,
                         goto_error=goto_error, landing=landing,
                         routes=routes or {})

    class FakeFox:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return _Context()

        def __exit__(self, *exc):
            return False

    stub = types.ModuleType("camoufox.sync_api")
    stub.Camoufox = FakeFox
    monkeypatch.setitem(sys.modules, "camoufox", types.ModuleType("camoufox"))
    monkeypatch.setitem(sys.modules, "camoufox.sync_api", stub)


@pytest.fixture
def jar(tmp_path):
    path = tmp_path / "cookies.json"
    path.write_text(json.dumps([{
        "name": "_angellist_v2", "value": "s", "domain": ".angellist.com",
        "path": "/", "expires": 4102444800, "httpOnly": True,
        "secure": True, "sameSite": "Lax"}]))
    return path


def _check(jar):
    # --settle=-12 leaves the wait for a Viewer answer no time, so a run
    # that never gets one ends at once.
    return download.main(["--cookies", str(jar), "--check", "--settle=-12"])


def test_a_named_user_is_alive(monkeypatch, jar):
    _wire(monkeypatch, viewer={"currentUser": USER})
    assert _check(jar) == cli.EXIT_OK


def test_a_viewer_answer_without_a_user_is_refused(monkeypatch, jar):
    # No login form: the Viewer answer alone refuses the session.
    _wire(monkeypatch, viewer={"currentUser": None})
    assert _check(jar) == cli.EXIT_FAILED


def test_the_login_form_is_refused(monkeypatch, jar):
    _wire(monkeypatch, form=True)
    assert _check(jar) == cli.EXIT_FAILED


def test_a_page_that_is_neither_gives_no_verdict(monkeypatch, jar):
    _wire(monkeypatch)
    assert _check(jar) == cli.EXIT_NO_VERDICT


def test_a_failed_navigation_gives_no_verdict(monkeypatch, jar):
    _wire(monkeypatch, goto_error=RuntimeError("NS_ERROR_UNKNOWN_HOST"))
    assert _check(jar) == cli.EXIT_NO_VERDICT


def test_a_probe_that_breaks_off_gives_no_verdict(monkeypatch, jar):
    _wire(monkeypatch, page_error=RuntimeError("Target closed"))
    assert _check(jar) == cli.EXIT_NO_VERDICT


def test_no_cookie_jar_is_refused(tmp_path):
    assert download.main(["--cookies", str(tmp_path / "missing.json"),
                          "--check"]) == cli.EXIT_FAILED


def test_signed_out_reads_the_viewer_answer_and_the_page():
    page = types.SimpleNamespace(
        locator=lambda sel: types.SimpleNamespace(count=lambda: 0))
    assert download._signed_out({"currentUser": None}, page)
    assert not download._signed_out(None, page)
    assert not download._signed_out({}, page)


# ---- a download that finds no session --------------------------------------

def _download(jar, bronze, *extra):
    # --settle=-14 leaves every wait no time, so the walk ends at once.
    return download.main(["--cookies", str(jar), "--bronze-dir", str(bronze),
                          "--no-documents", "--settle=-14", *extra])


def test_no_cookie_jar_needs_a_person_for_a_download(tmp_path):
    assert _download(tmp_path / "missing.json", tmp_path / "bronze") == \
        cli.EXIT_NEEDS_PERSON == 6


@pytest.mark.parametrize("wired", [{"viewer": {"currentUser": None}},
                                   {"form": True}], ids=["no-user", "form"])
def test_a_download_the_portal_turns_away_needs_a_person(monkeypatch, jar,
                                                         tmp_path, caplog,
                                                         wired):
    _wire(monkeypatch, **wired)
    bronze = tmp_path / "bronze"
    assert _download(jar, bronze) == cli.EXIT_NEEDS_PERSON
    assert "session stale" in caplog.text
    assert not bronze.exists()


def test_a_download_whose_portal_answers_neither_way_gives_no_verdict(
        monkeypatch, jar, tmp_path, caplog):
    # An outage, or a bot wall: no identity and no login form.
    _wire(monkeypatch, landing=f"{download.VENTURE}/v/demo-user/home?ref=x")
    bronze = tmp_path / "bronze"
    assert _download(jar, bronze) == cli.EXIT_NO_VERDICT
    assert "landed on https://venture.angellist.com/v/<slug>/home)" \
        in caplog.text
    assert "demo-user" not in caplog.text
    assert not bronze.exists()


def test_a_download_that_captures_nothing_gives_no_verdict(monkeypatch, jar,
                                                           tmp_path, caplog):
    # The SPA lands on a slug URL without a Viewer answer, and no route
    # answers either.
    _wire(monkeypatch,
          landing=f"{download.VENTURE}/v/demo-user/i/demo-acct")
    bronze = tmp_path / "bronze"
    assert _download(jar, bronze) == cli.EXIT_NO_VERDICT
    assert "nothing captured" in caplog.text
    assert not bronze.exists()


# ---- a download that captures ----------------------------------------------
#
# The fake page answers every navigation with the Viewer: the bootstrap and
# the four routes of USER's one invest account. Each route adds its own
# answers, as ROUTES has them.

def test_a_download_ends_with_a_complete_manifest(monkeypatch, jar,
                                                   tmp_path):
    _wire(monkeypatch, viewer={"currentUser": USER}, routes=ROUTES)
    bronze = tmp_path / "bronze"
    assert _download(jar, bronze) == cli.EXIT_OK
    (run_dir,) = bronze.iterdir()
    ops = {"ViewerQuery": 5, "PortfolioDashboardQuery": 1,
           "PositionsTableQuery": 1, "OpenInvestmentsQuery": 1,
           "AccountDocumentsQuery": 1, "InvestmentEntityQuery": 1}
    assert json.loads((run_dir / "run.json").read_text()) == {
        "status": "complete", "source": "angellist",
        "venture_host": download.VENTURE, "captured_at": run_dir.name,
        "ops": ops, "had_errors": False}
    assert json.loads((run_dir / "viewer.json").read_text()) == {
        "currentUser": USER}
    captures = (run_dir / "captures.jsonl").read_text().splitlines()
    assert sorted(json.loads(line)["op"] for line in captures) == sorted(
        op for op, n in ops.items() for _ in range(n))


@pytest.mark.parametrize("route, answers, missed", [
    ("/commitments", [], "no answer to OpenInvestments"),
    ("/portfolio/dashboard",
     [("PortfolioDashboardQuery", {}), ("PositionsTableQuery", _positions(1, 3))],
     "account 1: 1 of 3 positions"),
], ids=["an-op", "positions"])
def test_a_download_that_missed_an_answer_comes_back_short(
        monkeypatch, jar, tmp_path, caplog, route, answers, missed):
    _wire(monkeypatch, viewer={"currentUser": USER},
          routes={**ROUTES, route: answers})
    bronze = tmp_path / "bronze"
    assert _download(jar, bronze, "--dry-run") == cli.EXIT_SHORT
    assert _download(jar, bronze) == cli.EXIT_SHORT
    (run_dir,) = bronze.iterdir()
    assert json.loads((run_dir / "run.json").read_text())["status"] == \
        "complete"
    assert f"the run came back short: {missed}" in caplog.text


def test_a_download_whose_documents_failed_comes_back_short(monkeypatch, jar,
                                                            tmp_path):
    _wire(monkeypatch, viewer={"currentUser": USER}, routes=ROUTES)
    monkeypatch.setattr(download, "download_documents",
                        lambda cookies, captures, docs_dir, dry_run: 2)
    bronze = tmp_path / "bronze"
    assert download.main(["--cookies", str(jar), "--bronze-dir", str(bronze),
                          "--settle=-14"]) == cli.EXIT_SHORT


def test_a_crash_while_writing_leaves_the_run_in_progress(monkeypatch, jar,
                                                          tmp_path):
    # The in-progress manifest lands before the first capture is written.
    _wire(monkeypatch, viewer={"currentUser": USER}, routes=ROUTES)

    def disk_full(obj):
        raise OSError("disk full")

    monkeypatch.setattr(download.bronze, "canonical_json", disk_full)
    bronze = tmp_path / "bronze"
    with pytest.raises(OSError, match="disk full"):
        _download(jar, bronze)
    (run_dir,) = bronze.iterdir()
    assert json.loads((run_dir / "run.json").read_text()) == {
        "status": "in-progress"}


def test_a_dry_run_writes_nothing(monkeypatch, jar, tmp_path):
    _wire(monkeypatch, viewer={"currentUser": USER}, routes=ROUTES)
    bronze = tmp_path / "bronze"
    assert _download(jar, bronze, "--dry-run") == cli.EXIT_OK
    assert not bronze.exists()
