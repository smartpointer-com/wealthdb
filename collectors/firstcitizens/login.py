#!/usr/bin/env python3
"""First Citizens login driver — the interactive `login` verb, and the
shared authenticate() the unattended `download` reuses.

The login is a Q2 single-page app. The homepage carries the sign-in form in
a modal (opened by a "Log In" button); submitting it navigates into the SPA
(`uux.aspx#/login`), which makes the Akamai-sensor-bearing
`preLogonUser`/`logonUser` calls (DESIGN.md §3) and then either lands
signed-in or presents a Secure Access Code (2FA) challenge:

* **Trusted device** — the SPA routes straight to `#/landingPage`
  (`logonUser` 200, no 2FA). `download` relies on this: a persisted Camoufox
  profile skips 2FA on later runs.
* **Untrusted device** — the SPA routes to `#/login/mfa/*` (a Secure Access
  Code by text or call). `login` drives those Q2/Stencil screens **from the
  terminal** (`auth_dialog.py` picks the delivery method, reads the code on
  stdin), then registers the device so future runs land on the trusted
  path; `vnc-login` completes the same 2FA by hand as a fallback.
  `download`, which has no terminal, raises `NeedsLogin` here.

Authentication is detected from the **live SPA route**, never a bare URL and
never a single response event: the pinned Camoufox can drop `.on()` events
across navigations, so the signal is `page.url` reaching `#/landingPage`
(authed) or `#/login/mfa/*` (2FA), polled. A `GET accounts` probe backs it
up only *off* the login flow — never mid-login, where it would poison the
challenge session (DESIGN.md §4.2).

Read-only (AGENTS.md): the browser only ever touches the sign-in form and
the access-code challenge; the deposit-account data is fetched over REST by
download.py. Never a money-movement, card, or settings surface.
"""
from __future__ import annotations

import argparse
import contextlib
import logging
import sys
import time
from pathlib import Path

from collectorkit import cli, debugcap, launch, loginform, session
from collectorkit import explore as kit_explore
from collectorkit.launch import page_url, pump, wait_for

import auth_dialog
import q2client
# Reuse explore's validated, frame-aware, origin-gated login pre-fill rather
# than a second copy — same collector, same selectors, same secrets paths.
from explore import (DEFAULT_ENV_FILE, DEFAULT_PROFILE_DIR, PASS_ENV, USER_ENV,
                     _maybe_prefill_login)

log = logging.getLogger("firstcitizens.login")

DEFAULT_STATE_PATH = Path("/secrets/firstcitizens-state.json")

# The three ways a 2FA challenge is answered (DESIGN.md §4.2):
TWOFACTOR_CLI = "cli"     # drive the Q2 MFA screens, code read from the terminal
TWOFACTOR_VNC = "vnc"     # human completes the Secure Access Code over VNC
TWOFACTOR_NONE = "none"   # unattended download: a challenge is a hard error

# How long to wait for the SPA to reach a login outcome (authed or MFA)
# after the form is submitted.
OUTCOME_TIMEOUT_S = 120

# How long `login` waits for a 2FA challenge to complete (root AGENTS.md §9).
MFA_TIMEOUT_S = 300


class NeedsLogin(RuntimeError):
    """Raised by authenticate(two_factor='none') when the device is no longer
    trusted and a 2FA challenge appeared — `download` cannot answer it, so it
    surfaces this as a pointer to `login`."""


# --- browser plumbing -----------------------------------------------------

@contextlib.contextmanager
def camoufox(profile_dir: Path, fresh: bool = False):
    """Open a persistent Camoufox context on the profile dir (headed under
    the entrypoint's Xvfb; the container exposes VNC only for vnc-login). The
    persistent profile is what carries the device-trust across runs
    (DESIGN.md §3). `fresh` wipes it first, so the next logon is treated as an
    unrecognized device and the full Secure Access Code (2FA) challenge fires.
    Yields (context, page)."""
    kit_explore.prepare_profile(
        profile_dir, fresh=fresh, log=log,
        note="the next login hits the full 2FA challenge (untrusted device)")
    with launch.persistent_camoufox(profile_dir) as (context, page):
        yield context, page


