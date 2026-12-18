"""Shared CLI helpers: logging format, the guard that keeps a credential
out of what the process prints, common flags, the unified date-window
contract every collector exposes, the second-factor dialog a sign-in
reads from the person at the terminal, and where a collector's own
settings file lives and how it is read.

There is exactly ONE window flag, `--lookback`, and it takes either a
named preset (`4w`, `1y`, `all`, …) or an ISO date (`2020-01-01`). It
names a single starting point; the window always runs from there to
today, and everything the source offers inside it — transactions,
documents, snapshots — is fetched. There is no upper-bound flag and no
per-facet window: a collector either covers the window or says so.

`add_standard_args(verb="download")` adds the flag; `resolve_lookback`
turns it into a concrete `(since, until)` pair."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from collectorkit import redact

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

# A download's or a session probe's exit status, one meaning each, so a
# caller can tell a run that needs a person from one that failed. 2 stays
# argparse's usage error. 5 is left out: fred, curves and ecb give it to
# a download that fetched nothing usable. The vocabulary does not cover a
# full login: the ubs-web, schwab-api and schwab-web logins give 4 to 8
# their own sign-in failures.
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
# A probe that could not tell: it could not run (no browser, no network),
# or its answer was neither alive nor refused (a 5xx, a page that is
# neither the site nor its sign-in). No verdict on the session either way.
EXIT_NO_VERDICT = 3
# A download whose phases ran but came back short: a phase it attempted
# returned less than it should have.
EXIT_SHORT = 4
# A person has to sign in first: there is no session, or it is dead.
EXIT_NEEDS_PERSON = 6


def default_data_root() -> Path:
    """The default wealthdb data root for host-side collectors when no
    --data-dir / --bronze-dir / --silver-db flag is given: the XDG data dir
    ($XDG_DATA_HOME/wealthdb, falling back to ~/.local/share/wealthdb per
    the XDG Base Directory spec). The wrappers normally pass an explicit
    path (which also honors WEALTHDB_DATA_ROOT); this is the bare
    fallback for direct script invocation. Append the collector name,
    e.g. ``cli.default_data_root() / "schwab-api"``.
    """
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "wealthdb"


class ConfigError(Exception):
    """A collector's settings file exists and cannot be used. `str()`
    names the file."""


def config_path(name: str) -> Path:
    """Where the collector `name` keeps its own settings: `<name>.cfg` in
    $XDG_CONFIG_HOME, else in ~/.config. The file holds settings, never a
    credential."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / f"{name}.cfg"


