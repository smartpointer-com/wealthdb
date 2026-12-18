#!/usr/bin/env python3
"""George sign-in + fetch: the one-shot behind `download` and `vnc-login`.

It also holds the shared authenticate() and the REST helper download.py
reads through.

A sign-in only serves a fetch, and how long its session lasts is open
(DESIGN.md §F, §H), so `login` folds into `download`. A run reuses a live
session or signs in with one push. The sign-in and the fetch run in **one
browser lifetime**, and this script backs both verbs.

The sign-in (DESIGN.md §A-§B) is an OAuth implicit grant on
`login.sparkasse.at`:

1. George redirects to the sign-in page, which asks for the user name only.
   login.py fills it from the env file, reads it back, and submits.
2. The push fires at once. The wait screen shows a 4-character comparison
   code, which is read from the DOM and printed to the terminal. The page
   polls for the approval on its own.
3. On approval the page redirects to George with the bearer in the URL
   fragment (`#access_token=…`).

The bearer is taken from two independent places: the page URL, polled, and
the `Authorization` header of the SPA's first data calls, harvested from
request events. Either one is only a candidate. **The sign-in counts as done
only when the candidate makes a read succeed** (`GET …/accounts`), never on
a URL or route. A candidate the API refuses (401 or 403) is dropped for
good; one the probe could not check is probed again a few seconds later.
No data endpoint is called before a candidate exists, and one exists only
after the approval, so nothing touches the data API while the push is
pending.

A page that already shows a push wait screen (the comparison code, or a
read-only user field) is never filled or submitted, so a push still
pending never gets a second one beside it.

Modes:
  --check   open the profile and probe for a live session; exit 0 (alive) /
            1 (the sign-in form shows) / 3 (no verdict). Never fills or
            submits the form, so fires no push.
  default   sign in from the terminal (push approved on the phone), then
            fetch via download.walk() into --bronze-dir.
  --no-cli-mfa  the vnc-login fallback: the whole sign-in is done by hand
            over VNC, then the same fetch runs.

Read-only (AGENTS.md): the browser only completes the sign-in. The data is
read over REST. Never a money-movement, card, or settings surface.
"""
from __future__ import annotations

import argparse
import contextlib
import logging
import os
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from collectorkit import bronze, cli, debugcap, envfile, launch, loginform
from collectorkit.launch import page_url, pump, wait_for

import george_client as george
from explore import DEFAULT_ENV_FILE, DEFAULT_PROFILE_DIR, USER_ENV

log = logging.getLogger("erstebank_at.login")

# How long to wait for the sign-in form to render, and for the wait screen
# once the form is submitted. The push wait is the fleet's five minutes
# (root AGENTS.md §9); the wait screen shows no shorter deadline (§B).
FORM_TIMEOUT_S = 90
CHALLENGE_SCREEN_TIMEOUT_S = 30
MFA_TIMEOUT_S = 300
# Back on George without a bearer for this long, the page is reloaded once
# so the SPA's data calls (and their headers) run again.
NO_TOKEN_RELOAD_S = 15
# A candidate the probe could not check (no roster, but no 401 or 403
# either) is probed again after this pause.
PROBE_RETRY_S = 3
# How long `login --check` waits for a session or the sign-in form.
CHECK_TIMEOUT_S = 30


# --- browser plumbing -----------------------------------------------------

@contextlib.contextmanager
def camoufox(profile_dir: Path, fresh: bool = False):
    """A persistent Camoufox context on the profile dir, headed under the
    entrypoint's Xvfb (VNC only for vnc-login). `fresh` wipes the profile,
    session included (§F), as on every verb that offers it. Yields
    (context, page)."""
    launch.prepare_profile(
        profile_dir, fresh=fresh, log=log,
        note="the next run signs in with a push")
    with launch.persistent_camoufox(profile_dir) as (context, page):
        yield context, page