class _LogonWatch:
    """Capture the `logonUser` response (status + parsed body) as the SPA
    fires it. It is a secondary signal for a sign-in that succeeds or asks
    for a code: the pinned Camoufox can drop the event, so the SPA route and
    a REST probe come first. It is the only signal for a refusal."""

    def __init__(self):
        self.status: int | None = None
        self.body: dict | None = None

    def attach(self, context):
        context.on("response", self._on_response)
        return self

    def _on_response(self, resp):
        try:
            if resp.url.rstrip("/").endswith("/logonUser"):
                if resp.request.method.upper() == "OPTIONS":
                    # A CORS preflight to the same URL, answering 200 with an
                    # empty body — and classify_logon reads a 200 carrying no
                    # targets as AUTHENTICATED, so taking one for the outcome
                    # would declare a sign-in that never happened. The Q2 app
                    # is same-origin and sends none; the guard costs nothing,
                    # and a cross-origin sign-in (amex) does send one.
                    return
                self.status = resp.status
                with contextlib.suppress(Exception):
                    body = resp.json()
                    if isinstance(body, dict):
                        self.body = body
        except Exception:            # pragma: no cover — defensive
            pass

    def outcome(self) -> q2client.LogonOutcome | None:
        if self.status is None:
            return None
        return q2client.classify_logon(self.status, self.body or {})

    def refusal(self) -> str:
        """The refusal as a log line names it: the HTTP status, and the
        bank's own message when the body carries one."""
        text = _bank_message(self.body)
        return (f"HTTP {self.status}: {text}" if text
                else f"HTTP {self.status}")


# The members a refused logonUser body may carry the bank's message under.
_MESSAGE_KEYS = ("message", "errorMessage", "error_description")


def _bank_message(body) -> str | None:
    """The bank's own error text in a logonUser body, verbatim, or None.
    Read from the body itself, the `data` object Q2 wraps it in, or the
    first entry of an `errors` list."""
    if not isinstance(body, dict):
        return None
    errors = body.get("errors")
    places = [body, body.get("data")]
    if isinstance(errors, list) and errors:
        places.append(errors[0])
    for place in places:
        if not isinstance(place, dict):
            continue
        for key in _MESSAGE_KEYS:
            value = place.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


# --- login-form driving ---------------------------------------------------

def _reveal_login_form(page) -> None:
    """Open the homepage login modal (the form is behind a "Log In" button).
    Best-effort: if the modal trigger isn't present (already on the SPA, or a
    layout change), the prefill poll below still finds the fields once
    visible."""
    with contextlib.suppress(Exception):
        trigger = page.locator(q2client.SEL_LOGIN_TRIGGER).first
        if trigger.count():
            trigger.click(timeout=5000)


def _prefill(page, username: str, password: str) -> bool:
    """Poll explore's frame-aware prefill until both fields of the modal
    form are filled and read back (it mounts / becomes visible after the
    reveal click). False when one does not appear or does not hold its
    value.

    The fill's True speaks for any one field, so each field gets a call of
    its own, with the other marked done. `overwrite=True` writes over
    whatever a field already shows, so a True means the env file's value."""
    missing = [(id(page), "user"), (id(page), "pwd")]
    both = frozenset(missing)
    for _ in range(12):
        for field in list(missing):
            done = set(both - {field})
            held = _maybe_prefill_login(page, username, password, done,
                                        overwrite=True)
            if held:
                missing.remove(field)
            elif field in done:
                return False        # typed, and the field did not hold it
        if not missing:
            return True
        pump(page, 1000)
    return False


