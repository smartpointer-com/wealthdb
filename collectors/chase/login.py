#!/usr/bin/env python3
"""chase login + scrape driver — the one-shot the wrapper's `download` runs.

Chase invalidates the session when Firefox closes and forces a fresh 2FA
challenge at every sign-in (DESIGN.md §F), so — like the schwab-web twin —
login and scrape happen in **one browser lifetime**: each run pays one 2FA.
There is nothing durable to persist between runs, so the `login` verb folds
into `download`; this script backs both.

Two 2FA modes, mirroring schwab-web:

* **CLI-MFA (default, `download`)** — headed Camoufox under Xvfb with **no
  VNC**. login.py pre-fills the form, submits it, then drives the fraud
  challenge from the **terminal** via `auth_dialog.py`: it prompts which
  number to text, reads the code from stdin, and types it into the page.
  Push and voice are handled too (approve on the phone / read the code
  aloud). The browser holds the cookie and lets Chase's JS finish the
  sign-in, so nothing is replayed out-of-band.
* **VNC (`vnc-login`, `--no-cli-mfa`)** — the fallback when the CLI drive
  can't find a challenge control (the challenge UI selectors are
  trace-derived — DESIGN.md §5): x11vnc is exposed and the human completes
  Sign In + 2FA by hand in the browser.

Authentication is detected from **network traffic**, not the URL: the
pre-auth logon page and the signed-in dashboard share the URL
`/web/auth/dashboard#/dashboard/overview` (§A), so the URL can't tell them
apart. What differs is which `/svc/` calls fire — the post-auth router
(`/user/router/list`) and the account API (`/accounts/secure/…`) fire only
once 2FA has completed.

Modes:
  --check   probe the persisted profile against an authenticated surface and
            exit 0 (alive) / 1 (dead: the sign-in form shows) / 3 (no
            verdict). Dead between runs is expected (§F).
  default   pre-fill, complete 2FA (CLI or VNC), then scrape via
            download.walk() into --bronze-dir.

Read-only (AGENTS.md): never a money-movement, card-management, or settings
surface. The scrape this drives covers both readable products — the deposit
accounts and the credit cards.
"""
from __future__ import annotations

import argparse
import contextlib
import logging
import sys
from pathlib import Path
from urllib.parse import urlparse

from collectorkit import bronze, cli, debugcap, launch, loginform
from collectorkit import explore as kit_explore
from collectorkit.launch import page_url, pump, wait_for

import auth_dialog
import mdsui
# Frame-aware helpers for Chase's iframed, open-shadow MDS UI, shared with
# download.py, imported under module-private aliases.
from mdsui import (locate as _locate, first_in_frames as _first_in_frames,
                   activate as _activate, click_role as _click_role,
                   deep_click_text as _deep_click_text)
# Reuse explore's validated, frame-aware login pre-fill and its paths rather
# than a second copy — same collector, same selectors, and the one profile.
from explore import (DEFAULT_ENV_FILE, DEFAULT_PROFILE_DIR, HOST_RE,
                     PASS_ENV, USER_ENV, USER_SELECTOR, _maybe_prefill_login)
from explore import DEFAULT_URL as START_URL

log = logging.getLogger("chase.login")

# See the module docstring: authenticated iff a signed-in /svc/ call is seen.
AUTHED_SVC_MARKERS = ("/user/router/list", "/accounts/secure/")

# How long to auto-detect an in-app-push approval before falling back to a
# keypress. Long enough for a prompt approval to be caught hands-free; short
# enough not to feel stuck when the pinned camoufox drops the completion event.
PUSH_AUTODETECT_S = 90