class Watch:
    """Event-side signals of the sign-in. `token` also has a polled twin
    (`_token_now`), because the pinned Camoufox can drop events across the
    sign-in's navigations.

    * `token` — a bearer candidate, from the `Authorization` header of a
      data-API request, a frame navigating to the George redirect URL, or
      the redirect's `Location` header. A candidate the API refused is
      never offered again (`refuse`).
    * `push_status` — the latest `secondFactorStatus` of the page's own
      push poll. Diagnostic only; nothing waits on it.
    """

    def __init__(self):
        self.token: str | None = None
        self.push_status: str | None = None
        self.refused: set[str] = set()

    def attach(self, context):
        context.on("request", self._on_request)
        context.on("response", self._on_response)
        context.on("framenavigated", self._on_frame)
        return self

    def offer(self, token: str | None) -> None:
        if token and token not in self.refused:
            self.token = token

    def refuse(self, token: str | None) -> None:
        """Drop `token` for good: the API refused it (401 or 403)."""
        if token:
            self.refused.add(token)
            if self.token == token:
                self.token = None

    def _on_request(self, request):
        with contextlib.suppress(Exception):
            if urlsplit(request.url).netloc == urlsplit(george.API_ORIGIN).netloc:
                self.offer(george.bearer_from_header(
                    request.headers.get("authorization")))

    def _on_response(self, response):
        with contextlib.suppress(Exception):
            url = response.url
            if (george.SECONDFACTOR_PATH in url
                    and response.request.method == "POST"):
                status = george.secondfactor_status(response.json())
                if status:
                    self.push_status = status
            elif 300 <= response.status < 400:
                self.offer(george.token_from_url(
                    response.headers.get("location", "")))

    def _on_frame(self, frame):
        with contextlib.suppress(Exception):
            self.offer(george.token_from_url(frame.url))


# --- REST over the browser context ----------------------------------------

class Api:
    """The data API, called over the browser context's `request` API (it
    shares the cookie jar the API also wants, §C) with the bearer added.
    The headers mirror the SPA's own calls."""

    def __init__(self, context, token: str):
        self.context = context
        self.token = token

    def _headers(self, **extra: str) -> dict:
        return {"Authorization": f"Bearer {self.token}",
                "Accept": "*/*",
                "Origin": f"https://{george.GEORGE_HOST}",
                "Referer": f"https://{george.GEORGE_HOST}/",
                "X-Request-Id": str(uuid.uuid4()),
                **extra}

    def get_json(self, url: str) -> tuple[int, object]:
        """GET `url`; return (status, parsed JSON or None). A 401 or 403
        raises `george.BearerEnded`."""
        resp = self.context.request.get(url, headers=self._headers())
        _check_bearer(resp.status)
        return resp.status, _json_or_none(resp)

    def post_token_form(self, url: str) -> tuple[int, bytes, object]:
        """POST the form the SPA sends to a document download: the bearer
        as `access_token`, nothing else (§E, §G). Returns (status, body
        bytes, parsed JSON or None — set on an error answer). A 401 or 403
        raises `george.BearerEnded`."""
        resp = self.context.request.post(
            url, headers=self._headers(), form={"access_token": self.token})
        _check_bearer(resp.status)
        body = resp.body()
        parsed = _json_or_none(resp) if resp.status >= 400 else None
        return resp.status, body, parsed


def _check_bearer(status: int) -> None:
    if status in george.BEARER_REFUSED:
        raise george.BearerEnded(f"HTTP {status}")


def _json_or_none(resp) -> object:
    with contextlib.suppress(Exception):
        return resp.json()
    return None


def probe(context, token: str | None) -> bool | None:
    """The signed-in proof: the bearer reads the checking roster (§C).
    True when it does. False when there is no bearer or the API refused it
    (401 or 403). None when the probe could not tell: another status, a
    body without the roster, a timeout or a reset."""
    if not token:
        return False
    try:
        status, body = Api(context, token).get_json(george.accounts_url())
    except george.BearerEnded:
        return False
    except Exception:
        return None
    if status == 200 and isinstance(body, dict) and "accounts" in body:
        return True
    return None


# --- the sign-in page -----------------------------------------------------

def load_username(env_file: Path) -> str:
    """The George user name: `env_file` sourced when it exists, then
    `USER_ENV`. Sourced, it is also what `_shown` and `_capture` mask."""
    envfile.load(None, candidates=(env_file,), logger=log)
    return os.environ.get(USER_ENV, "")


def _visible(page, selector: str) -> bool:
    with contextlib.suppress(Exception):
        loc = page.locator(selector)
        return loc.count() > 0 and loc.first.is_visible()
    return False