def read_config_object(path: Path, known_keys) -> dict | None:
    """The JSON object a settings file holds, or None when there is no
    file. The file is read as data, so nothing in it runs. A file that
    cannot be read, does not parse, is not an object, or names a key
    outside `known_keys` raises ConfigError: a typo must not pass for a
    setting that is off. `known_keys` are listed in the error in the
    order given. The values are the caller's to check."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ConfigError(f"{path} cannot be read: {e}") from e
    try:
        # From bytes, so a file in no Unicode encoding is a JSON error too.
        doc = json.loads(raw)
    except ValueError as e:
        raise ConfigError(f"{path} is not valid JSON: {e}") from e
    if not isinstance(doc, dict):
        raise ConfigError(f"{path} must hold a JSON object.")
    unknown = sorted(set(doc) - set(known_keys))
    if unknown:
        raise ConfigError(f"{path} names settings this collector does not "
                          f"know: {', '.join(unknown)}. It knows: "
                          f"{', '.join(known_keys)}.")
    return doc

# The convention for "fetch the recent N days" everywhere. 90 days is
# narrow enough that a forgotten flag doesn't silently trigger a
# multi-year backfill; a fleet-wide --lookback widens uniformly.
DEFAULT_LOOKBACK_DAYS = 90

# Named lookback shortcuts. Value is the number of days from today.
# "all" is ~30 years rather than a literal "no floor" sentinel: it's
# wider than any realistic Swiss / US retail brokerage history, and
# keeps callers using plain ``date`` arithmetic instead of having to
# special-case a date.min throughout the loader code.
LOOKBACK_PRESETS: dict[str, int] = {
    "1w": 7,
    "4w": 28,
    "3m": 90,
    "6m": 180,
    "1y": 365,
    "2y": 730,
    "5y": 1825,
    "all": 365 * 30,
}

LOOKBACK_CHOICES = list(LOOKBACK_PRESETS.keys())


# Set once guard_errors has installed its hooks.
_GUARDED = False


def configure_logging(verbose: bool = False) -> None:
    """Set up root logging with the shared collector format, and the
    guard that keeps a credential out of every error and log line it
    prints (guard_errors)."""
    guard_errors()
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format=LOG_FORMAT,
    )


def guard_errors() -> None:
    """Keep a credential out of every error and log line the process
    prints.

    A Playwright error carries a call log that repeats the request's
    headers: the bearer, the API key, the whole cookie jar
    (redact.safe_error). The guard cleans:

    - an error that ends the process, in the main thread or another;
    - every log record: its message, each of its arguments (an exception
      among them) and its `exc_info`.

    Each loses its call log, and each URL in it has its secret parameters
    masked. A format string with arguments keeps its URLs as written,
    unless it holds a call log itself. Text with neither a call log nor a
    URL secret prints exactly as before. Calling it again changes nothing.
    configure_logging calls it; a collector that sets up logging on its
    own calls it first."""
    global _GUARDED
    if _GUARDED:
        return
    _GUARDED = True
    previous_hook = sys.excepthook

    def excepthook(kind, exc, tb):
        if exc is not None and redact.leaks(exc):
            sys.stderr.write(redact.safe_traceback(exc))
        else:
            previous_hook(kind, exc, tb)

    sys.excepthook = excepthook
    previous_thread_hook = threading.excepthook

    def thread_excepthook(args):
        if args.exc_value is not None and redact.leaks(args.exc_value):
            name = getattr(args.thread, "name", "?")
            sys.stderr.write(f"Exception in thread {name}:\n"
                             + redact.safe_traceback(args.exc_value))
        else:
            previous_thread_hook(args)

    threading.excepthook = thread_excepthook

    def clean(value):
        if isinstance(value, BaseException):
            text = str(value)
            safe = redact.safe_text(text)
            return safe if safe != text else value
        if isinstance(value, str):
            return redact.safe_text(value)
        return value

    previous_factory = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = previous_factory(*args, **kwargs)
        if isinstance(record.args, tuple):
            record.args = tuple(clean(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: clean(v) for k, v in record.args.items()}
        # A format string with arguments keeps its URLs as written: masking
        # one could take a %s with it. One that holds a call log is
        # rendered first, then cut: the call log can hold a placeholder,
        # and logging would print an argument left over on its own.
        if not (isinstance(record.msg, str) and record.args):
            record.msg = clean(record.msg)
        elif "Call log:" in record.msg:
            try:
                text = record.getMessage()
            except Exception:  # noqa: BLE001
                text = record.msg
            record.msg, record.args = redact.safe_text(text), ()
        exc = record.exc_info[1] if isinstance(record.exc_info, tuple) else None
        if exc is not None and redact.leaks(exc):
            # A formatter prints exc_text when it is set, and only
            # renders exc_info itself when it is not.
            record.exc_text = redact.safe_traceback(exc).rstrip("\n")
        return record

    logging.setLogRecordFactory(factory)


def add_common_args(parser: argparse.ArgumentParser) -> None:
    """Add the flags every collector CLI shares, on any verb.

    ``add_standard_args`` folds this in for the standard verbs; call it
    directly only for a collector-specific verb outside that set (``explore``,
    cointracking's ``fetch-prices``)."""
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="DEBUG-level logging.",
    )


def _add_force_arg(parser: argparse.ArgumentParser, *,
                   always_rebuilds: bool = False) -> None:
    """The standard ``--force`` flag for `load` commands: rebuild the
    silver DB from all bronze.

    A loader on ``collectorkit.loader`` gets it from the frame, which
    builds a fresh silver beside the old one and puts it in place once the
    load returns (``collectorkit.rebuild.rebuild``). Any other loader calls
    ``collectorkit.silver.reset(db_path)`` before the DB is opened.

    ``always_rebuilds=True`` is for a loader that has no incremental path —
    every run already deletes and rebuilds, so ``--force`` cannot change the
    outcome. The flag still parses (the fleet passes it everywhere); only the
    help text differs, the same way ``full_history`` handles a ``--lookback``
    that cannot narrow.
    """
    if always_rebuilds:
        help_text = ("Accepted for fleet uniformity; this collector always "
                     "rebuilds the silver DB from bronze (delete + full "
                     "rebuild), so --force is a documented no-op.")
    else:
        help_text = "Rebuild the silver DB from all bronze."
    parser.add_argument("--force", action="store_true", help=help_text)