def _submit(page) -> bool:
    """Submit the login form once: the digital-banking submit button, or
    Enter in the password field when the page shows no button
    (loginform.submit_once). The SPA then makes the sensor-bearing
    preLogonUser / logonUser calls."""
    return loginform.submit_once(
        [(page.locator(q2client.SEL_SUBMIT).first, "click"),
         (page.locator(q2client.SEL_PASSWORD).first, "enter")],
        what="the sign-in form") is not None


# --- REST over the browser context ---------------------------------------

def q2_headers(context) -> dict:
    """The `q2token` header the authenticated mobilews calls require, read
    from the session cookie of the same name (DESIGN.md §3). Accept-only if
    the cookie isn't set yet."""
    with contextlib.suppress(Exception):
        for c in context.cookies():
            if c.get("name") == q2client.Q2TOKEN and c.get("value"):
                return {q2client.Q2TOKEN: c["value"], "Accept": "application/json"}
    return {"Accept": "application/json"}


def q2_get_json(context, url: str) -> tuple[int, dict | None]:
    """GET `url` over the browser context (shares cookies) with the q2token
    header; return (status, parsed-json-or-None)."""
    resp = context.request.get(url, headers=q2_headers(context))
    return _resp_json(resp)


def _resp_json(resp) -> tuple[int, dict | None]:
    body = None
    with contextlib.suppress(Exception):
        parsed = resp.json()
        if isinstance(parsed, dict):
            body = parsed
    return resp.status, body


def _probe_authenticated(context) -> bool:
    """A REST auth probe that does not depend on any browser event: a
    `GET accounts` returns 200 with a data array only once the session is
    signed in (pre-auth it 401s / redirects)."""
    with contextlib.suppress(Exception):
        status, body = q2_get_json(context, q2client.accounts_url())
        return status == 200 and isinstance((body or {}).get("data"), list)
    return False


def _authed_cheap(page, watch: _LogonWatch) -> bool:
    """The event-free, no-network half of the signed-in signal: a captured
    logonUser said authenticated, or the SPA route reached the landing page.
    Checked every poll tick (the REST probe is throttled separately)."""
    o = watch.outcome()
    if o is not None and o.authenticated:
        return True
    return q2client.is_authed_url(page_url(page))


def _session_probe(context, page):
    """The REST probe as a wait loop's predicate: at most one call per
    PROBE_INTERVAL_S, and none on a `/login*` route. Fired there it poisons
    the challenge session server-side: the Secure Access Code click still
    sends, but the SPA never advances (DESIGN.md §4.2)."""
    last = float("-inf")

    def probe() -> bool:
        nonlocal last
        now = time.monotonic()
        if now - last < PROBE_INTERVAL_S or "/login" in page_url(page):
            return False
        last = now
        return _probe_authenticated(context)
    return probe


def _is_mfa(page, watch: _LogonWatch) -> bool:
    """2FA-challenge signal: the SPA reached a /login/mfa route, OR a captured
    logonUser said a challenge is required."""
    o = watch.outcome()
    if o is not None and o.needs_2fa:
        return True
    return q2client.is_mfa_url(page_url(page))


# --- terminal 2FA: drive the Q2 Secure Access Code screens ----------------

def _click_q2btn(loc) -> bool:
    """Click a Q2/Stencil `q2-btn` with one gesture, on its **inner
    `<button>`** (the reliable clickable element) reached through the open
    shadow root — the standard way to drive a Stencil button. The host gets
    the click only when it renders no inner button.

    The site's cookie-consent banner covers the bottom of the viewport, and
    Playwright refuses a click on a covered element. A trial click runs that
    check without clicking. A covered inner button fails it and gets the
    click event dispatched instead, so the banner is never answered.

    A gesture that raised may still have gone out, since a navigation can
    detach the button under it. A second one would send a second code or
    submit the code again, so the raise is logged and the gesture counts as
    made. Returns False only when no button was there to click."""
    try:
        inner = loc.locator("button").first
        target = inner if inner.count() else None
    except Exception:
        target = None
    if target is not None:
        try:
            target.click(timeout=5000, trial=True)
            gesture = "click"
        except Exception:
            gesture = "dispatched click"
    else:
        try:
            if not loc.count():
                return False
        except Exception:
            return False
        target, gesture = loc, "click"
    try:
        if gesture == "click":
            target.click(timeout=5000)
        else:
            target.dispatch_event("click")
    except Exception as exc:
        log.warning("the %s on a Q2 button raised and may have gone out "
                    "(%s). Not clicking again.", gesture,
                    debugcap.safe_error(exc))
    return True


