#!/usr/bin/env python3
"""cointracking session minter — headless Playwright Firefox, CLI-MFA.

Pure-HTTP login does not work: /login.php's POST 1 sends the
password as a session-encrypted blob (32 chars of mixed-case ASCII
including `#`/`%`/`^` — not any standard hash or encoding) computed
by JS on the page. The server accepts md5(password) in POST 1 far
enough to return the 2FA challenge form, but the post-1 session
state isn't fully valid and POST 2 gets bounced back to /login.php.
Reverse-engineering the JS encryption would be fragile.

So login drives a real browser instead. Vanilla Playwright Firefox in
headless mode — no Camoufox stealth, no Xvfb, no VNC, no display.
The browser runs the page's JS-side encryption for free. CLI-MFA
prompt unchanged (stdin); the browser fills the field.

Same CLI surface as the rest of the cointracking subcommands:

  --profile-dir PATH   Persistent Firefox profile (default
                       /secrets/cointracking-profile/, the same
                       dir explore.py uses). Holds the multi-year
                       ctfa<user_id> device-trust cookie so
                       future runs skip the 2FA push.
  --env-file PATH      Bash-sourced env with COINTRACKING_USERNAME
                       / COINTRACKING_PASSWORD.
  --check              Probe the existing profile via GET
                       /dashboard, exit 0 if authenticated, 1 if
                       not, 3 if the probe cannot tell. No
                       credentials posted, no 2FA challenge.
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from pathlib import Path

from collectorkit import cli, debugcap, envfile, launch

log = logging.getLogger("cointracking.login")

BASE = "https://cointracking.info"
LOGIN_URL = f"{BASE}/login.php"
DASHBOARD_URL = f"{BASE}/dashboard"

USER_ENV = "COINTRACKING_USERNAME"
PASS_ENV = "COINTRACKING_PASSWORD"

DEFAULT_PROFILE_DIR = Path("/secrets/cointracking-profile")
DEFAULT_ENV_FILE = Path("/secrets/cointracking.env")

# Form selectors. USER_SELECTOR + PWD_SELECTOR are the same
# heuristic the explore harness's MutationObserver landed on
# (anchored on standard HTML conventions). 2FA selector and
# dont_ask_again are specific to cointracking's known markup.
USER_SELECTOR = (
    "input[type='email'], "
    "input[autocomplete='username'], "
    "input[autocomplete='email'], "
    "input[name*='email' i], "
    "input[name*='user' i], "
    "input[name*='login' i]"
)
PWD_SELECTOR = "input[type='password']"
CODE_2FA_SELECTOR = "input[name='code_2fa']"
DONT_ASK_SELECTOR = "input#dont_ask_again, input[name='dont_ask_again']"
SUBMIT_SELECTOR = (
    "button[type='submit'], input[type='submit'], "
    "button:has-text('Login')"
)
# How many codes one login asks for.
CODE_ATTEMPTS = 3
# How much of a page's text an error quotes.
PAGE_TEXT_CHARS = 1000
# Unauthenticated /dashboard renders a marketing/demo view containing
# the literal text "You need to be logged in: to see this page".
# Authenticated /dashboard does NOT contain this text. This is the
# canonical negative marker for the probe — far more reliable than
# checking the URL (cointracking serves both states under the same
# /dashboard URL with no redirect).
UNAUTH_MARKER = "text=You need to be logged in"


def prompt_for_2fa() -> str:
    """Print a prompt to stderr (visible under output redirect) and
    read one line from stdin. Strips whitespace."""
    return cli.prompt_on_stderr(
        "CoinTracking 2FA: enter your authenticator code, then press Enter.")


def signed_out(page) -> bool:
    """Whether `page` shows the signed-out state: the unauthenticated
    marker, or the login form. The form covers a /dashboard that
    embeds it and a redirect to /login.php."""
    if page.locator(UNAUTH_MARKER).count() > 0:
        return True
    return (page.locator(USER_SELECTOR).count() > 0
            and page.locator(PWD_SELECTOR).count() > 0)


def is_dashboard(page) -> bool:
    """Return True if `page` is currently the AUTHENTICATED
    dashboard. cointracking serves the same /dashboard URL to both
    auth states; the unauthenticated view contains a marketing demo
    with the literal text 'You need to be logged in'. Absence of
    that marker is the canonical positive signal."""
    return "/dashboard" in page.url and not signed_out(page)


def probe(page) -> bool:
    """Navigate to /dashboard. True iff the session is authenticated
    (page settles on /dashboard without surfacing a login form)."""
    page.goto(DASHBOARD_URL, wait_until="domcontentloaded", timeout=30_000)
    return is_dashboard(page)


def check_session(page) -> bool | None:
    """Navigate to /dashboard and read the answer for --check: True for
    the authenticated dashboard, False for the signed-out state or a
    401/403, None for neither (another error status, or a page other
    than /dashboard)."""
    response = page.goto(DASHBOARD_URL, wait_until="domcontentloaded",
                         timeout=30_000)
    status = response.status if response is not None else 200
    if status in (401, 403) or signed_out(page):
        return False
    if status >= 400 or "/dashboard" not in page.url:
        return None
    return True


def submit_code(page, code: str) -> None:
    """Fill in the 2FA code, ask for the long-lived device cookie, and
    submit the form."""
    page.locator(CODE_2FA_SELECTOR).fill(code, timeout=10_000)

    # Tick the "Don't ask again" checkbox. Plants the multi-year
    # ctfa<user_id> cookie so subsequent runs skip the 2FA push.
    #
    # cointracking styles this as a custom checkbox: the native
    # <input> has display:none and a sibling label/div carries the
    # visible UI. Playwright's check() / set_checked() — even with
    # force=True — refuse to "click" an invisible element. So it is
    # driven through JS directly: set .checked and dispatch a
    # change event so any client-side listeners see the state
    # change. Form submission picks up the checked property from
    # the native input regardless of display state.
    dont_ask = page.locator(DONT_ASK_SELECTOR).first
    if dont_ask.count() > 0:
        try:
            dont_ask.evaluate("""el => {
                el.checked = true;
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }""")
            # Verify it stuck — is_checked() reads the .checked
            # property regardless of visibility.
            if dont_ask.is_checked():
                log.info("'don't ask again' ticked (long-lived device cookie)")
            else:
                log.warning("'don't ask again' did not stay ticked "
                            "after JS set; future runs may require "
                            "a fresh 2FA push")
        except Exception as exc:
            # Non-fatal — login still works, just no long-lived cookie.
            log.warning("could not tick 'don't ask again': %s", exc)
    else:
        log.warning("'don't ask again' checkbox not found; future "
                    "runs may require a fresh 2FA push")

    log.info("submitting 2FA form")
    page.locator(SUBMIT_SELECTOR).first.click(timeout=10_000)


def page_text(page, *secrets: str) -> str:
    """The start of the page's visible text on one line, which holds
    CoinTracking's own error message. Every one of `secrets` is masked."""
    try:
        text = page.locator("body").inner_text(timeout=5_000)
    except Exception as exc:
        return f"(page text not readable: {debugcap.safe_error(exc)})"
    text = debugcap.secret_redactor(*secrets)(" ".join(text.split()))
    return text[:PAGE_TEXT_CHARS]