# Challenge-UI controls, from the captured DOM (§A/§5). The step-up page
# ("Confirm your identity") is Chase's MDS design system: a list of methods
# `<mds-list-item id=… label=…>`, then a code field. Each factor maps to the
# selector of its list item and the labels it is known by. One build of the
# page ids an item by Chase's own factor code, another by a name (§A). The
# label is read off the item first (_factor_labels), so a reworded one is
# still found. The OTP input follows the standard one-time-code descriptors;
# submit is via Enter, so no button selector is needed.
FACTOR_CONTROL = {
    auth_dialog.FACTOR_INAPP: (
        "#INAPP, #inAppSend",
        ("Get a notification", "Confirm using our mobile app")),
    auth_dialog.FACTOR_OTP_SMS: ("#OTP_SMS, #sms", ("Get a text",)),
    auth_dialog.FACTOR_OTP_VOICE: ("#OTP_VOICE, #voice", ("Get a call",)),
}
# How long a method's row may take to render once the menu has arrived,
# and the "Next" button once a method or a phone is picked.
FACTOR_RENDER_S = 10
NEXT_RENDER_S = 20
# The visible code field is the inner `#otpInput-input` (a password input with
# autocomplete=one-time-code) inside the `mds-text-input-secure`'s open shadow —
# NOT the host `#otpInput`, and NOT the hidden disabled `[name=otp-input]`
# backing input beside it. The generic descriptors trail as a fallback.
OTP_INPUT_SELECTOR = (
    "#otpInput-input, input[autocomplete='one-time-code'], "
    "input[inputmode='numeric'], input[name*='otp' i]:not([type='hidden']), "
    "input[id*='otp' i]:not([type='hidden']), input[maxlength='8'], "
    "input[type='tel']"
)


def is_authenticated_response(url: str, status: int) -> bool:
    """True when a `/svc/` response marks a completed sign-in (see
    AUTHED_SVC_MARKERS). Browserless, so it is unit-tested."""
    if not 200 <= status < 400:
        return False
    if "/svc/" not in url:
        return False
    return any(m in url for m in AUTHED_SVC_MARKERS)


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip().splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--profile-dir", type=Path, default=DEFAULT_PROFILE_DIR,
                   help="Persistent Camoufox profile dir. Default: %(default)s.")
    p.add_argument("--bronze-dir", type=Path, default=None,
                   help="Bronze tree root; required for the scrape path "
                        "(the download verb passes /data).")
    p.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE,
                   help="Bash-sourced env file with CHASE_USERNAME / "
                        "CHASE_PASSWORD. Default: %(default)s.")
    p.add_argument("--check", action="store_true",
                   help="Probe the persisted session: exit 0 alive, 1 "
                        "dead, 3 no verdict; no 2FA push. Reports DEAD "
                        "between runs by design.")
    p.add_argument("--cli-mfa", dest="cli_mfa", action="store_true",
                   default=True,
                   help="Drive 2FA from the terminal, no VNC (default).")
    p.add_argument("--no-cli-mfa", dest="cli_mfa", action="store_false",
                   help="Wait for Sign In + 2FA to be done by hand over VNC "
                        "(the vnc-login fallback).")
    p.add_argument("--mfa-timeout", type=int, default=300,
                   help="Seconds to wait for 2FA to complete. Default: "
                        "%(default)s.")
    p.add_argument("--no-documents", action="store_true",
                   help="Skip the statement-PDF pass (the run's heavy part).")
    p.add_argument("--dry-run", action="store_true",
                   help="Walk after login but export nothing.")
    p.add_argument("--debug", action="store_true",
                   help="Capture the login + challenge DOM/screenshots into "
                        "--screenshot-dir (for pinning selectors), and keep "
                        "every /svc/ JSON body under the run's raw/svc/.")
    p.add_argument("--screenshot-dir", type=Path, default=Path("/debug"),
                   help="Where login diagnostics land (outside bronze). "
                        "Default: %(default)s.")
    # Standard fleet flags for the download verb (-v, --lookback).
    cli.add_standard_args(p, verb="download")
    return p.parse_args(argv)