def _read_mfa_targets(page) -> tuple:
    """Read the delivery targets from the on-screen `btnTacTarget` buttons —
    the ground truth on the targets screen, robust to a dropped `logonUser`
    response event (the pinned Camoufox drops `.on()` events). Each target's
    `value` is its button index; `display` is the button's own (last-4-bearing)
    label; `kind` is sms/voice from the "Text:"/"Call:" prefix."""
    targets = []
    with contextlib.suppress(Exception):
        btns = page.locator(q2client.SEL_MFA_TARGET)
        for i in range(btns.count()):
            with contextlib.suppress(Exception):
                text = " ".join(btns.nth(i).inner_text().split())
                low = text.lower()
                kind = ("sms" if low.startswith("text")
                        else "voice" if low.startswith("call") else "other")
                targets.append(q2client.AccessCodeTarget(
                    value=str(i), display=text, kind=kind))
    return tuple(targets)


def _click_mfa_target(page, target) -> bool:
    """Click the chosen delivery button (`btnTacTarget`) by its DOM index
    (the target's `value`, set by _read_mfa_targets). Clicks the inner
    `<button>` (Stencil), which sends the code and advances to the
    code-entry screen. False, with no click, when the page no longer shows
    a button at that index: any other button is a destination nobody
    picked."""
    btns = page.locator(q2client.SEL_MFA_TARGET)
    with contextlib.suppress(Exception):
        if target.value.isdigit() and int(target.value) < btns.count():
            return _click_q2btn(btns.nth(int(target.value)))
    return False


def _enter_mfa_code(page, code: str) -> bool:
    """Type the Secure Access Code into `#tacEntry` (its inner `<input>`) and
    click Submit. Returns True once both happen. A code that does not read
    back from the field is not submitted: a doubled or partial code would
    use up the attempt."""
    field = None
    for sel in (f"{q2client.SEL_MFA_CODE} input", q2client.SEL_MFA_CODE):
        loc = page.locator(sel).first
        with contextlib.suppress(Exception):
            if loc.count():
                field = loc
                break
    if field is None:
        return False
    try:
        field.click(timeout=4000)
        field.fill("")
        field.fill(code)
        if field.input_value() != code:            # Stencil rejected a bulk fill
            field.fill("")
            page.keyboard.type(code, delay=30)
            if field.input_value() != code:
                field.fill("")
                log.debug("the code did not read back from the field")
                return False
    except Exception as exc:
        # safe_error, never %r: a Playwright Call log can reproduce the
        # typed code.
        log.debug("code entry failed: %s", debugcap.safe_error(exc))
        return False
    return _click_q2btn(page.locator(q2client.SEL_MFA_SUBMIT).first)


def _register_device(page, args) -> bool:
    """Click "Register Device" so this device is trusted on future runs.
    A miss still leaves an authenticated session, so the login goes on; but
    it warns, with the page's route and a --debug capture, because the next
    unattended run then meets the 2FA challenge again."""
    wait_for(lambda: q2client.URL_MARK_MFA_REGISTER in page_url(page)
             or page.locator(q2client.SEL_MFA_REGISTER).count(), page, 20)
    with contextlib.suppress(Exception):
        reg = page.locator(q2client.SEL_MFA_REGISTER).first
        if reg.count() and _click_q2btn(reg):
            log.info("registered this device for future unattended runs")
            return True
    _capture(page, args, "mfa-register-missing")
    route = page_url(page).partition("#")[2] or "(no route)"
    log.warning("no Register Device step to click (page at %s): this device "
                "stays unregistered, so the next download meets the 2FA "
                "challenge again. (DOM captured with --debug.)", route)
    return False