LOOKBACK_METAVAR = "PRESET|YYYY-MM-DD"


def lookback_value(raw: str) -> str:
    """argparse ``type`` for ``--lookback``: a named preset or an ISO date.

    Returns the raw string unchanged — :func:`resolve_lookback` turns it
    into a date. Keeping the raw form on the Namespace means a warning can
    echo what was actually typed (``--lookback 4w``, not the date it
    resolved to), and it defers "what is today" to resolve time.
    """
    if raw in LOOKBACK_PRESETS:
        return raw
    try:
        date.fromisoformat(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{raw!r} is neither a named preset "
            f"({', '.join(LOOKBACK_CHOICES)}) nor an ISO date (YYYY-MM-DD)"
        ) from None
    return raw


def _add_lookback_arg(parser: argparse.ArgumentParser) -> None:
    """The one date-window flag, for a collector that can bound its fetch. A
    full-history collector gets :func:`_add_full_download_lookback_arg`
    instead — same flag, help text that says it cannot narrow. Reached via
    ``add_standard_args(verb="download")``.

    The default is deliberately handled in :func:`resolve_lookback` rather
    than as an argparse ``default=``, so a collector can still tell an
    absent flag apart from one that names the default.
    """
    parser.add_argument(
        "--lookback", type=lookback_value, default=None,
        metavar=LOOKBACK_METAVAR,
        help=("How far back to fetch: a named preset "
              f"({', '.join(LOOKBACK_CHOICES)}) or an ISO date "
              "(YYYY-MM-DD). The window runs from there to today and "
              "covers as much of it as the source can bound — a source "
              "whose export has no date filter returns more. 'all' "
              "reaches back 30 years. "
              f"Default: the last {DEFAULT_LOOKBACK_DAYS} days."),
    )


def _today_utc() -> date:
    return datetime.now(timezone.utc).date()


def lookback_start(value: str, *, today: date) -> date:
    """The concrete start date a validated ``--lookback`` value names."""
    if value in LOOKBACK_PRESETS:
        return today - timedelta(days=LOOKBACK_PRESETS[value])
    return date.fromisoformat(value)


def resolve_lookback(args: argparse.Namespace, *,
                     min_days: int = 0) -> tuple[date, date]:
    """Translate ``--lookback`` into the concrete ``(since, until)`` window.

    ``until`` is always today (UTC): the window runs from the requested
    starting point to now, and there is no flag to pull it back. ``since``
    is the ``--lookback`` value resolved against today, or
    ``today - DEFAULT_LOOKBACK_DAYS`` when the flag is absent.

    ``--lookback all`` evaluates to ``today − 30 years`` (wider than any
    realistic Swiss / US retail brokerage history) so loaders never have to
    deal with a sentinel ``date.min``.

    ``min_days`` is the collector's declared ``min_lookback_days``: a
    shorter window starts that many days back instead. ``--lookback`` names
    the least a run covers, so a wider window still honors it.
    """
    today = _today_utc()
    if args.lookback is None:
        since = today - timedelta(days=DEFAULT_LOOKBACK_DAYS)
    else:
        since = lookback_start(args.lookback, today=today)
        if since > today:
            raise SystemExit(
                f"--lookback {args.lookback} starts after today ({since} > {today})"
            )
    return min(since, today - timedelta(days=min_days)), today