class _AuthWatch:
    """Watch the context's responses: flip `ok` on a signed-in `/svc/` call,
    and stash the `challenge-options` body (the factor menu) the CLI 2FA
    needs. `invoked` marks that Chase accepted the invocation (a code was
    sent or a push fired); `invocation_status` holds the HTTP status of an
    invocation Chase refused."""

    def __init__(self):
        self.ok = False
        self.challenge_options = None
        self.invoked = False          # Chase accepted a challenge invocation
        self.invocation_status = None  # the status of one it refused

    def attach(self, context):
        context.on("response", self._on_response)
        return self

    def _on_response(self, resp):
        try:
            url = resp.url
            if resp.request.method.upper() == "OPTIONS":
                # A CORS preflight answers 200 for the URL it precedes, so an
                # auth signal keyed on URL + status would read one as a
                # completed sign-in. The /svc/ calls are same-origin today and
                # send none; the guard costs nothing and the amex sibling hit
                # exactly this live.
                return
            if is_authenticated_response(url, resp.status):
                self.ok = True
            if "/svc/" not in url:
                return
            if "challenge-options" in url:
                body = resp.json()
                if isinstance(body, dict):
                    self.challenge_options = body
            elif "challenge-invocations" in url:
                # A 2xx means the method truly registered: a code was
                # texted/called or a push was sent. Any other status is
                # Chase refusing it, and nothing reaches the phone.
                if 200 <= resp.status < 300:
                    self.invoked = True
                else:
                    self.invocation_status = resp.status
        except Exception:            # pragma: no cover — defensive
            pass


# The authenticated app shell renders a brand bar + primary nav (a sign-out
# button, the Accounts menu) that the sign-in / challenge pages never do. A
# live DOM poll for these is the robust auth signal: the pinned camoufox drops
# some response/navigation events (see schwab-web `_wait_for_post_auth`), so the
# response watcher alone can miss the completion across the approval navigation.
_AUTHED_DOM_JS = (
    "() => !!document.querySelector("
    "'#brand_bar_sign_in_out, #primaryNavigationBar, #requestAccounts')")


def _authenticated_live(page) -> bool:
    """True when a live DOM check finds the authenticated app shell in a
    chase frame — a poll that doesn't depend on the response events being
    delivered."""
    for frame in mdsui.chase_frames(page):
        with contextlib.suppress(Exception):
            if frame.evaluate(_AUTHED_DOM_JS):
                return True
    return False


def _session_authed(page, watch: _AuthWatch) -> bool:
    """The one definition of "signed in": the response watcher saw the
    authenticated call OR the live DOM shows the app shell."""
    return watch.ok or _authenticated_live(page)


def _capture(page, args, name: str) -> None:
    """DOM + screenshot to --screenshot-dir, only under --debug. Also dumps
    each chase.com **frame** DOM (`<name>-frameN.html`) — the login form and
    challenge live in an iframe, so the main-document capture alone doesn't
    show their controls.

    Every dump goes through the run's credential mask as well as the
    password-input blanking, so a credential the markup carries somewhere
    other than a password input — a hidden field, a bootstrap script — is
    masked too."""
    if not args.debug:
        return
    redact = debugcap.env_redactor(USER_ENV, PASS_ENV)
    debugcap.capture_page(page, args.screenshot_dir, name, log=log,
                          redact=redact)
    with contextlib.suppress(Exception):
        d = debugcap.capture_dir(args.screenshot_dir)
        for i, frame in enumerate(mdsui.chase_frames(page)):
            with contextlib.suppress(Exception):
                # Scrubbed like the main document: the sign-in form lives in
                # one of these frames, so a serialized capture carries the
                # typed password in a `value` attribute.
                (d / f"{name}-frame{i}.html").write_text(
                    debugcap.scrub_dom(frame.content(), redact),
                    encoding="utf-8")


def _signin_shown(page) -> bool:
    """Whether a chase frame shows the sign-in form: its password field."""
    return _locate(page, "input[type='password']") is not None


def run_check(profile_dir: Path) -> int:
    """Load the dashboard on the persisted profile and watch for an
    authenticated `/svc/` call. Exit 0 if the session is alive, 1 when the
    sign-in form shows instead (dead between runs is expected — §F), and 3
    when neither appeared or the browser did not start: no verdict either
    way. It fills and submits nothing, so no 2FA fires."""
    try:
        with launch.persistent_camoufox(profile_dir) as (ctx, page):
            watch = _AuthWatch().attach(ctx)
            try:
                page.goto(START_URL, wait_until="domcontentloaded",
                          timeout=45_000)
            except Exception as exc:
                log.warning("check navigation failed: %s",
                            debugcap.safe_error(exc))
            if wait_for(lambda: _session_authed(page, watch), page, 20):
                log.info("session ALIVE")
                return cli.EXIT_OK
            # The form lives in an iframe that can mount late.
            if wait_for(lambda: _signin_shown(page), page,
                        SIGNIN_FORM_WAIT_S):
                log.info("session DEAD — a fresh login is required "
                         "(expected between runs)")
                return cli.EXIT_FAILED
    except Exception as exc:
        log.error("no verdict: the session probe could not run (%s)",
                  debugcap.safe_error(exc))
        return cli.EXIT_NO_VERDICT
    log.warning("no verdict: neither a session nor the sign-in form "
                "appeared (no network, or the site is down?)")
    return cli.EXIT_NO_VERDICT