def _drive_mfa_cli(page, args) -> bool:
    """Drive the Q2 Secure Access Code screens from the terminal: pick the
    delivery method (read from the on-screen buttons), send the code, read it
    from stdin, submit it, and register the device. Selectors are pinned from
    the explore capture (DESIGN.md §3). Returns True once the code is
    submitted; the caller confirms the authenticated session."""
    # Wait for the delivery screen, then read the targets from the buttons
    # themselves (not the possibly-dropped logonUser response event).
    if not wait_for(lambda: page.locator(q2client.SEL_MFA_TARGET).count() > 0
                    or q2client.URL_MARK_MFA_ENTER in page_url(page), page, 30):
        _capture(page, args, "mfa-no-targets")
        log.error("the 2FA delivery screen did not appear. Retry with "
                  "vnc-login. (DOM captured with --debug.)")
        return False
    _capture(page, args, "mfa-targets")
    targets = _read_mfa_targets(page)
    picked = None
    if targets:
        target = auth_dialog.choose_target(targets)
        if not _click_mfa_target(page, target):
            _capture(page, args, "mfa-target-failed")
            log.error("could not select the 2FA delivery method on the page. "
                      "Retry with vnc-login. (DOM captured with --debug.)")
            return False
        # The kind, never `display`: that label carries the masked phone
        # number, and this line lands in a run log.
        picked = target.kind
    # else: a single target auto-sends and jumps straight to code entry.
    if not wait_for(lambda: q2client.URL_MARK_MFA_ENTER in page_url(page)
                    or page.locator(f"{q2client.SEL_MFA_CODE} input").count(),
                    page, 30):
        _capture(page, args, "mfa-no-code-field")
        log.error("the code-entry screen did not appear. Retry with "
                  "vnc-login. (DOM captured with --debug.)")
        return False
    if picked:
        log.info("access code sent via %s", picked)
    _capture(page, args, "mfa-entercode")
    code = auth_dialog.read_otp()
    if not _enter_mfa_code(page, code):
        _capture(page, args, "mfa-code-entry-failed")
        log.error("could not enter the Secure Access Code. Retry with "
                  "vnc-login. (DOM captured with --debug.)")
        return False
    _register_device(page, args)
    _capture(page, args, "mfa-submitted")
    return True


# --- the shared authenticate() -------------------------------------------

# How often the REST auth probe may fire while waiting for the outcome.
PROBE_INTERVAL_S = 3
# The logonUser statuses that refuse the credentials.
REFUSED_STATUSES = (401, 403)


def _await_outcome(context, page, watch: _LogonWatch, *,
                   stop_on_refusal: bool = True,
                   timeout_s: float | None = None) -> str | None:
    """Poll a submitted login until it reaches an outcome: "authed", "mfa",
    "refused" as soon as logonUser refuses the credentials, or None when
    none appears within `timeout_s` (OUTCOME_TIMEOUT_S when not given).

    Without `stop_on_refusal` a refusal is no outcome: a person signing in
    by hand corrects the entry in the bank's form and submits again, so the
    poll waits for the next answer.

    The SPA route is the signal (free, event-safe). A REST `GET /accounts`
    probe backs it up ONLY once off the login flow: firing that probe while
    still on a `/login*` route poisons the challenge session server-side, so
    the later Secure-Access-Code click sends but the SPA never advances. So
    the probe is gated on having left `/login`."""
    probe = _session_probe(context, page)
    deadline = time.monotonic() + (OUTCOME_TIMEOUT_S if timeout_s is None
                                   else timeout_s)
    while time.monotonic() < deadline:
        if _authed_cheap(page, watch):
            return "authed"
        if _is_mfa(page, watch):
            return "mfa"
        if stop_on_refusal and watch.status in REFUSED_STATUSES:
            return "refused"
        if probe():
            return "authed"
        pump(page)
    return None