def _sign_in_shows(page) -> bool:
    """The sign-in page is up: the user-name form or a push wait screen."""
    return (_visible(page, george.SEL_USER)
            or _visible(page, george.SEL_VERIFICATION_CODE))


def _wait_screen_shows(page) -> bool:
    """True when the page is a push wait screen, not the form: it shows the
    comparison code, or its user field is read-only (§B)."""
    if _visible(page, george.SEL_VERIFICATION_CODE):
        return True
    with contextlib.suppress(Exception):
        return not page.locator(george.SEL_USER).first.is_editable(
            timeout=2000)
    return False


def _text(page, selector: str) -> str:
    with contextlib.suppress(Exception):
        loc = page.locator(selector)
        if loc.count() and loc.first.is_visible():
            return " ".join((loc.first.inner_text() or "").split())
    return ""


def read_error(page) -> str:
    """The sign-in page's own error text, verbatim, or ''."""
    for selector in george.SEL_ERRORS:
        text = _text(page, selector)
        if text:
            return text
    return ""


def _shown(text: str) -> str:
    """Page text for a log line: verbatim, with the user name masked."""
    return debugcap.secret_redactor(os.environ.get(USER_ENV, ""))(text)


def read_code(page) -> str | None:
    """The comparison code on the push wait screen, read from the DOM."""
    text = _text(page, george.SEL_VERIFICATION_CODE)
    return text if george.looks_like_code(text) else None


def _token_now(page, watch: Watch) -> str | None:
    """The bearer candidate: the event-side one, or the page URL's."""
    watch.offer(george.token_from_url(page_url(page)))
    return watch.token


def _submit_username(page, username: str, args) -> bool:
    """Fill the user-name form, verify by read-back, and submit it with one
    gesture. False, with nothing sent, when the fill did not stick or no
    control was there to submit it."""
    if _visible(page, george.SEL_COOKIE_CLOSE):
        with contextlib.suppress(Exception):
            page.locator(george.SEL_COOKIE_CLOSE).first.click(timeout=3000)
    field = page.locator(george.SEL_USER).first
    with contextlib.suppress(Exception):
        field.click(timeout=4000)
        field.fill("")
        field.fill(username)
    got = ""
    with contextlib.suppress(Exception):
        got = field.input_value()
    if got != username:
        _capture(page, args, "username-fill-failed")
        log.error("could not fill the user-name field. Retry with "
                  "vnc-login. (DOM captured with --debug.)")
        return False
    # One gesture: one that raised may still have gone out, and a second
    # would fire a second push. The wait screen tells what happened.
    if loginform.submit_once(
            [(page.locator(george.SEL_SUBMIT).first, "click"),
             (field, "enter")], what="the sign-in form") is None:
        _capture(page, args, "submit-failed")
        log.error("could not submit the sign-in form: no control to submit "
                  "it was there. Nothing was sent. Retry with vnc-login. "
                  "(DOM captured with --debug.)")
        return False
    return True