# How long the sign-in form gets to mount. The form lives in an iframe
# that loads after the page's own DOMContentLoaded, and a slow or
# throttled load can take tens of seconds.
SIGNIN_FORM_WAIT_S = 45


def _prefill(page, username: str, password: str) -> bool:
    """Poll explore's frame-aware prefill until the form holds both fields
    (the SPA / iframe form may mount late). False when one does not appear
    or does not hold its value.

    The fill's True speaks for any one field, so each field gets a call of
    its own, with the other marked done. The password is written over
    whatever its field shows, so its True means the env file's value. A
    username the form already shows (one Chase remembers) is left as it
    is; an empty field must take the env file's."""
    user, pwd = (id(page), "user"), (id(page), "pwd")
    missing = [user, pwd]
    for _ in range(SIGNIN_FORM_WAIT_S):
        for field in list(missing):
            done = {user, pwd} - {field}
            shown = field == user and _shown_username(page)
            if _maybe_prefill_login(page, username, password, done,
                                    overwrite=field == pwd) or (
                    shown and field in done):
                missing.remove(field)
            elif field in done:
                return False        # typed, and the field did not hold it
        if not missing:
            return True
        pump(page, 1000)
    return False


def _shown_username(page) -> bool:
    """Whether the username field of the sign-in form holds a value before
    the fill: one Chase remembers. Looks where the fill writes, the first
    chase.com frame with a visible password field beside a visible
    username field."""
    for frame in page.frames:
        try:
            if not HOST_RE.search(urlparse(frame.url).hostname or ""):
                continue
            pwd = frame.locator(loginform.DEFAULT_PASSWORD_SELECTOR).first
            user = frame.locator(USER_SELECTOR).first
            if not (pwd.count() and pwd.is_visible()
                    and user.count() and user.is_visible()):
                continue
            return bool(user.input_value(timeout=1000))
        except Exception:  # noqa: BLE001 — a frame that went away
            continue
    return False


def _page_shape(page) -> str:
    """What the browser shows, for a log line: the page's host and each
    chase.com frame's host and input count. No URL path, no values."""
    parts = [f"page={urlparse(page_url(page)).hostname or '?'}"]
    for frame in page.frames:
        host = urlparse(frame.url).hostname or "?"
        try:
            n = frame.locator("input").count()
        except Exception:
            n = "?"
        parts.append(f"{host}:{n}")
    return " ".join(parts)


def _submit_signin(page) -> bool:
    """Submit the sign-in form (which lives in a chase.com iframe) once.
    Pressing Enter in the password field triggers the form's native submit,
    robust without a hard-coded button selector; a button is used only when
    the field is not there (loginform.submit_once)."""
    # The pre-fill has already waited for the form; this wait only covers
    # a form that mounted after a fill was skipped or failed.
    wait_for(lambda: _locate(page, "input[type='password']") is not None,
             page, 15)
    pwd = _locate(page, "input[type='password']")
    choices = [(pwd, "enter")] if pwd is not None else []
    for sel in ('button:has-text("Sign in")', 'button[type="submit"]',
                'input[type="submit"]', '#signin-button', '#signin'):
        b = _locate(page, sel)
        if b is not None:
            choices.append((b, "click"))
    return loginform.submit_once(choices, what="the sign-in form",
                                 timeout_ms=3000) is not None


def _factor_labels(page, factor: str) -> list[str]:
    """What the method's row may be labeled: the `label` its list item
    carries on this page, then the known ones."""
    sel, known = FACTOR_CONTROL[factor]
    shown = None
    item = _first_in_frames(page, sel)
    if item is not None:
        with contextlib.suppress(Exception):
            shown = (item.get_attribute("label") or "").strip()
    return list(dict.fromkeys([*([shown] if shown else []), *known]))