def authenticate(context, page, watch: _LogonWatch, *, two_factor: str,
                 args, prefilled: bool) -> bool:
    """Take a submitted login to an authenticated session.

    Reveal + prefill + submit are the caller's job (drive_to_auth); this polls
    the SPA route (with a REST probe only once off the login flow — never
    mid-login, §4.2) for the outcome and finishes it (DESIGN.md §4.2):

    * trusted device (lands signed-in) → return True, regardless of mode;
    * 2FA challenge + `cli` → drive the Q2 Secure Access Code screens,
      reading the code from the terminal, then confirm;
    * 2FA challenge + `vnc` → wait for the human to complete the Secure
      Access Code in the browser, then confirm;
    * 2FA challenge + `none` → raise NeedsLogin (download's case);
    * credentials refused, or no outcome within the window → return False.

    A form `prefilled` from the env file stops at the first refusal, which
    names the env file. One a person fills in by hand keeps the wait, so
    the entry can be corrected in the bank's form, and that wait is
    `--mfa-timeout`: the person has to reach the VNC display and type.
    """
    # Only `login` takes --mfa-timeout, and only its vnc-login fills in the
    # form by hand or waits on a challenge: `download` and `--check` end at
    # an unfilled form, and download's TWOFACTOR_NONE at a challenge.
    wait_s = OUTCOME_TIMEOUT_S if prefilled else args.mfa_timeout
    state = _await_outcome(context, page, watch, stop_on_refusal=prefilled,
                           timeout_s=wait_s)
    if state == "refused":
        log.error("the bank refused the sign-in (%s). Check %s and %s in "
                  "the env file.", watch.refusal(), USER_ENV, PASS_ENV)
        return False
    if state is None and watch.status in REFUSED_STATUSES:
        log.error("the bank refused the sign-in (%s), and no sign-in "
                  "succeeded within %ds.", watch.refusal(), wait_s)
        return False
    if state is None:
        log.error("no login outcome after submit (neither signed in nor a "
                  "2FA challenge within %ds). Retry with --debug for a DOM "
                  "capture, or vnc-login.", wait_s)
        return False

    if state == "authed":
        log.info("authenticated")
        return True

    # state == "mfa"
    if two_factor == TWOFACTOR_NONE:
        raise NeedsLogin(
            "device trust has expired — the login hit a Secure Access Code "
            "challenge. Run `login` to re-register this device.")
    mfa_timeout = args.mfa_timeout

    if two_factor == TWOFACTOR_CLI:
        try:
            if not _drive_mfa_cli(page, args):
                return False
        except auth_dialog.ChallengeError as exc:
            log.error("2FA dialog ended: %s — retry with vnc-login.", exc)
            return False
    else:   # TWOFACTOR_VNC
        log.info("Secure Access Code required — complete the 2FA in the "
                 "browser over VNC (up to %ds). It registers this device for "
                 "next time.", mfa_timeout)

    # The person may still be on `#/login/mfa/*`, so the probe keeps its
    # route gate here too.
    probe = _session_probe(context, page)
    if not wait_for(lambda: _authed_cheap(page, watch) or probe(), page,
                    mfa_timeout):
        log.error("2FA submitted but no authenticated session appeared")
        return False
    log.info("2FA complete — session authenticated")
    return True


# --- verbs ----------------------------------------------------------------

# How a submitted sign-in form was filled in: from the env file, or by a
# person at the VNC display.
PREFILLED = "prefilled"
BY_HAND = "by-hand"