def _drive_to_push(context, page, watch: Watch, args, username: str) -> bool:
    """Front half of a terminal sign-in: open George, wait for the
    user-name form, submit `username`, and announce the push with its
    comparison code. Returns True once the push is pending, or once George
    opened with a bearer the API did not refuse."""
    if not username:
        log.error("%s is not set in %s. Set it, or sign in by hand with "
                  "vnc-login.", USER_ENV, args.env_file)
        return False
    page.goto(george.START_URL, wait_until="domcontentloaded",
              timeout=60_000)

    def no_form() -> bool:
        _capture(page, args, "no-sign-in-form")
        log.error("the sign-in form did not appear. Retry with vnc-login. "
                  "(DOM captured with --debug.)")
        return False

    if not wait_for(lambda: _sign_in_shows(page)
                    or _token_now(page, watch) is not None,
                    page, FORM_TIMEOUT_S):
        return no_form()
    if watch.token is not None:
        # The last sign-in may still be alive (§F): George opened signed
        # in. Only a bearer the API refused sends the run to the form; one
        # the probe could not check is probed again in the wait.
        if probe(context, watch.token) is not False:
            log.info("George opened signed in — checking the session (no "
                     "push)")
            return True
        watch.refuse(watch.token)
        log.info("the stored session was refused — signing in with a push")
        if not wait_for(lambda: _sign_in_shows(page), page, FORM_TIMEOUT_S):
            return no_form()
    if _wait_screen_shows(page):
        log.info("the page already shows a push wait screen — nothing is "
                 "filled or submitted")
    elif not _submit_username(page, username, args):
        return False

    code = None
    error = ""

    def challenge_up() -> bool:
        nonlocal code, error
        code = read_code(page)
        error = read_error(page)
        return bool(code or error or _token_now(page, watch))

    appeared = wait_for(challenge_up, page, CHALLENGE_SCREEN_TIMEOUT_S)
    if error:
        _capture(page, args, "sign-in-refused")
        log.error("George refused the sign-in: %s", _shown(error))
        return False
    if not appeared or not (code or watch.token):
        _capture(page, args, "no-push-screen")
        if _withdraw_push(page):
            log.error("the comparison code did not appear within %ds, so "
                      "the run withdrew its push with the wait screen's "
                      "cancel link. Do not approve a push for this sign-in: "
                      "this run shows no code to compare. Re-run to send a "
                      "new one, or use vnc-login. (DOM captured with "
                      "--debug.)", CHALLENGE_SCREEN_TIMEOUT_S)
            return False
        log.error("the push wait screen with its comparison code did not "
                  "appear within %ds. A push may have been sent. Do not "
                  "approve it: this run shows no code to compare. Re-run "
                  "once it has lapsed (DESIGN §B). If the screen still does "
                  "not appear, use vnc-login. (DOM captured with --debug.)",
                  CHALLENGE_SCREEN_TIMEOUT_S)
        return False
    if code:
        log.info("Push sent. Comparison code: %s. Approve the sign-in in "
                 "the George app (or George ID) only if it shows the same "
                 "code.", code)
    return True


def _withdraw_push(page) -> bool:
    """Withdraw a push this run sent and no one approved, with the wait
    screen's own cancel link (DESIGN §B), so that it is not left pending
    once the run has stopped. One click, never repeated. True when the link
    was shown and took the click; a failure here never makes the run end
    worse."""
    try:
        link = page.locator(george.SEL_CANCEL).first
        if not link.is_visible():
            return False
        link.click(timeout=5_000)
    except Exception:  # noqa: BLE001 - the run is stopping either way
        return False
    return True


def authenticate(context, page, watch: Watch, *, args, cli_mfa: bool,
                 mfa_timeout: int = MFA_TIMEOUT_S) -> str | None:
    """Take a sign-in to a working bearer and return it, or None.

    * `cli_mfa=True` (`download`): the user name is submitted from the env
      file and the push is announced in the terminal with its code.
    * `cli_mfa=False` (`vnc-login`): the whole sign-in is done by hand over
      VNC.

    Either way the wait ends on a working bearer (`probe`) or on
    `mfa_timeout`. A terminal sign-in's wait also ends on the page's own
    error text; by hand, the sign-in can go on past one. A terminal
    sign-in that ends without a bearer, an interrupt included, withdraws
    the push it sent (`_withdraw_push`).

    The user name is read on both paths: by hand, nothing is filled with
    it, but the page text logged and the captures are masked against it."""
    username = load_username(args.env_file)
    try:
        # Inside the try: an interrupt during the wait for the push screen
        # comes after the submit, so a push may be pending. Before the
        # submit the cancel link is not shown, and the withdrawal does
        # nothing.
        if cli_mfa:
            if not _drive_to_push(context, page, watch, args, username):
                return None
        else:
            with contextlib.suppress(Exception):
                page.goto(george.START_URL, wait_until="domcontentloaded",
                          timeout=60_000)
            log.info("Sign in over VNC (user name, then the push) — waiting "
                     "up to %ds.", mfa_timeout)
        token = _wait_for_token(context, page, watch, mfa_timeout,
                                watch_errors=cli_mfa)
    except BaseException:
        if cli_mfa:
            _withdraw_push(page)
        raise
    if token is None:
        _capture(page, args, "not-signed-in")
        error = read_error(page)
        if error:
            log.error("George ended the sign-in: %s", _shown(error))
        else:
            withdrawn = cli_mfa and _withdraw_push(page)
            log.error("no working session within %ds (last push status: "
                      "%s)%s. Re-run to send a new push, or use vnc-login. "
                      "(DOM captured with --debug.)", mfa_timeout,
                      watch.push_status or "unknown",
                      "; the run withdrew its push" if withdrawn else "")
        return None
    log.info("signed in")
    return token


