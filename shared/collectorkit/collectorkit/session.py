"""Session-state persistence shared by collectors that keep a JSON state
file (cookies, tokens, CSRF metadata). Provides atomic write + chmod
0o600 + an ISO-UTC timestamp helper, and the HTTP statuses that tell a
session probe the server has ended the session.

The state file is the keys-to-the-kingdom (it lets the next run skip
MFA); mode is never wider than 0o600.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

# Owner-only read/write. Never widen for state files.
STATE_FILE_MODE = 0o600

# The answers of a server that has ended a session, to a probe of a page
# only a session reaches: a redirect back to the sign-in, or a 401 or 403.
# A probe reads one of them as a dead session, and any answer that is
# neither this nor the page's own as no verdict.
SESSION_REFUSED = frozenset({301, 302, 303, 307, 308, 401, 403})


def iso_now() -> str:
    """UTC ISO-8601 timestamp at second precision (the collectors'
    convention for `saved_at` / `minted_at` / `creation_timestamp`)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def save_state(path: Path, payload: dict | list, mode: int = STATE_FILE_MODE,
               indent: int = 2, sync: bool = False) -> None:
    """Atomically write `payload` as JSON to `path`, then chmod.

    A sibling `.tmp` file is written and chmodded *before* rename so the
    target's mode never widens past `mode`. Parent dirs are created.
    `sync` is for a credential that cannot be fetched again: the file's
    bytes reach the disk before the rename, and its folder after it.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=indent), encoding="utf-8")
    tmp.chmod(mode)
    if sync:
        _sync(tmp)
    tmp.replace(path)
    if sync:
        try:
            _sync(path.parent)
        except OSError as exc:
            # The file is in place, and some filesystems sync no folder.
            log.warning("could not sync %s: %s", path.parent, exc)


def _sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def load_state(path: Path) -> dict | None:
    """Read JSON from `path`. Returns None if missing or unparseable —
    callers treat both as "no usable state, do a fresh login"."""
    path = Path(path)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("could not read state file %s: %s", path, exc)
        return None


def secure_file(path: Path, mode: int = STATE_FILE_MODE) -> bool:
    """Best-effort chmod for files written by external libraries
    (Playwright `storage_state`, schwab-py's token file). Returns True
    on success, False on a platform that doesn't honor POSIX modes."""
    try:
        os.chmod(path, mode)
        return True
    except OSError as exc:
        log.warning("could not chmod 0%o on %s: %s", mode, path, exc)
        return False
