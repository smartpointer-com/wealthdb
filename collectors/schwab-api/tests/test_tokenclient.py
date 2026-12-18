"""The token file: read and written here, not by schwab-py.

A refresh writes the same bundle schwab-py's own writer does, with mode
0600 and in one rename, and a file that holds no bundle is one error
that `download` and `login --check` both explain. The real schwab-py
builds the clients; no request leaves the process. Synthetic tokens
only.
"""
from __future__ import annotations

import json
import stat
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _tokenclient  # noqa: E402

CLIENT_ID = "synthetic-client-id"
CLIENT_SECRET = "synthetic-client-secret"


def _bundle() -> dict:
    """A bundle in the shape schwab-py keeps: the token and the time the
    sign-in minted it."""
    now = int(time.time())
    return {
        "creation_timestamp": now - 3600,
        "token": {
            "access_token": "synthetic-access",
            "refresh_token": "synthetic-refresh",
            "token_type": "Bearer",
            "scope": "api",
            "expires_in": 1800,
            "expires_at": now + 1800,
            "id_token": "synthetic-id-token",
        },
    }


def _refreshed() -> dict:
    token = dict(_bundle()["token"])
    token.update(access_token="synthetic-access-2",
                 expires_at=int(time.time()) + 3600)
    return token


def test_the_writer_is_owner_only_from_the_first_write(tmp_path):
    """The bundle schwab-py hands the writer lands at mode 0600, replacing
    a wider file left at the same path, and reads back as written."""
    token_path = tmp_path / "token.json"
    token_path.write_text("{}", encoding="utf-8")
    token_path.chmod(0o644)
    bundle = _bundle()
    _tokenclient.token_writer(token_path)(bundle, refresh_token="x")
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    assert json.loads(token_path.read_text(encoding="utf-8")) == bundle
    assert [p.name for p in tmp_path.iterdir()] == ["token.json"]


def test_a_file_schwab_py_wrote_is_read_unchanged(tmp_path):
    # schwab-py's own writer is json.dump of the bundle. A file it wrote
    # is read as it stands.
    path = tmp_path / "token.json"
    with path.open("w") as f:
        json.dump(_bundle(), f)
    assert _tokenclient.read_token_file(path) == json.loads(path.read_text())


def test_a_refresh_writes_the_bundle_schwab_py_writes(tmp_path):
    """The same file read by schwab-py's own client and by this one
    gives the same token, and the refresh callback authlib calls writes
    the same bundle through both."""
    auth = pytest.importorskip("schwab.auth")
    theirs, ours = tmp_path / "theirs.json", tmp_path / "ours.json"
    bundle = _bundle()
    for path in (theirs, ours):
        path.write_text(json.dumps(bundle), encoding="utf-8")

    their_client = auth.client_from_token_file(
        str(theirs), CLIENT_ID, CLIENT_SECRET)
    our_client = _tokenclient.client_from_token_file(
        ours, CLIENT_ID, CLIENT_SECRET)
    assert dict(our_client.session.token) == dict(their_client.session.token)

    refreshed = _refreshed()
    their_client.session.update_token(dict(refreshed),
                                      refresh_token="synthetic-refresh")
    our_client.session.update_token(dict(refreshed),
                                    refresh_token="synthetic-refresh")
    written = json.loads(ours.read_text(encoding="utf-8"))
    assert written == json.loads(theirs.read_text(encoding="utf-8"))
    assert written == {"creation_timestamp": bundle["creation_timestamp"],
                       "token": refreshed}
    assert stat.S_IMODE(ours.stat().st_mode) == 0o600
    # The refreshed file is read again as it was written.
    assert _tokenclient.read_token_file(ours) == written


@pytest.mark.parametrize("text", [
    '{"creation_timestamp": 1700000000, "token": {"access_tok',
    "",
    "[]",
    '{"token": {"access_token": "synthetic"}}',
    '{"creation_timestamp": 1700000000, "token": "synthetic"}',
], ids=["truncated", "empty", "a list", "no timestamp", "no token object"])
def test_a_file_without_a_bundle_is_a_token_file_error(tmp_path, text):
    path = tmp_path / "token.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(_tokenclient.TokenFileError) as caught:
        _tokenclient.read_token_file(path)
    # The message names the file and the fault, never the content.
    assert str(path) in str(caught.value)
    assert "synthetic" not in str(caught.value)
    assert "access_tok" not in str(caught.value)


TRUNCATED = '{"creation_timestamp": 1700000000, "token": {"refresh_tok'


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setenv("SCHWAB_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("SCHWAB_CLIENT_SECRET", CLIENT_SECRET)


def test_download_on_a_damaged_file_names_the_login(tmp_path, credentials):
    pytest.importorskip("schwab.auth")
    import download

    token = tmp_path / "token.json"
    token.write_text(TRUNCATED, encoding="utf-8")
    dest = tmp_path / "bronze"
    dest.mkdir()
    with pytest.raises(SystemExit) as caught:
        download.main(["--token-path", str(token), "--bronze-dir", str(dest),
                       "--no-instruments"])
    message = str(caught.value)
    assert "The token file cannot be read" in message
    assert "schwab-api login" in message
    assert "refresh_tok" not in message
    # The file is left as it was, for a new login to replace.
    assert token.read_text(encoding="utf-8") == TRUNCATED


def test_check_on_a_damaged_file_asks_for_a_login(tmp_path, credentials,
                                                  monkeypatch, capsys):
    """A file that holds no token is no token: exit 1, which asks for a
    sign-in, never 3, which is no verdict."""
    pytest.importorskip("schwab.auth")
    import login

    monkeypatch.setattr(login, "_ENV_FILE_SETS", ())
    monkeypatch.delenv("SCHWAB_API_ENV_FILE", raising=False)
    token = tmp_path / "token.json"
    token.write_text(TRUNCATED, encoding="utf-8")
    assert login.main(["--check", "--token-path", str(token)]) == 1
    out = capsys.readouterr().out
    assert "The token file cannot be read" in out
    assert "schwab-api login" in out
    assert "did not answer" not in out
