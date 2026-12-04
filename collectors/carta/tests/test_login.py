"""Tests for carta's `login --check` exit statuses and the sign-in's host
gate.

The check loads app.carta.com on the stored profile: 0 when the app shows,
1 when Carta shows its sign-in, and 3 when the probe cannot tell (the
browser does not start, the page does not load, or it settles on neither).
The sign-in types the email, password and 2FA code only into a page on
Carta's sign-in host; a form anywhere else stops it before anything is
typed there.
The browser is a stand-in; no request leaves the test. Synthetic URLs and
credentials only.
"""
from __future__ import annotations

import contextlib

import pytest

import login
from collectorkit import cli

APP_URL = "https://app.carta.com/investors/individual/1/portfolio/"
SIGNIN_URL = "https://login.app.carta.com/credentials/login/"


class _Locator:
    def __init__(self, n: int):
        self.n = n

    def count(self) -> int:
        return self.n


class _Page:
    """A page that lands on `url` after a goto, showing a login form when
    `form` is set, or whose goto raises `error`."""

    def __init__(self, url: str, *, form: bool = False,
                 error: Exception | None = None):
        self.url = "about:blank"
        self.landing = url
        self.form = form
        self.error = error
        self.visits = []

    def goto(self, url, **kw):
        self.visits.append(url)
        if self.error is not None:
            raise self.error
        self.url = self.landing

    def wait_for_timeout(self, ms) -> None:
        pass

    def locator(self, selector):
        return _Locator(1 if self.form else 0)


def _browser(page: _Page | None = None, error: Exception | None = None):
    """A stand-in for launch.headed_camoufox: a context that opens `page`,
    or a launch that raises `error`."""
    class _Context:
        def new_page(self):
            return page

    @contextlib.contextmanager
    def launch_it(profile_dir, **kw):
        if error is not None:
            raise error
        yield _Context()
    return launch_it


@pytest.fixture()
def check(monkeypatch, tmp_path):
    """Run `login --check` against a stand-in browser."""
    monkeypatch.setattr(login.envfile, "load", lambda *a, **kw: None)
    monkeypatch.setattr(login.launch, "prepare_profile_dir", lambda d: None)

    def run(launch_it) -> int:
        monkeypatch.setattr(login.launch, "headed_camoufox", launch_it)
        return login.main(["--check", "--profile-dir", str(tmp_path)])
    return run


def test_the_app_checks_alive(check):
    page = _Page(APP_URL)
    assert check(_browser(page)) == cli.EXIT_OK
    assert page.visits == [login.BASE]


@pytest.mark.parametrize("page", [
    _Page(SIGNIN_URL),
    _Page("https://app.carta.com/accounts/login/"),
    _Page("https://app.carta.com/", form=True),
])
def test_the_sign_in_checks_dead(check, page):
    assert check(_browser(page)) == cli.EXIT_FAILED


@pytest.mark.parametrize("page", [
    _Page("about:blank"),
    _Page("https://status.example.com/"),
])
def test_a_page_that_is_neither_gives_no_verdict(check, page):
    assert check(_browser(page)) == cli.EXIT_NO_VERDICT


def test_a_page_that_does_not_load_gives_no_verdict(check):
    page = _Page(APP_URL, error=TimeoutError("Timeout 45000ms exceeded"))
    assert check(_browser(page)) == cli.EXIT_NO_VERDICT


def test_a_browser_that_does_not_start_gives_no_verdict(check):
    assert check(_browser(error=RuntimeError("browser closed"))) == \
        cli.EXIT_NO_VERDICT


# ---- the sign-in's host gate ---------------------------------------

EMAIL = "example-user"
PASSWORD = "example-password"
CODE = "123456"

# Pages off Carta's sign-in host. Each names that host in its path, its
# query, its user name, or as the start of its own host name.
OFF_HOST = [
    "https://login.app.carta.com@signin.example.com/credentials/login/",
    "https://signin.example.com/login.app.carta.com/credentials/login/",
    "https://signin.example.com/credentials/login/"
    "?next=https://login.app.carta.com/",
    "https://login.app.carta.com.example.com/credentials/login/",
]

# What each of login.py's selectors finds on a `_FormPage` screen.
_KINDS = {
    login.USER_SELECTOR: "user",
    login.PWD_SELECTOR: "pwd",
    login.EMAIL_NEXT_SELECTOR: "next",
    login.LOGIN_BTN_SELECTOR: "submit",
    login.CODE_2FA_SELECTOR: "code",
    login.REMEMBER_SELECTOR: "remember",
    login.VERIFY_BTN_SELECTOR: "verify",
}


class _Control:
    """A `_FormPage` locator: present when its kind shows on the current
    screen. A fill is recorded with the URL it went to; a click on a
    button moves the page to its next screen."""

    def __init__(self, page: _FormPage, kind: str):
        self.page = page
        self.kind = kind

    @property
    def first(self):
        return self

    def count(self) -> int:
        return 1 if self.kind in self.page.shown else 0

    def fill(self, value, **kw) -> None:
        self.page.typed.append((self.page.url, self.kind, value))

    def click(self, **kw) -> None:
        self.page.clicks.append(self.kind)
        self.page.step += 1

    def evaluate(self, script) -> None:
        pass

    def is_checked(self) -> bool:
        return True