def _add_full_download_lookback_arg(parser: argparse.ArgumentParser) -> None:
    """``--lookback`` on a collector that always fetches its full
    history and structurally cannot honor a narrower window.

    A fleet orchestrator forwards ``--lookback`` to every collector's
    ``download``; the ones that can bound their fetch get
    :func:`_add_lookback_arg` + :func:`resolve_lookback`. The ones that
    always pull everything — a passive SPA capture with no server-side date
    filter, a full-history export whose downstream replay needs every row,
    an SFTP drop of whatever the server has queued — use this instead.
    ``--lookback`` is a *lower bound* ("fetch at least this far back"), and
    a full download trivially satisfies any window, so the flag is
    validated (for a clean error on a typo) but only drives a warning via
    :func:`warn_lookback_ignored`; the download is unaffected.
    """
    parser.add_argument(
        "--lookback", type=lookback_value, default=None,
        metavar=LOOKBACK_METAVAR,
        help=("Accepted for fleet uniformity. This collector "
              "always downloads its full history (a superset of any "
              "window); --lookback cannot narrow that, so it is logged "
              "and otherwise ignored."),
    )


def warn_lookback_ignored(lookback: str | None, log: logging.Logger, *,
                          what: str = "its full history") -> None:
    """Warn that a full-download collector (see
    :func:`add_standard_args` with ``full_history=True``) cannot narrow to the
    requested
    ``--lookback``. No-op when ``lookback`` is None. Worded to hold on every
    path — a real download, a ``--dry-run`` walk, or a session probe — since
    it states the collector's nature, not that bytes were fetched this run."""
    if lookback:
        log.warning(
            "--lookback %s cannot narrow this collector — it always fetches "
            "%s (a superset of any window); the flag has no effect.",
            lookback, what)


# ----------------------------------------------------------------------
# The standard argument group
# ----------------------------------------------------------------------
#
# ``add_standard_args`` is the single entry point every collector entry
# script wires in. Defining the standard set in one place makes uniform
# acceptance *structural* — a standard optional flag parses cleanly on every
# collector, it never triggers an argparse "unrecognized arguments" exit 2 —
# rather than a matter of per-collector discipline. It folds the per-concept
# adders above so a collector never wires the standard flags by hand. Only
# ``add_common_args`` stays public, for the collector-specific verbs outside
# STANDARD_VERBS (``explore``, cointracking's ``fetch-prices``).

STANDARD_VERBS = ("login", "download", "load", "prune")


def add_standard_args(parser: argparse.ArgumentParser, *, verb: str,
                      full_history: bool = False,
                      always_rebuilds: bool = False) -> None:
    """Add the standard optional flags that ``verb`` owns to ``parser``.

    Every entry script calls this once so the standard vocabulary is
    accepted uniformly. The set per verb:

      ``download``  ``-v/--verbose`` + ``--lookback``. A full-history
                    collector (``full_history=True``) gets the *same* flag —
                    it parses cleanly everywhere — with help text saying it
                    cannot narrow; :func:`resolve_standard` emits the runtime
                    warning. Pass the same ``full_history`` to both.
      ``load``      ``-v/--verbose`` + ``--force`` (rebuild the silver DB
                    from all bronze). ``always_rebuilds=True``
                    marks a loader with no incremental path, where ``--force``
                    parses but cannot change the outcome.
      ``login``     ``-v/--verbose``.
      ``prune``     ``-v/--verbose`` (the shared prune parser adds its own
                    ``--bronze-dir`` / ``--dry-run`` / ``--min-age-hours``).
    """
    if verb not in STANDARD_VERBS:
        raise ValueError(f"unknown standard verb: {verb!r}")
    add_common_args(parser)
    if verb == "download":
        if full_history:
            _add_full_download_lookback_arg(parser)
        else:
            _add_lookback_arg(parser)
    elif verb == "load":
        _add_force_arg(parser, always_rebuilds=always_rebuilds)


def resolve_standard(args: argparse.Namespace, *, verb: str,
                     full_history: bool = False,
                     log: logging.Logger | None = None,
                     what: str = "its full history",
                     ) -> tuple[date | None, date | None]:
    """Resolve the standard ``download`` window added by
    :func:`add_standard_args`.

    Returns ``(since, until)``.

    - **Bounded** (``full_history=False``): delegates to
      :func:`resolve_lookback`.
    - **Full history** (``full_history=True``): the flag was accepted for
      fleet uniformity but cannot narrow the fetch. Returns
      ``(None, None)`` and, given a ``log``, warns via
      :func:`warn_lookback_ignored` — neither a silent ignore nor an
      argparse reject.

    For any verb other than ``download`` this is a no-op returning
    ``(None, None)`` (a ``load`` / ``login`` / ``prune`` parser has no
    window).
    """
    if verb != "download":
        return None, None
    if not full_history:
        return resolve_lookback(args)
    if log is not None:
        warn_lookback_ignored(args.lookback, log, what=what)
    return None, None


