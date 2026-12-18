"""The Trader API client built from the stored token file.

`download` and `login --check` build it the same way. schwab-py gets
the token bundle from the file, refreshes the 30-minute access token
from the 7-day refresh token when a request needs one, and hands the
refreshed bundle back to be written. No browser, no MFA. Both explain an
OAuth rejection the same way too.

The file is read and written here, not by schwab-py. Its own writer
truncates the file and writes in place, so a run killed inside a refresh
leaves half a bundle. Every write here is a new file of mode 0600 renamed
over the old one (:func:`token_writer`), and a file that holds no bundle
is one error to catch (:class:`TokenFileError`).

schwab-py and authlib are imported lazily, so `--help` works on a
checkout without dependencies. login.py runs in the container and
imports this module too.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from collectorkit import session


class TokenFileError(Exception):
    """The token file holds no token bundle: it does not parse, or it is
    not the `{"creation_timestamp": …, "token": {…}}` object schwab-py
    keeps. Only a new `login` writes a good one."""


def read_token_file(token_path: Path) -> dict:
    """The token bundle in the file at `token_path`, as schwab-py keeps
    it. Raises :class:`TokenFileError` for a file that cannot be read or
    holds no bundle. The message names the fault and never the content."""
    try:
        bundle = json.loads(Path(token_path).read_bytes())
    except (OSError, ValueError) as exc:
        raise TokenFileError(
            f"{token_path} cannot be read as JSON "
            f"({type(exc).__name__})") from exc
    if (not isinstance(bundle, dict)
            or not isinstance(bundle.get("token"), dict)
            or not isinstance(bundle.get("creation_timestamp"), (int, float))):
        raise TokenFileError(f"{token_path} holds no token bundle")
    return bundle


def token_writer(token_path: Path):
    """schwab-py's token_write_func for the file at `token_path`: the
    bundle goes to a sibling file of mode 0600 that then replaces the
    token file in one rename. The file is never truncated, so it holds a
    whole bundle at every moment, and the refresh token is never
    world-readable."""
    def _write(token, *args, **kwargs):
        session.save_state(token_path, token, indent=None)
    return _write


def explain_token_file_failure(err: TokenFileError) -> str:
    """What to print for a token file that holds no bundle, with the
    command that writes a new one."""
    return (f"The token file cannot be read: {err}.\n"
            "Fix: mint a new one with "
            f"`{os.environ.get('WEALTHDB_COLLECT', 'wealthdb collect')} "
            "schwab-api login`.")


def client_secret() -> str:
    """The OAuth app's Client Secret, from SCHWAB_CLIENT_SECRET alone.
    It takes no command-line flag: a secret there leaks into `ps` and
    the shell history."""
    secret = os.environ.get("SCHWAB_CLIENT_SECRET")
    if not secret:
        raise SystemExit("Missing credential: set SCHWAB_CLIENT_SECRET in "
                         "the env file.")
    return secret


def client_from_token_file(token_path: Path, client_id: str,
                           client_secret: str):
    """A schwab-py client on the token file at `token_path`.

    schwab-py's `api_key` / `app_secret` parameters take the OAuth
    Client ID and Client Secret that Schwab issues in its developer
    portal; the names do not match Schwab's own terms. Building the
    client or making its first request can force a token refresh, which
    is where an expired or revoked refresh token surfaces as one of
    :func:`oauth_error_types`. A file that holds no bundle raises
    :class:`TokenFileError`.

    The client is schwab-py's own `client_from_token_file` with the
    file access swapped: the same bundle goes in, and a refresh writes
    the same bundle shape back (:func:`token_writer`).
    """
    try:
        import schwab
    except ImportError:
        raise SystemExit(
            "schwab-py is not installed. Run: pip install -r requirements.txt"
        ) from None
    return schwab.auth.client_from_access_functions(
        client_id, client_secret,
        lambda: read_token_file(token_path), token_writer(token_path))


def oauth_error_types() -> tuple[type, ...]:
    """authlib OAuth error classes to catch, or () if authlib is absent
    (it ships transitively with schwab-py)."""
    types: list[type] = []
    try:
        from authlib.integrations.base_client.errors import OAuthError
        types.append(OAuthError)
    except ImportError:
        pass
    try:
        from authlib.oauth2.rfc6749.errors import OAuth2Error
        types.append(OAuth2Error)
    except ImportError:
        pass
    return tuple(types)


def explain_token_failure(err: Exception) -> str:
    """Turn an authlib OAuth refresh failure into an actionable message.

    `str(err)` carries Schwab's OAuth response (e.g. invalid_grant /
    'Refresh token is invalid, expired or revoked') — a generic OAuth
    error with no account data, safe to surface verbatim."""
    detail = str(err).strip()
    lines = [
        "Schwab rejected the stored OAuth token — cannot authenticate.",
        f"  Schwab said: {detail}",
    ]
    if "invalid_client" in detail.lower():
        lines.append(
            "This is a client-credential problem, not the token: check "
            "SCHWAB_CLIENT_ID / SCHWAB_CLIENT_SECRET (or --client-id)."
        )
    else:
        lines += [
            "The refresh token has expired or been revoked. Schwab refresh "
            "tokens live 7 days from the last interactive login and cannot "
            "be renewed programmatically.",
            "Fix: mint a new one with "
            f"`{os.environ.get('WEALTHDB_COLLECT', 'wealthdb collect')} schwab-api login`.",
        ]
    return "\n".join(lines)