def _capture(page, args, name: str) -> None:
    """DOM + screenshot to --screenshot-dir, only under --debug (for pinning
    drifted selectors). The credentials are masked out of the markup on the
    way, alongside the password-input blanking every capture gets."""
    if not getattr(args, "debug", False):
        return
    with contextlib.suppress(Exception):
        debugcap.capture_page(page, args.screenshot_dir, name, log=log,
                              redact=debugcap.env_redactor(USER_ENV, PASS_ENV))


def _reveal_prefill_submit(page, args, *, by_hand: bool = False) -> str | None:
    """Front half of every login: open the modal, prefill, submit. Returns
    PREFILLED once the form is submitted (a _LogonWatch is attached first so
    the SPA's logonUser is captured).

    A form that is not pre-filled (no credentials, or the fields never
    appeared) is never submitted: a blank or half-filled submit counts as a
    failed sign-in. With `by_hand` (vnc-login) Sign In is left to the person
    at the VNC display and BY_HAND is returned, so the outcome poll waits
    for it; otherwise the login ends here with None."""
    username, password, ready = kit_explore.load_credentials(
        args.env_file, (USER_ENV,), (PASS_ENV,), no_prefill=False,
        host="firstcitizens.com", log=log)
    page.goto(q2client.START_URL, wait_until="domcontentloaded", timeout=45_000)
    _reveal_login_form(page)
    filled = ready and _prefill(page, username, password)
    _capture(page, args, "signin")
    if not filled:
        reason = ("the sign-in form did not pre-fill" if ready
                  else "no credentials to pre-fill")
        if by_hand:
            log.info("%s — Sign In by hand over VNC (up to %ds)", reason,
                     args.mfa_timeout)
            return BY_HAND
        log.error("%s; the form is not submitted blank. Retry with "
                  "vnc-login. (DOM captured with --debug.)", reason)
        return None
    log.info("login form pre-filled")
    if not _submit(page):
        _capture(page, args, "submit-failed")
        log.error("could not submit the login form. Retry with vnc-login. "
                  "(DOM captured with --debug.)")
        return None
    log.info("submitted — waiting for the login outcome")
    return PREFILLED


def drive_to_auth(context, page, args, *, two_factor: str) -> bool:
    """Reveal + prefill + submit + authenticate. Returns True on an
    authenticated session. Raises NeedsLogin when an unattended run
    (`two_factor=none`) meets a 2FA challenge (download's case)."""
    watch = _LogonWatch().attach(context)
    filled = _reveal_prefill_submit(page, args,
                                    by_hand=two_factor == TWOFACTOR_VNC)
    if filled is None:
        return False
    ok = authenticate(context, page, watch, two_factor=two_factor, args=args,
                      prefilled=filled == PREFILLED)
    _capture(page, args, "post-auth" if ok else "auth-failed")
    return ok


def run_login(args: argparse.Namespace) -> int:
    """Interactive login: register the device (driving the Secure Access Code
    2FA from the terminal when the device isn't trusted, or by hand over VNC
    with --no-cli-mfa), leaving device-trust in the persistent profile for
    unattended `download` runs."""
    two_factor = TWOFACTOR_VNC if not args.cli_mfa else TWOFACTOR_CLI
    with camoufox(args.profile_dir, fresh=args.fresh) as (context, page):
        ok = drive_to_auth(context, page, args, two_factor=two_factor)
        if not ok:
            return 1
        session.save_state(args.state_path, {
            "saved_at": session.iso_now(),
            "source": "firstcitizens",
            "last_login": "ok",
        })
        log.info("login complete; state recorded at %s", args.state_path)
        return 0


