"""The exit status of `login --check`.

0 means the stored session works, 1 that UBS serves the sign-in (or there
is no state file), and 3 that the probe could not tell: the browser did
not start, the page did not load, or it landed on neither. A 1 for a probe
that could not run would send a person to scan a QR code for nothing.

The browser is a stub that lands on a given URL, with or without the
contract-number form. Nothing is launched and nothing reaches the network.
"""
from __future__ import annotations

import contextlib
import sys
import types

import pytest

import landmarks as ubs
import login
from collectorkit import cli

WORKBENCH = "https://ebanking-ch1.ubs.com/app/OQJ/1/ebanking/spa.html#/home"
DIALOG = ubs.LOGIN_ENTRY_URL + "?" + ubs.LOGIN_QUERY
NEITHER = "https://ebanking-ch1.ubs.com/synthetic-maintenance"
CONTRACT_INPUT = f'input[name="{ubs.CONTRACT_INPUT_NAME}"]'


class _Locator:
    def __init__(self, n):
        self.n = n

    def count(self):
        return self.n


class _Page:
    def __init__(self, url, *, form=False, goto_error=None):
        self.url = "about:blank"
        self._lands_on = url
        self._form = form
        self._goto_error = goto_error

    def set_default_navigation_timeout(self, _ms):
        pass

    def goto(self, _url, **_kwargs):
        if self._goto_error is not None:
            raise self._goto_error
        self.url = self._lands_on

    def wait_for_function(self, *_args, **_kwargs):
        pass

    def locator(self, selector):
        return _Locator(1 if self._form and selector == CONTRACT_INPUT else 0)


class _Context:
    def __init__(self, page):
        self.page = page

    def new_page(self):
        return self.page

    def close(self):
        pass


class _Browser:
    def __init__(self, page):
        self.page = page

    def new_context(self, **_kwargs):
        return _Context(self.page)

    def close(self):
        pass


@pytest.fixture
def check(monkeypatch, tmp_path):
    """Run login.run_check against a stub `playwright.sync_api`."""
    state = tmp_path / "state.json"
    state.write_text("{}")

    def run(page=None, launch_error=None):
        def launch(**_kwargs):
            if launch_error is not None:
                raise launch_error
            return _Browser(page)
        pw = types.SimpleNamespace(chromium=types.SimpleNamespace(launch=launch))
        fake = types.ModuleType("playwright.sync_api")
        fake.sync_playwright = lambda: contextlib.nullcontext(pw)
        fake.TimeoutError = type("TimeoutError", (Exception,), {})
        monkeypatch.setitem(sys.modules, "playwright",
                            types.ModuleType("playwright"))
        monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
        return login.run_check(state, None, False)
    return run


def test_the_workbench_is_alive(check):
    assert check(_Page(WORKBENCH)) == cli.EXIT_OK


@pytest.mark.parametrize("page", [
    _Page(NEITHER, form=True),
    _Page(DIALOG),
], ids=["contract form", "login dialog URL"])
def test_the_sign_in_is_dead(check, page):
    assert check(page) == cli.EXIT_FAILED


def test_no_state_file_is_dead(tmp_path):
    assert login.run_check(tmp_path / "absent.json", None, False) \
        == cli.EXIT_FAILED


@pytest.mark.parametrize("kwargs", [
    {"page": _Page(NEITHER)},
    {"page": _Page(DIALOG, goto_error=RuntimeError("synthetic: net error"))},
    {"launch_error": RuntimeError("synthetic: no browser")},
], ids=["neither", "page did not load", "browser did not start"])
def test_a_probe_that_cannot_tell_is_no_verdict(check, kwargs):
    assert check(**kwargs) == cli.EXIT_NO_VERDICT
