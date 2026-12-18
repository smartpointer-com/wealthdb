"""Unit tests for cointracking login.py's 2FA step.

When the page does not land on /dashboard after the 2FA submit, login()
shows the page's visible text, which holds CoinTracking's own message, and
asks for another code where the page still has the code field. The text can
reach a log, so the credentials and the code are masked by value.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
COLLECTOR = HERE.parent
sys.path.insert(0, str(COLLECTOR))

import login  # noqa: E402

USERNAME = "demo-user@example.invalid"
PASSWORD = "Pw-not-real-93"


CODE = "135790"


class _Locator:
    def __init__(self, page, selector):
        self._page, self._selector = page, selector

    first = property(lambda self: self)

    def count(self):
        return 0

    def is_visible(self):
        return (self._selector == login.CODE_2FA_SELECTOR
                and self._page.asks_again)

    def inner_text(self, **kw):
        assert self._selector == "body"
        return self._page.text

    def fill(self, value, **kw):
        if self._selector == login.CODE_2FA_SELECTOR:
            self._page.codes.append(value)

    def click(self, *a, **kw):
        pass


class _Page:
    """Signs in and shows the 2FA prompt. It reaches /dashboard once
    `accept` is submitted. Until then it shows `text`, with the code field
    still there when `asks_again`."""

    def __init__(self, text: str, *, asks_again=True, accept=None):
        self.url = "about:blank"
        self.text, self.asks_again, self.accept = text, asks_again, accept
        self.codes: list[str] = []

    def goto(self, url, **kw):
        self.url = url

    def locator(self, selector):
        return _Locator(self, selector)

    def wait_for_selector(self, *a, **kw):
        pass

    def wait_for_url(self, *a, **kw):
        if self.codes[-1] != self.accept:
            raise TimeoutError("still on the 2FA page")


def _codes(monkeypatch, *codes):
    typed = iter(codes)
    monkeypatch.setattr(login, "prompt_for_2fa", lambda: next(typed))


def test_a_refused_code_shows_the_sites_words_without_the_credentials(
        monkeypatch):
    _codes(monkeypatch, CODE)
    page = _Page(f"Hello {USERNAME}\n{PASSWORD}\n\nInvalid 2FA code {CODE}",
                 asks_again=False)
    with pytest.raises(RuntimeError) as err:
        login.login(page, USERNAME, PASSWORD)
    message = str(err.value)
    assert "did not land on /dashboard" in message
    assert "Invalid 2FA code" in message
    for secret in (USERNAME, PASSWORD, CODE):
        assert secret not in message


def test_another_code_is_asked_for_where_the_form_is_back(monkeypatch, caplog):
    _codes(monkeypatch, "111111", CODE)
    page = _Page("Invalid 2FA code", accept=CODE)
    login.login(page, USERNAME, PASSWORD)
    assert page.codes == ["111111", CODE]
    assert "Invalid 2FA code" in caplog.text


def test_the_codes_asked_for_are_bounded(monkeypatch):
    _codes(monkeypatch, *["111111"] * 9)
    page = _Page("Invalid 2FA code")
    with pytest.raises(RuntimeError, match="did not land"):
        login.login(page, USERNAME, PASSWORD)
    assert len(page.codes) == login.CODE_ATTEMPTS
