#!/usr/bin/env python3
"""Trump account sign-in + fetch: the one-shot behind `download` and
`vnc-login`, and the session probe behind `login --check`.

The app keeps its tokens in the browser profile, but signs itself out
after an idle spell (DESIGN.md §G), so a run rarely opens signed in. A run
reuses a live session when it finds one and signs in when it does not, so
`login` folds into `download`: the sign-in and the fetch run in **one
browser lifetime**.

The sign-in (DESIGN.md §B) is the app's own form:

1. The email and the password are filled from the env file, read back,
   and submitted with one gesture. The token request carries the page's
   reCAPTCHA token, which only the browser can mint.
2. The app answers with a challenge workflow. Its SMS screen is a dialog
   with a six-digit field. The code is read from the terminal, typed into
   the field and submitted with one gesture. A code the app refuses is
   asked for again while the challenge allows another attempt.
3. Any other screen (an app push, a selfie, an ID or a bank check) is not
   driven from here: the run stops and names `vnc-login`.

The bearer is taken from three independent places: the `Authorization`
header of the app's data calls, the token answer, and the localStorage
entry the app keeps it in. Each is only a candidate. **The sign-in counts
as done only when a candidate makes a read succeed** (`GET /accounts/`),
never on a URL or route. A candidate the API refuses (401 or 403) is
dropped for good. A stored candidate the probe could not check is probed
again before the form is taken for a dead session, since a sign-in costs
an SMS code. Each submit drops every candidate seen before it, so only a
token the app mints after the submit is probed: no read reaches the API
while the challenge is open.

Modes:
  --check   open the profile and probe for a live session; exit 0 (alive) /
            1 (the sign-in form shows) / 3 (no verdict). Never fills or
            submits the form, so fires no challenge.
  default   reuse the session, or sign in with the SMS code typed at the
            terminal, then fetch via download.walk() into --bronze-dir.
            Without a terminal and without a session it exits 6 before
            anything is submitted.
  --no-cli-mfa  the vnc-login fallback: the whole sign-in is done by hand
            over VNC, then the same fetch runs.
  --dry-run walks a live session only, in either mode: it never signs in,
            and without a live session it exits 6.

Read-only (AGENTS.md): the browser completes the sign-in. The JSON is read
by `fetch()` inside the page; a document's presigned S3 link is fetched
through the browser context's request client, without the bearer. Never a
money-movement, bank-link or settings surface.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import logging
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from collectorkit import bronze, cli, debugcap, envfile, launch, loginform
from collectorkit.launch import pump, wait_for

import download
import robinhood as rh
from explore import DEFAULT_ENV_FILE, DEFAULT_PROFILE_DIR, PASS_ENV, USER_ENVS

log = logging.getLogger("trumpaccount.login")

# How long to wait for the sign-in form (or a session) to show, for the
# challenge once the form is submitted, and for the app's answer to a code.
# A sign-in by hand waits the fleet's five minutes (root AGENTS.md §9),
# which is also the SMS code's lifetime (DESIGN.md §B). Under download the
# same span, counted from the opening of the app, bounds the wait for the
# token after an accepted code, which gets at least TOKEN_GRACE_S.
FORM_TIMEOUT_S = 60
CHALLENGE_SCREEN_TIMEOUT_S = 30
CODE_RESULT_TIMEOUT_S = 30
MFA_TIMEOUT_S = 300
TOKEN_GRACE_S = 5
# A candidate the probe could not check is probed again after this pause.
PROBE_RETRY_S = 3

VALIDATED = "validated"


class NeedsPerson(Exception):
    """No live session, and this run may not sign in: no terminal for the
    code, or a dry run. Nothing was submitted. The message says what to
    do."""


# --- browser plumbing -----------------------------------------------------

@contextlib.contextmanager
def camoufox(profile_dir: Path, fresh: bool = False):
    """A persistent Camoufox context on the profile dir, headed under the
    entrypoint's Xvfb (VNC only for vnc-login). `fresh` wipes the profile,
    the stored tokens included (§G). Yields (context, page)."""
    launch.prepare_profile(
        profile_dir, fresh=fresh, log=log,
        note="the next run signs in with an SMS code")
    with launch.persistent_camoufox(profile_dir) as (context, page):
        yield context, page


class Watch:
    """Event-side signals of the sign-in. `token` also has a polled twin
    (`_token_now`, the app's localStorage), because the pinned Camoufox
    can drop events across navigations. Every response is matched on its
    method too: a CORS preflight answers the same URL first.

    * `token` — a bearer candidate. A dropped one is never offered again
      (`drop`); `seen` holds every one offered.
    * `headers` — the constant headers of the app's data calls
      (`rh.MIRRORED_HEADERS`).
    * `error` — the refusal text of a token answer, verbatim.
    * `screen`, `challenge` — the workflow screen the app routed to, and
      its SMS challenge.
    * `outcome`, `attempts_left` — the latest challenge answer.
    """

    def __init__(self):
        self.token: str | None = None
        self.seen: set[str] = set()
        self.dropped: set[str] = set()
        self.headers: dict[str, str] = {}
        self.error: str | None = None
        self.screen: str | None = None
        self.challenge: dict | None = None
        self.outcome: str | None = None
        self.attempts_left: int | None = None

    def attach(self, context):
        context.on("request", self._on_request)
        context.on("response", self._on_response)
        return self

    def offer(self, token: str | None) -> None:
        if token and token not in self.dropped:
            self.seen.add(token)
            self.token = token

    def drop(self, *tokens: str | None) -> None:
        """Never offer `tokens` again: the API refused one (401 or 403), or
        a submit fenced it off."""
        self.dropped.update(t for t in tokens if t)
        if self.token in self.dropped:
            self.token = None

    def _on_request(self, request):
        with contextlib.suppress(Exception):
            if urlsplit(request.url).hostname not in rh.API_HOSTS:
                return
            headers = request.headers
            self.offer(rh.bearer_from_header(headers.get("authorization")))
            for name in rh.MIRRORED_HEADERS:
                if headers.get(name):
                    self.headers[name] = headers[name]

    def _on_token_answer(self, response) -> None:
        """A 200 offers its token. The 403 that opens the challenge carries
        a workflow; a 403 whose body cannot be read is left to the
        challenge screen. Any other answer is a refusal, in its own words,
        or its status when its body is not JSON (a rate-limit page, an
        edge error)."""
        status = response.status
        if status == 200:
            self.offer(rh.token_from_answer(response.json()))
            return
        try:
            body = response.json()
        except Exception:
            if status != 403:
                self.error = f"HTTP {status}"
            return
        if status != 403 or "verification_workflow" not in body:
            self.error = rh.signin_error(body) or f"HTTP {status}"

    def _on_response(self, response):
        with contextlib.suppress(Exception):
            method = response.request.method
            path = urlsplit(response.url).path
            if method == "POST" and path == rh.TOKEN_PATH:
                self._on_token_answer(response)
            elif method == "PATCH" and path.startswith(rh.WORKFLOW_PATH):
                screen, challenge = rh.workflow_screen(response.json())
                if screen is not None:
                    self.screen, self.challenge = screen, challenge
            elif method == "POST" and rh.CHALLENGE_RESPOND_RE.search(path):
                self.outcome, self.attempts_left = rh.challenge_outcome(
                    response.json())


# --- reads in the page ----------------------------------------------------

# A read made by the page itself: the browser's own network stack, origin
# and TLS, as the app's own calls are. The bearer and the mirrored headers
# are arguments; the time zone is the browser's.
_FETCH_JS = """
async ([url, headers]) => {
  const h = Object.assign({}, headers);
  try { h['x-timezone-id'] = Intl.DateTimeFormat().resolvedOptions().timeZone; }
  catch (e) {}
  const r = await fetch(url, {headers: h, credentials: 'omit'});
  return {status: r.status, text: await r.text()};
}
"""


class Api:
    """The data API, read by `fetch()` inside the page with the bearer
    added, and the documents' presigned links. A URL off the API hosts is
    refused before anything is sent, so the bearer never leaves them, and
    so is a document link off S3."""

    def __init__(self, context, page, token: str, headers: dict | None = None):
        self.context = context
        self.page = page
        self.token = token
        self.mirrored = dict(headers or {})

    def _headers(self, url: str) -> dict:
        headers = {"accept": "*/*", "authorization": f"Bearer {self.token}"}
        for name, value in self.mirrored.items():
            # The API version rides the app's calls to api only (§A).
            if name != "x-robinhood-api-version" or urlsplit(url).hostname == "api.robinhood.com":
                headers[name] = value
        return headers

    def get_json(self, url: str) -> tuple[int, object]:
        """GET `url`; return (status, parsed JSON or None). A 401 or 403
        raises `rh.BearerEnded`."""
        if not rh.is_api_url(url):
            raise ValueError("refusing to send the bearer off the API hosts")
        answer = self.page.evaluate(_FETCH_JS, [url, self._headers(url)])
        status = int(answer.get("status") or 0)
        if status in rh.BEARER_REFUSED:
            raise rh.BearerEnded(f"HTTP {status}")
        try:
            return status, json.loads(answer.get("text") or "")
        except ValueError:
            return status, None

    def fetch_document(self, url: str) -> bytes | None:
        """The bytes behind a presigned S3 link (§E), fetched through the
        context's request client without the bearer: the link carries its
        own signature. A URL off S3 is refused before anything is sent."""
        if not rh.is_document_link(url):
            raise ValueError("refusing a document link off S3")
        resp = self.context.request.get(url, timeout=60_000)
        if resp.status != 200:
            log.debug("document: HTTP %s", resp.status)
            return None
        return resp.body()


def probe(api_for, token: str | None) -> bool | None:
    """The signed-in proof: the bearer reads the account list (§C). True
    when it does. False when there is no bearer or the API refused it (401
    or 403). None when the probe could not tell: another status, an answer
    without the list, a page mid-navigation."""
    if not token:
        return False
    try:
        status, body = api_for(token).get_json(rh.accounts_url())
    except rh.BearerEnded:
        log.debug("probe: the API refused the candidate")
        return False
    except Exception as exc:
        log.debug("probe: no answer (%s)", debugcap.safe_error(exc))
        return None
    if status == 200 and rh.results(body) is not None:
        return True
    log.debug("probe: HTTP %s without the account list", status)
    return None


# --- the sign-in page -----------------------------------------------------

def _visible(page, selector: str) -> bool:
    with contextlib.suppress(Exception):
        loc = page.locator(selector)
        return loc.count() > 0 and loc.first.is_visible()
    return False


def _text(page, selector: str) -> str:
    with contextlib.suppress(Exception):
        loc = page.locator(selector)
        if loc.count() and loc.first.is_visible():
            return " ".join((loc.first.inner_text() or "").split())
    return ""


def read_error(page) -> str:
    """The page's own error text, verbatim, or ''."""
    for selector in rh.SEL_ERRORS:
        text = _text(page, selector)
        if text:
            return text
    return ""


def _stored_token(page) -> str | None:
    """The access token the app keeps in localStorage, or None."""
    with contextlib.suppress(Exception):
        return rh.token_from_auth_state(page.evaluate(
            "k => window.localStorage.getItem(k)", rh.AUTH_STATE_KEY))
    return None


def _token_now(page, watch: Watch) -> str | None:
    """The bearer candidate: the event-side one, or the app's stored one."""
    if watch.token is None:
        watch.offer(_stored_token(page))
    return watch.token


def _fill(field, value: str) -> bool:
    """Fill `field` with `value` and read it back."""
    with contextlib.suppress(Exception):
        field.click(timeout=4000)
        field.fill("")
        field.fill(value)
        return field.input_value() == value
    return False


class SignIn:
    """One sign-in attempt on `page`: the form, then the SMS challenge."""

    def __init__(self, page, watch: Watch, api_for, *, capture):
        self.page = page
        self.watch = watch
        self.api_for = api_for
        self.capture = capture
        self._retry_at: dict[str, float] = {}

    def working_token(self) -> str | None:
        """A candidate that passes the probe, or None. A refused candidate
        is dropped for good; one the probe could not check waits
        `PROBE_RETRY_S` before it is probed again."""
        token = _token_now(self.page, self.watch)
        if token is None or time.monotonic() < self._retry_at.get(token, 0):
            return None
        verdict = probe(self.api_for, token)
        if verdict:
            return token
        if verdict is False:
            self.watch.drop(token)
        else:
            self._retry_at[token] = time.monotonic() + PROBE_RETRY_S
        return None

    def wait_token(self, timeout_s: float, until=lambda: False) -> str | None:
        """Wait up to `timeout_s` for a candidate that passes the probe, or
        until `until()` holds. Returns the candidate that passed, never one
        the probe did not confirm."""
        token = None

        def done() -> bool:
            nonlocal token
            token = self.working_token()
            return token is not None or until()

        wait_for(done, self.page, timeout_s)
        return token

    def fence(self) -> None:
        """Before a submit: drop every candidate seen so far, the stored one
        too. Only a token the app mints after the submit is probed, so no
        read reaches the API while the challenge is open."""
        self.watch.drop(*self.watch.seen, _stored_token(self.page))

    def open(self) -> str | None:
        """Open the app. Returns a working token when it opened signed in,
        else None once the sign-in form shows and no candidate is left to
        probe: a candidate the probe could not check is probed again first,
        since a sign-in costs a code. Raises TimeoutError when neither
        settles."""
        self.page.goto(rh.START_URL, wait_until="domcontentloaded",
                       timeout=60_000)

        def on_form() -> bool:
            return (self.watch.token is None
                    and _visible(self.page, rh.SEL_PASSWORD))

        token = self.wait_token(FORM_TIMEOUT_S, until=on_form)
        if token or on_form():
            return token
        self.capture(self.page, "no-sign-in-form")
        if self.watch.token is not None:
            raise TimeoutError("the API gave no verdict on the stored session")
        raise TimeoutError("neither a session nor the sign-in form appeared")

    def submit_form(self, username: str, password: str) -> bool:
        """Fill the form, verify by read-back, and submit it with one
        gesture. False, with nothing sent, when a fill did not stick or no
        control was there."""
        page = self.page
        if not (_fill(page.locator(rh.SEL_EMAIL).first, username)
                and _fill(page.locator(rh.SEL_PASSWORD).first, password)):
            self.capture(page, "form-fill-failed")
            log.error("could not fill the sign-in form. Retry with "
                      "vnc-login. (DOM captured with --debug.)")
            return False
        self.fence()
        if loginform.submit_once(
                [(page.locator(rh.SEL_SUBMIT).first, "click"),
                 (page.locator(rh.SEL_PASSWORD).first, "enter")],
                what="the sign-in form") is None:
            self.capture(page, "submit-failed")
            log.error("could not submit the sign-in form: no control to "
                      "submit it was there. Nothing was sent. Retry with "
                      "vnc-login.")
            return False
        return True

    def await_challenge(self) -> tuple[str, str | None]:
        """After the form: ('token', the working token) when the app signed
        in without a challenge, else (outcome, None) with the outcome 'sms'
        (the code dialog), 'other' (a screen not driven here), 'error' or
        'timeout'."""
        outcome = "timeout"

        def screen() -> bool:
            nonlocal outcome
            if _visible(self.page, rh.SEL_CODE):
                outcome = "sms"
            elif self.watch.screen and self.watch.challenge is None:
                outcome = "other"
            elif self.watch.error or read_error(self.page):
                outcome = "error"
            else:
                return False
            return True

        token = self.wait_token(CHALLENGE_SCREEN_TIMEOUT_S, until=screen)
        return ("token", token) if token else (outcome, None)

    def answer_sms(self, read_code, deadline: float, shown) -> str | None:
        """Ask for the SMS code, type it and submit it, while the challenge
        allows another attempt. Returns the working token, or None.
        `shown` masks the credentials in the page's error text."""
        page = self.page
        attempts = (self.watch.challenge or {}).get("remainingAttempts")
        attempts = attempts if isinstance(attempts, int) and attempts > 0 else 1
        log.info("SMS code sent to the phone on file. Type it here.")
        while attempts > 0:
            code = read_code()
            field = page.locator(rh.SEL_CODE).first
            if not _fill(field, code):
                self.capture(page, "code-fill-failed")
                log.error("could not type the code into the page. Retry "
                          "with vnc-login.")
                return None
            self.watch.outcome = self.watch.attempts_left = None
            self.fence()
            if loginform.submit_once(
                    [(page.locator(rh.SEL_CODE_SUBMIT).first, "click"),
                     (field, "enter")], what="the code") is None:
                self.capture(page, "code-submit-failed")
                log.error("no control to submit the code was there. "
                          "Nothing was sent. Retry with vnc-login.")
                return None
            token = self.wait_token(
                CODE_RESULT_TIMEOUT_S,
                until=lambda: self.watch.outcome not in (None, VALIDATED))
            if token is None and self.watch.outcome == VALIDATED:
                # The code passed; the token request follows it. The
                # challenge is answered, so no other code is asked for.
                token = self.wait_token(
                    max(TOKEN_GRACE_S, deadline - time.monotonic()))
                if token is None:
                    self.capture(page, "no-session-after-code")
                    log.error("the app accepted the code, but no working "
                              "session followed. Re-run.")
                    return None
            if token:
                return token
            left = self.watch.attempts_left
            error = read_error(page)
            log.error("the code was not accepted%s.",
                      f": {shown(error)}" if error
                      else f" ({self.watch.outcome or 'no answer'})")
            attempts = left if isinstance(left, int) else attempts - 1
            if attempts > 0:
                log.info("%d attempt(s) left. Type the code again.", attempts)
        self.capture(page, "code-refused")
        return None


def authenticate(context, page, watch: Watch, *, args, cli_mfa: bool,
                 interactive: bool, dry_run: bool = False,
                 mfa_timeout: int = MFA_TIMEOUT_S,
                 read_code=None) -> str | None:
    """Take the run to a working bearer and return it, or None.

    * A session the profile keeps is reused: no form, no challenge.
    * `dry_run`: nothing else. Without a live session NeedsPerson is
      raised, in either mode, and nothing is submitted.
    * `cli_mfa=True` (`download`): the form is filled from the env file and
      the SMS code is read at the terminal. Without a terminal
      (`interactive=False`) nothing is submitted: NeedsPerson is raised.
    * `cli_mfa=False` (`vnc-login`): the whole sign-in is done by hand over
      VNC, until a working bearer or `mfa_timeout`.
    """
    debug = getattr(args, "debug", False)
    capture = debugcap.landmark_capturer(
        args.screenshot_dir if debug else None,
        user_env=USER_ENVS, pass_env=PASS_ENV, log=log)

    def api_for(token):
        return Api(context, page, token, watch.headers)

    signin = SignIn(page, watch, api_for, capture=capture)
    deadline = time.monotonic() + mfa_timeout
    token = signin.open()
    if token:
        log.info("the app opened signed in (no challenge)")
        return token
    if dry_run:
        raise NeedsPerson("no live session, and a dry run never signs in. "
                          "Nothing was submitted. Sign in with download or "
                          "vnc-login, then run the dry run again.")
    if not cli_mfa:
        if debug:
            # The captures mask the credentials, typed here by hand.
            envfile.load(None, candidates=(args.env_file,), logger=log)
        signin.fence()
        log.info("Sign in over VNC (email, password, then the code) — "
                 "waiting up to %ds. Never pick the selfie, ID or bank "
                 "check.", mfa_timeout)
        token = signin.wait_token(mfa_timeout)
        if token:
            return token
        capture(page, "not-signed-in")
        log.error("no working session within %ds.", mfa_timeout)
        return None
    if not interactive:
        raise NeedsPerson("no live session, and no terminal for the SMS code. "
                          "Nothing was submitted. Run download at a terminal "
                          "to type the code, or use vnc-login.")
    username, password, _ = loginform.load_credentials(
        args.env_file, USER_ENVS, (PASS_ENV,), no_prefill=False,
        host=rh.APP_HOST, log=log)
    if not (username and password):
        log.error("%s and %s must be set in %s. Set them, or sign in by "
                  "hand with vnc-login.", USER_ENVS[0], PASS_ENV,
                  args.env_file)
        return None
    secrets = debugcap.secret_redactor(username, password)
    if not signin.submit_form(username, password):
        return None
    outcome, token = signin.await_challenge()
    if outcome == "token":
        log.info("signed in without a challenge")
        return token
    if outcome == "error":
        capture(page, "sign-in-refused")
        log.error("the app refused the sign-in: %s",
                  secrets(read_error(page) or watch.error or ""))
        return None
    if outcome == "other":
        capture(page, "unknown-challenge")
        log.error("the app asks for a check this run cannot answer (%s). "
                  "Sign in with vnc-login and answer it there with the app "
                  "push or a code. Never pick the selfie, ID or bank check.",
                  watch.screen)
        return None
    if outcome == "timeout":
        capture(page, "no-challenge-screen")
        log.error("no challenge screen appeared within %ds. Retry with "
                  "vnc-login. (DOM captured with --debug.)",
                  CHALLENGE_SCREEN_TIMEOUT_S)
        return None
    if read_code is None:
        def read_code():
            return cli.read_code(prompt=f"SMS code ({rh.CODE_DIGITS} digits): ",
                                 digits=rh.CODE_DIGITS, exact=True)
    try:
        token = signin.answer_sms(read_code, deadline, secrets)
    except cli.ChallengeError as exc:
        log.error("%s", exc)
        return None
    if token:
        log.info("signed in")
    return token


# --- verbs ----------------------------------------------------------------

def run_check(args: argparse.Namespace) -> int:
    """Open the app on the stored profile and probe for a live session.
    Exit 0 if alive, 1 when the sign-in form shows, and 3 when neither
    appeared or the browser did not start. The form decides over the
    probe: the app signs itself out after an idle spell even while its
    last token still reads the API (§G), and the next run then has to sign
    in. It fills and clicks nothing, so no challenge fires."""
    try:
        with camoufox(args.profile_dir) as (context, page):
            watch = Watch().attach(context)
            signin = SignIn(
                page, watch,
                lambda token: Api(context, page, token, watch.headers),
                capture=lambda *_: None)
            try:
                token = signin.open()
            except TimeoutError:
                token = None
            if _visible(page, rh.SEL_PASSWORD):
                log.info("session DEAD — the app shows its sign-in form; the "
                         "next download signs in with an SMS code")
                return cli.EXIT_FAILED
            if token:
                log.info("session ALIVE")
                return cli.EXIT_OK
    except Exception as exc:
        log.error("no verdict: the session probe could not run (%s)",
                  debugcap.safe_error(exc))
        return cli.EXIT_NO_VERDICT
    log.warning("no verdict: neither a session nor the sign-in form "
                "appeared (no network, or the site is down?)")
    return cli.EXIT_NO_VERDICT


def run_login_and_fetch(args: argparse.Namespace) -> int:
    """Reuse the session or sign in, then fetch via download.walk() into
    --bronze-dir. Exit 0 when the run is whole, 4 when it came back short,
    6 when a person has to sign in, 1 when it could not finish. An error
    ends the run with its safe text, never a Playwright call log."""
    cli.resolve_standard(args, verb="download", log=log, full_history=True)
    bronze.ensure_writable_dir(args.bronze_dir)
    try:
        with camoufox(args.profile_dir, fresh=args.fresh) as (context, page):
            watch = Watch().attach(context)
            token = authenticate(
                context, page, watch, args=args, cli_mfa=args.cli_mfa,
                interactive=sys.stdin.isatty(), dry_run=args.dry_run,
                mfa_timeout=args.mfa_timeout)
            if token is None:
                return cli.EXIT_FAILED
            summary = download.walk(
                Api(context, page, token, watch.headers), args.bronze_dir,
                documents=not args.no_documents, dry_run=args.dry_run,
                pump=lambda ms: pump(page, ms))
    except NeedsPerson as exc:
        log.error("%s", exc)
        return cli.EXIT_NEEDS_PERSON
    except rh.BearerEnded:
        log.error("the app ended the session mid-run. The run is not "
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
                   help=f"Bash-sourced env file with {USER_ENVS[0]} and "
                        f"{PASS_ENV}. Default: %(default)s.")
    p.add_argument("--check", action="store_true",
                   help="Probe the stored profile for a live session; no "
                        "challenge. Exit 0 alive, 1 the sign-in form shows "
                        "(no session), 3 no verdict (DESIGN.md §G).")
    p.add_argument("--cli-mfa", dest="cli_mfa", action="store_true",
                   default=True,
                   help="Fill the form from the env file and read the SMS "
                        "code at the terminal (default).")
    p.add_argument("--no-cli-mfa", dest="cli_mfa", action="store_false",
                   help="Do the whole sign-in by hand over VNC (the "
                        "vnc-login fallback).")
    p.add_argument("--fresh", action="store_true",
                   help="Wipe the persistent Camoufox profile first, the "
                        "stored session with it.")
    p.add_argument("--mfa-timeout", type=int, default=MFA_TIMEOUT_S,
                   help="Seconds a sign-in by hand over VNC may take. Under "
                        "download it bounds only the wait for the token "
                        "once the app accepts the code: up to this many "
                        "seconds from the opening of the app, and at least "
                        f"{TOKEN_GRACE_S}. Default: %(default)s.")
    p.add_argument("--no-documents", action="store_true",
                   help="Skip the document PDFs.")
    p.add_argument("--dry-run", action="store_true",
                   help="Walk a live session only: read the account list, "
                        "write it, and stamp the run 'dry-run'. Never signs "
                        "in, under vnc-login too: without a live session it "
                        "exits 6. Not with --fresh.")
    p.add_argument("--debug", action="store_true",
                   help="Capture the sign-in DOM/screenshots into "
                        "--screenshot-dir (for pinning selectors).")
    p.add_argument("--screenshot-dir", type=Path, default=Path("/debug"),
                   help="Where sign-in diagnostics land (outside bronze). "
                        "Default: %(default)s.")
    cli.add_standard_args(p, verb="download", full_history=True)
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cli.configure_logging(args.verbose or args.debug)
    if args.fresh and (args.check or args.dry_run):
        log.error("--fresh cannot be combined with --%s (it walks the stored "
                  "session only, and never wipes the profile).",
                  "check" if args.check else "dry-run")
        return cli.EXIT_USAGE
    if args.check:
        return run_check(args)
    if args.bronze_dir is None:
        log.error("--bronze-dir is required to sign in: the sign-in serves "
                  "the fetch (the download verb passes /data).")
        return cli.EXIT_USAGE
    return run_login_and_fetch(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