def _click_factor(page, factor: str) -> bool:
    """Select a 2FA method in the "Confirm your identity" MDS list.

    The mds-list-item is a data element with an EMPTY shadow root; the visible
    row is rendered as an `<a href>` (role=link) deeper in the mds-list's OPEN
    shadow, with the handler on that anchor. A real Playwright click on it by
    role+name fires it; the deep-shadow and host-id clicks are fallbacks, tried
    only when no earlier one found the row. A pick may open the next page, so a
    click that raised counts as made (mdsui `once`)."""
    # The list draws its rows after the items are there.
    wait_for(lambda: any(mdsui.role_shown(page, "link", name)
                         for name in _factor_labels(page, factor)),
             page, FACTOR_RENDER_S)
    sel, _ = FACTOR_CONTROL[factor]
    labels = _factor_labels(page, factor)
    return (any(_click_role(page, "link", name, once=True) for name in labels)
            or any(_deep_click_text(page, name, once=True) for name in labels)
            or _activate(page, sel, once=True))


def _click_next(page) -> bool:
    """Click the challenge "Next" button once. It renders as role=button
    "Next" in the mds-button's open shadow, which a real Playwright click by
    role fires; the host id / shadow-text clicks are fallbacks, tried only
    when no earlier one found the button. Next sends the push or the
    code, or submits the code, so a click that raised counts as made (mdsui
    `once`)."""
    return (_click_role(page, "button", "Next", once=True)
            or _activate(page, "#next-content", once=True)
            or _deep_click_text(page, "Next", once=True))


def _next_if_unsent(page, watch: _AuthWatch) -> None:
    """After a method or a phone is picked: click the "Next" that sends the
    challenge. It may be on the same page or on one that follows, and its id
    differs between builds, so the button is known by its role and name. A
    challenge that has gone out already is not sent again. A button that
    never shows is logged, and the caller's own wait decides."""
    def answered() -> bool:
        return watch.invoked or watch.invocation_status is not None

    def shown() -> bool:
        return (mdsui.role_shown(page, "button", "Next")
                or _first_in_frames(page, "#next-content") is not None)

    wait_for(lambda: answered() or shown(), page, NEXT_RENDER_S)
    if not answered() and not _click_next(page):
        log.warning("no Next button found on the page; the challenge may not "
                    "have been sent")


def _enter_otp(page, code: str) -> bool:
    """Type the one-time code into the secure code field and submit.

    `#otpInput` is an `mds-text-input-secure` whose real `<input>` lives in an
    OPEN shadow root. Playwright's selector engine pierces open shadow, so the
    reliable path is a real locator on that inner input — click it, then type
    with real key events — not focusing the zero-box host (which does not
    delegate the keystrokes). Returns True only once the code is typed AND the
    submit control is clicked, so a failure surfaces instead of waiting out the
    MFA timeout."""
    field = None
    for frame in mdsui.chase_frames(page):
        with contextlib.suppress(Exception):
            for sel in ("#otpInput-input", OTP_INPUT_SELECTOR):
                loc = frame.locator(sel).first
                if loc.count():
                    field = loc
                    break
        if field is not None:
            break
    if field is None:
        return False
    try:
        field.click(timeout=3000)
        field.fill("")                 # clear any prior / rejected value first
        page.keyboard.type(code, delay=30)
    except Exception as exc:
        # safe_error, never %r: a Playwright Call log can reproduce the
        # typed code.
        log.debug("OTP entry failed: %s", debugcap.safe_error(exc))
        return False
    return _submit_otp(page)


def _submit_otp(page) -> bool:
    """Submit the entered code with one click. The step-up page uses "Next";
    a build that labels it "Submit"/"Verify" is covered too, tried only when
    no earlier button was found."""
    return (_click_next(page)
            or _click_role(page, "button", "Submit", once=True)
            or _click_role(page, "button", "Verify", once=True))