# ---- the person at the terminal --------------------------------------------
#
# A sign-in's second factor is read from a person, the same way everywhere:
# an explicit choice (never a default), a code stripped of the spaces and
# dashes people type, EOF on a piped stdin read as no answer rather than an
# empty one, and the code never logged.


class ChallengeError(RuntimeError):
    """A second-factor challenge cannot be driven from here: nothing usable
    was offered, or the person gave up or gave no usable input."""


def read_choice(prompt: str, n: int, *, input_fn=input, output_fn=print,
                max_attempts: int = 3) -> int:
    """Read a 1..n menu choice, re-prompting on junk, and return its 0-based
    index. There is no default: a login destination is always chosen
    explicitly. Raises ChallengeError after `max_attempts` bad entries or
    on EOF (a piped, non-interactive stdin)."""
    for _ in range(max_attempts):
        try:
            raw = input_fn(prompt).strip()
        except EOFError:
            raise ChallengeError("no input on stdin for the 2FA prompt") from None
        # isdigit alone is true of "²", which int() refuses.
        if raw.isascii() and raw.isdigit() and 1 <= int(raw) <= n:
            return int(raw) - 1
        output_fn(f"  Please enter a number between 1 and {n}.")
    raise ChallengeError(f"no valid selection after {max_attempts} attempts")


def choose_one(items, label, *, heading: str, single: str, input_fn=input,
               output_fn=print):
    """Let the person pick one of `items`, each shown as `label(item)`.

    A lone item is chosen without asking and announced as
    ``f"{single} {label}"``; several are listed under `heading`. The caller
    rejects an empty list with its own reason."""
    if len(items) == 1:
        output_fn(f"{single} {label(items[0])}")
        return items[0]
    output_fn(heading)
    for i, item in enumerate(items, 1):
        output_fn(f"  {i}. {label(item)}")
    return items[read_choice(f"Enter 1-{len(items)}: ", len(items),
                             input_fn=input_fn, output_fn=output_fn)]


def read_code(*, prompt: str = "Code: ", digits: int | None = None,
              exact: bool = False, input_fn=input, output_fn=print,
              max_attempts: int = 3) -> str:
    """Read an all-digit one-time code, spaces and dashes stripped.

    Non-numeric input is re-prompted. A known length, `digits`, is checked
    two ways. With `exact`, a code of another length is re-prompted — for
    an entry control that cannot take one, where a clear message beats a
    half-filled form. Without it the person is told and the code is sent
    as entered, so a provider's length change cannot wedge a login; the
    provider's own check is the final ruling. Never logs the code. Raises
    ChallengeError on repeated invalid input or EOF."""
    for _ in range(max_attempts):
        try:
            raw = input_fn(prompt)
        except EOFError:
            raise ChallengeError("no input on stdin for the one-time code") from None
        code = raw.replace(" ", "").replace("-", "").strip()
        if not (code.isascii() and code.isdigit()):
            output_fn("  The code is all digits — try again.")
            continue
        if digits and len(code) != digits:
            if exact:
                output_fn(f"  The code is {digits} digits "
                          f"(got {len(code)}) — try again.")
                continue
            output_fn(f"  (Note: the code is usually {digits} digits; "
                      "sending it as entered.)")
        return code
    raise ChallengeError(f"no valid code after {max_attempts} attempts")


def prompt_on_stderr(message: str) -> str:
    """Read one line from stdin behind a prompt framed on stderr, so it
    stands out in a busy log, and return it stripped. A Ctrl-C ends the
    prompt's line before propagating."""
    sys.stderr.write("\n" + "=" * 60 + "\n")
    sys.stderr.write(message + "\n> ")
    sys.stderr.flush()
    try:
        line = sys.stdin.readline()
    except KeyboardInterrupt:
        sys.stderr.write("\n")
        raise
    sys.stderr.write("=" * 60 + "\n")
    sys.stderr.flush()
    return line.strip()