def run_check(args: argparse.Namespace) -> int:
    """Probe whether the trusted-device logon still skips 2FA — submit the
    form and read the SPA outcome. No Secure Access Code is ever sent, so this
    fires no MFA (root AGENTS.md §2). Exit 0 = trusted (signed in); 1 = the
    logon asks for 2FA, or logonUser refuses the credentials (401 or 403);
    3 = no verdict: the browser did not start, the form was not submitted,
    or no outcome came within OUTCOME_TIMEOUT_S."""
    try:
        with camoufox(args.profile_dir) as (context, page):
            watch = _LogonWatch().attach(context)
            if _reveal_prefill_submit(page, args) is None:
                log.warning("no verdict: the sign-in form was not submitted")
                return cli.EXIT_NO_VERDICT
            state = _await_outcome(context, page, watch)
            if state == "authed":
                log.info("device TRUSTED — logon skipped 2FA")
                return cli.EXIT_OK
            if state == "mfa":
                log.info("device trust EXPIRED — logon now requires 2FA "
                         "(run login)")
                return cli.EXIT_FAILED
            if state == "refused":
                log.info("logon REFUSED (%s): check %s and %s in the env "
                         "file", watch.refusal(), USER_ENV, PASS_ENV)
                return cli.EXIT_FAILED
            log.warning("no verdict: no logon outcome within %ds (no "
                        "network, or the site is down?)", OUTCOME_TIMEOUT_S)
            return cli.EXIT_NO_VERDICT
    except Exception as exc:
        log.error("no verdict: the check could not run (%s)",
                  debugcap.safe_error(exc))
        return cli.EXIT_NO_VERDICT


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip().splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--profile-dir", type=Path, default=DEFAULT_PROFILE_DIR,
                   help="Persistent Camoufox profile dir (holds the "
                        "device-trust). Default: %(default)s.")
    p.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE,
                   help="Bash-sourced env file with FIRSTCITIZENS_USERNAME / "
                        "FIRSTCITIZENS_PASSWORD. Default: %(default)s.")
    p.add_argument("--state-path", type=Path, default=DEFAULT_STATE_PATH,
                   help="Where the login-success marker is written (0600). "
                        "Default: %(default)s.")
    p.add_argument("--check", action="store_true",
                   help="Probe whether the trusted-device logon still skips "
                        "2FA: exit 0 trusted, 1 2FA required or credentials "
                        "refused, 3 no verdict. Sends no code, fires no MFA.")
    p.add_argument("--fresh", action="store_true",
                   help="Wipe the persistent Camoufox profile before "
                        "launching, so the login is treated as an "
                        "unrecognized device and the full Secure Access Code "
                        "(2FA) challenge fires — the untrusted-device flow. "
                        "Pair with vnc-login to complete that 2FA by hand. "
                        "Not allowed with --check (a probe never wipes "
                        "trust).")
    p.add_argument("--cli-mfa", dest="cli_mfa", action="store_true",
                   default=True,
                   help="Default. Drive 2FA from the terminal: on an "
                        "untrusted device it picks the delivery method and "
                        "reads the Secure Access Code from stdin (needs a "
                        "TTY). Trusted devices skip 2FA entirely.")
    p.add_argument("--no-cli-mfa", dest="cli_mfa", action="store_false",
                   help="Complete the 2FA by hand over VNC (and Sign In "
                        "too when the form is not pre-filled); the vnc-login "
                        "fallback.")
    p.add_argument("--mfa-timeout", type=int, default=MFA_TIMEOUT_S,
                   help="Seconds to wait for 2FA to complete. "
                        "Default: %(default)s.")
    p.add_argument("--debug", action="store_true",
                   help="Capture login DOM/screenshots into --screenshot-dir.")
    p.add_argument("--screenshot-dir", type=Path, default=Path("/debug"),
                   help="Where login diagnostics land (outside bronze). "
                        "Default: %(default)s.")
    cli.add_common_args(p)
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose or args.debug)
    if args.check:
        if args.fresh:
            log.error("--fresh cannot be combined with --check "
                      "(a read-only probe never wipes device trust).")
            return cli.EXIT_USAGE
        return run_check(args)
    return run_login(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