def _cli_two_factor(page, watch: _AuthWatch, args) -> int:
    """Drive the fraud challenge from the terminal. Returns 0 on an
    authenticated session, non-zero (with a captured DOM + a pointer to
    vnc-login) when a challenge control can't be driven. Raises
    ChallengeError when the dialog at the terminal ends without an answer:
    no method to offer, three entries it cannot read, or a closed stdin."""
    # Wait for either the challenge menu or an already-authenticated session
    # (a recently-trusted device may skip the challenge and land signed in —
    # detected via the live DOM check, not just the response event).
    wait_for(lambda: _session_authed(page, watch)
             or watch.challenge_options is not None, page, 60)
    if _session_authed(page, watch):
        return 0
    if watch.challenge_options is None:
        _capture(page, args, "post-signin-no-challenge")
        log.error("no 2FA challenge or session detected after sign-in. "
                  "Check the credentials, or retry with vnc-login. "
                  "(DOM captured with --debug.)")
        return 1

    _capture(page, args, "challenge")
    menu = auth_dialog.parse_challenge_options(watch.challenge_options)
    log.info("%s", menu.summary())
    factor = auth_dialog.choose_factor(menu)

    # Pick the method in the "Confirm your identity" mds-list — the menu was
    # read off the network response, but the browser only sends a code once
    # Next is clicked.
    if factor not in FACTOR_CONTROL or not _click_factor(page, factor):
        _capture(page, args, "factor-click-failed")
        log.error("could not select the 2FA method '%s' on the page. "
                  "Retry with vnc-login. (DOM captured with --debug.)", factor)
        return 1
    _capture(page, args, "after-factor")

    _next_if_unsent(page, watch)
    _capture(page, args, "after-next")

    if factor == auth_dialog.FACTOR_INAPP:
        # The push is out once the invocation fired. Without that signal the
        # click may not have registered, or Chase sent the push by a call the
        # watcher does not know: the phone tells, so say so and wait.
        if not wait_for(lambda: watch.invoked or watch.ok
                        or watch.invocation_status is not None, page, 20):
            _capture(page, args, "push-not-seen")
            log.warning("no sign that Chase sent the notification. If it is "
                        "on your phone, approve it. If not, stop with Ctrl-C "
                        "and retry with vnc-login. (DOM captured with "
                        "--debug.)")
        elif not (watch.invoked or watch.ok):
            _capture(page, args, "push-refused")
            log.error("Chase refused to send the push (HTTP %s), so no "
                      "notification will arrive. Retry with vnc-login to see "
                      "Chase's own message.", watch.invocation_status)
            return 1
        log.info("approve the sign-in in the Chase app — it continues "
                 "automatically once approved.")
        # Auto-detect the approval (Chase's JS completes the sign-in on its
        # own). The pinned camoufox can drop the completion events across that
        # navigation, so if it isn't confirmed within a short window, fall back
        # to a keypress — by then the page has settled and the shared wait
        # below sees it — rather than sit out the full MFA timeout.
        if not wait_for(lambda: _session_authed(page, watch),
                        page, PUSH_AUTODETECT_S):
            log.info("if you've approved the notification, press Enter to "
                     "continue…")
            with contextlib.suppress(EOFError):
                input()
    else:
        # SMS / voice: a "which number?" step follows when more than one is on
        # file. Picking one, then Next, sends the code (`_select_phone`). With
        # a code out already, an answer would change nothing.
        if len(menu.phones) > 1 and not watch.invoked:
            phone = auth_dialog.choose_phone(menu)
            last4 = "".join(ch for ch in phone.label if ch.isdigit())[-4:]
            if not _select_phone(page, last4, watch):
                log.warning("couldn't match the phone option on the page; "
                            "the code may go to Chase's default number.")
            _capture(page, args, "after-phone")
        # The code is sent (invocation fired) before the field renders; wait
        # for that signal or the field itself.
        if not wait_for(lambda: watch.invoked
                        or watch.invocation_status is not None
                        or _locate(page, OTP_INPUT_SELECTOR) is not None,
                        page, 30):
            _capture(page, args, "code-not-sent")
            log.error("no code was sent — the method/number control didn't "
                      "register. Retry with vnc-login. (DOM captured with "
                      "--debug.)")
            return 1
        if watch.invocation_status is not None and not watch.invoked:
            _capture(page, args, "code-refused")
            log.error("Chase refused to send the code (HTTP %s). Retry with "
                      "vnc-login to see Chase's own message.",
                      watch.invocation_status)
            return 1
        _capture(page, args, "before-otp")
        code = auth_dialog.read_otp()
        if not _enter_otp(page, code):
            _capture(page, args, "otp-field-not-found")
            log.error("could not find the code field to enter the OTP. "
                      "Retry with vnc-login. (DOM captured with --debug.)")
            return 1

    if not wait_for(lambda: _session_authed(page, watch),
                    page, args.mfa_timeout):
        _capture(page, args, "after-2fa-not-authenticated")
        log.error("2FA submitted but no authenticated session appeared. "
                  "Retry with vnc-login. (DOM captured with --debug.)")
        return 1
    return 0


