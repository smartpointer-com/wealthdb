"""`download --check`: the probe of the saved session exits 0 when the
portal names the signed-in user, 1 when it turns the cookie away (a
Viewer answer with no user, or the login form), and 3 when it cannot
tell: a navigation that fails, a page that is neither, or a probe that
breaks off. A fake browser, an invented cookie and invented slugs only.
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
    """A venture GraphQL answer to one Viewer request."""

    def __init__(self, data):
        self.url = f"{download.VENTURE}/venture/graphql"
        self.request = types.SimpleNamespace(
            method="POST",
            post_data=json.dumps({"operationName": "ViewerQuery",
                                  "variables": {}}))
        self._data = data

    def json(self):
        return {"data": self._data}


class _Page:
    def __init__(self, context, *, viewer, form, goto_error):
        self.context, self.url = context, "about:blank"
        self._viewer, self._form, self._goto_error = viewer, form, goto_error

    def goto(self, url, **kw):
        if self._goto_error is not None:
            raise self._goto_error
        self.url = url
        if self._viewer is not None:
            self.context.handler(_Response(self._viewer))

    def wait_for_timeout(self, ms):
        pass

    def locator(self, sel):
        shown = self._form and sel == download.LOGIN_FORM_SELECTOR
        return types.SimpleNamespace(count=lambda: 1 if shown else 0)


def _wire(monkeypatch, *, viewer=None, form=False, goto_error=None,
          page_error=None):
    """Install a fake Camoufox. `viewer` is the Viewer answer's data
    (None: no answer), `form` whether the login form shows, `goto_error`
    the navigation's error and `page_error` the error opening the page."""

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
                         goto_error=goto_error)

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
    _wire(monkeypatch, viewer={"currentUser": None}, form=True)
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