def _proven(context, page, watch: Watch,
            retry_at: dict[str, float]) -> str | None:
    """One tick of a wait for a session: the bearer candidate when the
    probe proves it, else None. A candidate the API refused is dropped for
    good (`Watch.refuse`), so a stale one never ends the wait. One the
    probe could not check is probed again after `PROBE_RETRY_S`, so a
    server hiccup costs no verdict and no tick sends a read of its own."""
    token = _token_now(page, watch)
    if token is None or time.monotonic() < retry_at.get(token, 0):
        return None
    verdict = probe(context, token)
    if verdict:
        return token
    if verdict is False:
        watch.refuse(token)
    else:
        retry_at[token] = time.monotonic() + PROBE_RETRY_S
    return None


def _wait_for_token(context, page, watch: Watch, timeout_s: int, *,
                    watch_errors: bool) -> str | None:
    """Poll until a bearer candidate passes the probe (`_proven`), pumping
    the event loop each tick, so a server hiccup right after the approval
    never wastes the push. Back on George with no candidate for a while,
    the page is reloaded once so the SPA's data calls run again."""
    deadline = time.monotonic() + timeout_s
    on_george_since = None
    reloaded = False
    retry_at: dict[str, float] = {}
    while time.monotonic() < deadline:
        token = _proven(context, page, watch, retry_at)
        if token is not None:
            return token
        if watch_errors and read_error(page):
            return None
        if urlsplit(page_url(page)).hostname == george.GEORGE_HOST:
            on_george_since = on_george_since or time.monotonic()
            if (not reloaded and watch.token is None
                    and time.monotonic() - on_george_since > NO_TOKEN_RELOAD_S):
                log.info("back on George without a bearer — reloading once")
                with contextlib.suppress(Exception):
                    page.reload(wait_until="domcontentloaded", timeout=30_000)
                reloaded = True
        else:
            on_george_since = None
        pump(page)
    return None


# --- diagnostics ----------------------------------------------------------

def _capture(page, args, name: str) -> None:
    """DOM + screenshot to --screenshot-dir, only under --debug (for pinning
    drifted selectors). The user name is masked out of the markup."""
    if not getattr(args, "debug", False):
        return
    with contextlib.suppress(Exception):
        debugcap.capture_page(
            page, args.screenshot_dir, name, log=log,
            redact=debugcap.secret_redactor(os.environ.get(USER_ENV, "")))


# --- verbs ----------------------------------------------------------------

def run_check(args: argparse.Namespace) -> int:
    """Open George on the stored profile and probe for a live session.
    Exit 0 if alive, 1 when the sign-in form shows (no session), and 3
    when neither appeared or the browser did not start: no verdict either
    way (§F). It fills and clicks nothing, so no push fires. Each bearer
    candidate is read against the roster once (`_proven`), not on every
    tick of the wait."""
    try:
        with camoufox(args.profile_dir) as (context, page):
            watch = Watch().attach(context)
            with contextlib.suppress(Exception):
                page.goto(george.START_URL, wait_until="domcontentloaded",
                          timeout=45_000)
            retry_at: dict[str, float] = {}
            alive: list[str] = []

            def settled() -> bool:
                token = _proven(context, page, watch, retry_at)
                if token is not None:
                    alive.append(token)
                    return True
                return _visible(page, george.SEL_USER)

            wait_for(settled, page, CHECK_TIMEOUT_S)
            if alive:
                log.info("session ALIVE")
                return cli.EXIT_OK
            if _visible(page, george.SEL_USER):
                log.info("session DEAD — the next download signs in with a "
                         "push")
                return cli.EXIT_FAILED
    except Exception as exc:
        log.error("no verdict: the session probe could not run (%s)",
                  debugcap.safe_error(exc))
        return cli.EXIT_NO_VERDICT
    log.warning("no verdict: neither a session nor the sign-in form "
                "appeared (no network, or the site is down?)")
    return cli.EXIT_NO_VERDICT