def _select_phone(page, last4: str, watch: _AuthWatch) -> bool:
    """Pick the phone whose masked number ends in `last4` from the "which
    number?" MDS list, then advance. The rendered row (role=link) carries the
    number; the light-DOM `label` attribute backs the selector fallback. A
    click that raised counts as made (mdsui `once`). An empty `last4` would
    match any row, so nothing is clicked for it."""
    if not last4:
        return False
    if not (_click_role(page, "link", last4, once=True)
            or _deep_click_text(page, last4, exact=False, once=True)
            or _activate(page, f"mds-list-item[label*='{last4}']", once=True)):
        return False
    _next_if_unsent(page, watch)
    return True


def run_login_and_scrape(args: argparse.Namespace) -> int:
    username, password, _ = kit_explore.load_credentials(
        args.env_file, (USER_ENV,), (PASS_ENV,), no_prefill=False,
        host="chase.com", log=log)

    since, until = cli.resolve_standard(args, verb="download", log=log)
    # Before the browser starts: a folder that cannot be written would
    # otherwise fail the run after its 2FA.
    if args.bronze_dir is not None:
        bronze.ensure_writable_dir(args.bronze_dir)

    with launch.persistent_camoufox(args.profile_dir) as (ctx, page):
        watch = _AuthWatch().attach(ctx)
        page.goto(START_URL, wait_until="domcontentloaded", timeout=45_000)
        ready = bool(username and password)
        filled = ready and _prefill(page, username, password)
        if filled:
            log.info("sign-in form pre-filled")
        _capture(page, args, "signin")

        if args.cli_mfa:
            if not filled:
                # A blank or half-filled submit counts as a failed sign-in.
                log.error("%s; the form is not submitted. Retry with "
                          "vnc-login. (DOM captured with --debug.)",
                          "the sign-in form did not pre-fill" if ready
                          else "no credentials to pre-fill")
                return 1
            if not _submit_signin(page):
                _capture(page, args, "signin-submit-failed")
                log.error("could not submit the sign-in form (%s). Retry, "
                          "or use vnc-login; --debug captures the DOM.",
                          _page_shape(page))
                return 1
            log.info("submitted — driving 2FA from the terminal "
                     "(use vnc-login if a prompt can't find its control)")
            try:
                rc = _cli_two_factor(page, watch, args)
            except auth_dialog.ChallengeError as exc:
                log.error("2FA dialog ended: %s. Retry with vnc-login.", exc)
                return 1
            if rc != 0:
                return rc
        else:
            log.info("Complete Sign In + 2FA in the browser over VNC "
                     "(waiting up to %ds). Any factor works.", args.mfa_timeout)
            if not wait_for(lambda: _session_authed(page, watch),
                            page, args.mfa_timeout):
                log.error("timed out waiting for an authenticated session")
                return 1
        log.info("authenticated — starting scrape")

        if args.bronze_dir is None:
            log.info("no --bronze-dir: login only, nothing to scrape")
            return 0
        import download
        summary = download.walk(
            page, args.bronze_dir, since=since, until=until,
            documents=not args.no_documents, dry_run=args.dry_run,
            debug=args.debug)
        log.info("scrape done: %s", summary)
    return cli.EXIT_SHORT if summary["short"] else cli.EXIT_OK


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose or args.debug)
    if args.check:
        return run_check(args.profile_dir)
    return run_login_and_scrape(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