def login(page, username: str, password: str) -> None:
    """Drive the headless browser through cointracking's login.
    Mutates the page's persistent context (cookies + storage) in
    place. Raises RuntimeError on any unrecoverable failure."""
    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30_000)

    # Renewal short-circuit: if the device-trust cookie is still
    # valid, /login.php redirects straight to /dashboard.
    if is_dashboard(page):
        log.info("device-trust cookie already valid; no login needed")
        return

    log.info("filling credentials")
    page.locator(USER_SELECTOR).first.fill(username, timeout=10_000)
    page.locator(PWD_SELECTOR).first.fill(password, timeout=10_000)

    log.info("submitting initial login form")
    page.locator(SUBMIT_SELECTOR).first.click(timeout=10_000)

    # Wait for either the 2FA prompt to render OR the dashboard
    # to land directly (if device-trust was valid but the page
    # auto-routed through /login.php briefly).
    try:
        page.wait_for_selector(
            CODE_2FA_SELECTOR, state="visible", timeout=20_000,
        )
    except Exception as exc:
        if is_dashboard(page):
            log.info("device-trust cookie valid; bypassed 2FA")
            return
        raise RuntimeError(
            f"timed out waiting for 2FA prompt. Current URL: "
            f"{page.url}. The login schema may have changed; "
            f"re-run explore."
        ) from exc

    for attempt in range(1, CODE_ATTEMPTS + 1):
        code = prompt_for_2fa()
        if not code:
            raise RuntimeError("no 2FA code entered; aborting login")
        if not re.fullmatch(r"\d{6}", code):
            log.warning("2FA code is %d chars, expected 6 digits; submitting "
                        "it anyway", len(code))
        submit_code(page, code)
        try:
            page.wait_for_url("**/dashboard*", timeout=30_000)
            break
        except Exception as exc:
            # The page says what went wrong ("Invalid 2FA code", "Session
            # expired", …). Where it shows the code field again, another
            # code is asked for, as the site's own form does.
            shown = page_text(page, username, password, code)
            if (attempt == CODE_ATTEMPTS
                    or not page.locator(CODE_2FA_SELECTOR).first.is_visible()):
                raise RuntimeError(
                    f"did not land on /dashboard after 2FA submit. "
                    f"Current URL: {page.url}. The page says: {shown}"
                ) from exc
            log.error("the code was not accepted. The page says: %s", shown)

    log.info("login successful — landed on %s", page.url)


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--profile-dir", type=Path, default=DEFAULT_PROFILE_DIR,
        help=("Persistent Firefox profile dir. Playwright stores "
              "cookies + localStorage here across runs; the "
              "long-lived ctfa<user_id> device-trust cookie lives "
              "in here. Treat the dir as a credential. Default: "
              "%(default)s."),
    )
    p.add_argument(
        "--env-file", type=Path, default=DEFAULT_ENV_FILE,
        help=("Bash-sourced env file with COINTRACKING_USERNAME / "
              "COINTRACKING_PASSWORD. Skipped silently if absent. "
              "Default: %(default)s."),
    )
    p.add_argument(
        "--check", action="store_true",
        help=("Probe the stored profile by GET /dashboard. Exits 0 "
              "if authenticated, 1 if not, 3 if the probe cannot tell "
              "(no browser, no network, an error page). No credentials "
              "posted, no 2FA challenge."),
    )
    cli.add_standard_args(p, verb="login")
    return p.parse_args(argv)