def run_login_and_fetch(args: argparse.Namespace) -> int:
    """Sign in (push when no session is alive), then fetch via
    download.walk() into --bronze-dir. Exit 0 when the run is whole, 4 when
    it came back short, 1 when it could not finish. An error ends the run
    with its safe text, never a Playwright call log, which repeats the
    request headers and the bearer with them."""
    since, until = cli.resolve_standard(args, verb="download", log=log)
    bronze.ensure_writable_dir(args.bronze_dir)
    try:
        with camoufox(args.profile_dir, fresh=args.fresh) as (context, page):
            watch = Watch().attach(context)
            token = authenticate(context, page, watch, args=args,
                                 cli_mfa=args.cli_mfa,
                                 mfa_timeout=args.mfa_timeout)
            if token is None:
                return cli.EXIT_FAILED
            import download
            summary = download.walk(
                Api(context, token), args.bronze_dir, since=since,
                until=until, documents=not args.no_documents,
                dry_run=args.dry_run, pump=lambda ms: pump(page, ms))
    except george.BearerEnded:
        log.error("George ended the bearer mid-run. The run is not "
                  "complete and is not loaded. Re-run.")
        return cli.EXIT_FAILED
    except Exception as exc:
        log.error("the run failed: %s", debugcap.safe_error(exc))
        return cli.EXIT_FAILED
    log.info("fetch done: %s", summary)
    if summary["short"]:
        log.warning("the fetch came back short; the next run asks again")
        return cli.EXIT_SHORT
    return cli.EXIT_OK


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.strip().splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--profile-dir", type=Path, default=DEFAULT_PROFILE_DIR,
                   help="Persistent Camoufox profile dir. Default: "
                        "%(default)s.")
    p.add_argument("--bronze-dir", type=Path, default=None,
                   help="Bronze tree root; required unless --check (the "
                        "download verb passes /data).")
    p.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE,
                   help=f"Bash-sourced env file with {USER_ENV}. Default: "
                        "%(default)s.")
    p.add_argument("--check", action="store_true",
                   help="Probe the stored profile for a live session; no "
                        "push. Exit 0 alive, 1 no session, 3 no verdict "
                        "(DESIGN.md §F).")
    p.add_argument("--cli-mfa", dest="cli_mfa", action="store_true",
                   default=True,
                   help="Submit the user name from the env file and wait "
                        "for the push approval in the terminal (default).")
    p.add_argument("--no-cli-mfa", dest="cli_mfa", action="store_false",
                   help="Do the whole sign-in by hand over VNC (the "
                        "vnc-login fallback).")
    p.add_argument("--fresh", action="store_true",
                   help="Wipe the persistent Camoufox profile first.")
    p.add_argument("--mfa-timeout", type=int, default=MFA_TIMEOUT_S,
                   help="Seconds to wait for the push approval. Default: "
                        "%(default)s.")
    p.add_argument("--no-documents", action="store_true",
                   help="Skip the statement PDFs (checking and card).")
    p.add_argument("--dry-run", action="store_true",
                   help="Sign in and read the rosters only; fetch no history "
                        "or PDFs and stamp the manifest 'dry-run'. Signs in "
                        "like a run, so it fires a push when no session is "
                        "alive (DESIGN.md §F).")
    p.add_argument("--debug", action="store_true",
                   help="Capture the sign-in DOM/screenshots into "
                        "--screenshot-dir (for pinning selectors).")
    p.add_argument("--screenshot-dir", type=Path, default=Path("/debug"),
                   help="Where sign-in diagnostics land (outside bronze). "
                        "Default: %(default)s.")
    cli.add_standard_args(p, verb="download")
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose or args.debug)
    if args.check:
        if args.fresh:
            log.error("--fresh cannot be combined with --check "
                      "(a read-only probe never wipes the profile).")
            return cli.EXIT_USAGE
        return run_check(args)
    if args.bronze_dir is None:
        # The sign-in serves the fetch (§F); one without a fetch could
        # cost a push for nothing.
        log.error("--bronze-dir is required to sign in: the sign-in serves "
                  "the fetch (the download verb passes /data).")
        return cli.EXIT_USAGE
    return run_login_and_fetch(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