class _FormPage:
    """A sign-in that walks `screens`, each a (URL, kinds shown) pair:
    every goto lands on the first, and each button click moves to the
    next. A wait for a control that does not show times out."""

    def __init__(self, *screens: tuple[str, set[str]]):
        self.screens = screens
        self.step = None
        self.typed: list[tuple[str, str, str]] = []
        self.clicks: list[str] = []

    @property
    def url(self) -> str:
        return "about:blank" if self.step is None else \
            self.screens[self.step][0]

    @property
    def shown(self) -> set[str]:
        return set() if self.step is None else self.screens[self.step][1]

    def goto(self, url, **kw) -> None:
        self.step = 0

    def wait_for_timeout(self, ms) -> None:
        pass

    def wait_for_selector(self, selector, **kw) -> None:
        # login.py waits on one selector, or on two joined by a comma.
        kinds = {kind for sel, kind in _KINDS.items() if sel in selector}
        if not kinds & self.shown:
            raise TimeoutError(f"Timeout waiting for {selector}")

    def wait_for_function(self, script, **kw) -> None:
        pass

    def locator(self, selector) -> _Control:
        return _Control(self, _KINDS[selector])


@pytest.fixture()
def code_on_stdin(monkeypatch):
    """The 2FA code a person types at the prompt."""
    monkeypatch.setattr(login, "prompt_for_2fa", lambda: CODE)


def test_a_two_step_sign_in_on_carta_s_host_is_filled(code_on_stdin):
    page = _FormPage((SIGNIN_URL, {"user", "next"}),
                     (SIGNIN_URL, {"pwd", "submit"}),
                     (SIGNIN_URL, {"code", "remember", "verify"}),
                     (APP_URL, set()))
    login.login(page, EMAIL, PASSWORD)
    assert page.typed == [(SIGNIN_URL, "user", EMAIL),
                          (SIGNIN_URL, "pwd", PASSWORD),
                          (SIGNIN_URL, "code", CODE)]
    assert page.clicks == ["next", "submit", "verify"]


def test_a_one_step_sign_in_on_carta_s_host_is_filled():
    # The device is trusted: the password step lands in the app.
    page = _FormPage((SIGNIN_URL, {"user", "pwd", "submit"}),
                     (APP_URL, set()))
    login.login(page, EMAIL, PASSWORD)
    assert page.typed == [(SIGNIN_URL, "user", EMAIL),
                          (SIGNIN_URL, "pwd", PASSWORD)]


@pytest.mark.parametrize("url", OFF_HOST)
@pytest.mark.parametrize("form", [{"user", "next"},
                                  {"user", "pwd", "submit"}])
def test_a_form_off_carta_s_host_gets_nothing_typed(url, form):
    page = _FormPage((url, form))
    with pytest.raises(RuntimeError, match="not on Carta's sign-in host"):
        login.login(page, EMAIL, PASSWORD)
    assert page.typed == []
    assert page.clicks == []


@pytest.mark.parametrize("url", OFF_HOST)
def test_a_password_step_off_carta_s_host_gets_no_password(url):
    page = _FormPage((SIGNIN_URL, {"user", "next"}),
                     (url, {"pwd", "submit"}))
    with pytest.raises(RuntimeError, match="no password typed"):
        login.login(page, EMAIL, PASSWORD)
    assert page.typed == [(SIGNIN_URL, "user", EMAIL)]


@pytest.mark.parametrize("url", OFF_HOST)
def test_a_2fa_field_off_carta_s_host_gets_no_code(code_on_stdin, url):
    page = _FormPage((SIGNIN_URL, {"user", "pwd", "submit"}),
                     (url, {"code", "verify"}))
    with pytest.raises(RuntimeError, match="no 2FA code typed"):
        login.login(page, EMAIL, PASSWORD)
    assert [kind for _, kind, _ in page.typed] == ["user", "pwd"]
    assert "verify" not in page.clicks


@pytest.mark.parametrize("url", OFF_HOST)
def test_a_form_off_carta_s_host_stops_the_sign_in(monkeypatch, tmp_path,
                                                   url):
    monkeypatch.setattr(login.envfile, "load", lambda *a, **kw: None)
    monkeypatch.setattr(login.launch, "prepare_profile_dir", lambda d: None)
    monkeypatch.setenv("CARTA_USERNAME", EMAIL)
    monkeypatch.setenv("CARTA_PASSWORD", PASSWORD)
    page = _FormPage((url, {"user", "pwd", "submit"}))
    monkeypatch.setattr(login.launch, "headed_camoufox", _browser(page))
    assert login.main(["--profile-dir", str(tmp_path)]) == cli.EXIT_FAILED
    assert page.typed == []


@pytest.mark.parametrize(("url", "signed_in"), [
    (APP_URL, True),
    ("https://fund-admin.app.carta.com/investors/", True),
    (SIGNIN_URL, False),
    ("https://app.carta.com@status.example.com/investors/", False),
    ("https://app.carta.com.example.com/investors/individual/1/portfolio/",
     False),
    ("https://status.example.com/app.carta.com/investors/", False),
    ("https://status.example.com/?next=https://app.carta.com/", False),
])
def test_the_app_is_matched_by_its_host(url, signed_in):
    page = _Page(url)
    page.goto(login.BASE)
    assert login.is_authenticated(page) is signed_in