def open_context(pw, profile_dir: Path):
    """Headless Playwright Firefox on the persistent profile."""
    return pw.firefox.launch_persistent_context(
        user_data_dir=str(profile_dir),
        headless=True,
        viewport={"width": 1280, "height": 800},
        firefox_user_prefs=launch.firefox_prefs(),
    )


def run_check(profile_dir: Path) -> int:
    """Probe the stored profile (check_session). Exit 0 when /dashboard
    shows the authenticated dashboard, 1 when it shows the signed-out
    state or the server refuses (401/403), and 3 when the probe could not
    run or its answer says neither: no verdict either way. Posts no
    credential and raises no 2FA challenge."""
    try:
        # Imported lazily, as in main().
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            context = open_context(pw, profile_dir)
            try:
                page = context.new_page()
                state = check_session(page)
                url = page.url
            finally:
                # Writes back what the visit refreshed in the profile.
                context.close()
    except Exception as exc:
        log.error("no verdict: the session probe could not run (%s)",
                  debugcap.safe_error(exc))
        return cli.EXIT_NO_VERDICT
    if state:
        log.info("session OK — /dashboard reached without login form")
        return cli.EXIT_OK
    if state is False:
        log.error("session invalid — the server refused it, or the "
                  "signed-out view or login form is showing")
        return cli.EXIT_FAILED
    log.warning("no verdict: landed on %s, neither the dashboard nor the "
                "sign-in (the site may be down)", url)
    return cli.EXIT_NO_VERDICT


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose)

    # The default file is optional; a bash error in it stops the run.
    envfile.load(None, candidates=(args.env_file,), logger=log)
    # 0700 profile dir (holds the multi-year session + device-trust cookie),
    # with its regenerable startupCache relocated out of the secrets tree.
    launch.prepare_profile_dir(args.profile_dir)

    if args.check:
        return run_check(args.profile_dir)

    # Imported lazily so `--help` doesn't pay the Playwright import
    # cost.
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        context = open_context(pw, args.profile_dir)
        try:
            page = context.new_page()

            if probe(page):
                log.info("existing profile is still valid — no "
                         "re-login needed")
                return 0

            username = os.environ.get(USER_ENV)
            password = os.environ.get(PASS_ENV)
            if not username or not password:
                log.error("%s / %s not set in env; cannot log in. "
                          "Populate %s and retry.",
                          USER_ENV, PASS_ENV, args.env_file)
                return 1

            try:
                login(page, username, password)
            except RuntimeError as exc:
                log.error("login failed: %s", exc)
                return 1

            if not probe(page):
                log.error("login appeared to succeed but the "
                          "follow-up probe failed; the profile may "
                          "be corrupted")
                return 1

            log.info("session minted in %s", args.profile_dir)
            return 0
        finally:
            # context.close() writes any in-flight profile updates
            # (cookies, localStorage) back to disk. Without this the
            # session cookie would not persist across runs.
            context.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
