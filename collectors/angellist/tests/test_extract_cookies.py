"""Unit tests for extract_cookies.py.

Builds a synthetic Firefox cookies.sqlite (moz_cookies) and checks the
extraction's tricky bits: host filtering, the millisecond→second expiry
normalization, session-cookie sentinel, sameSite mapping, and the
owner-only write of the jar.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import extract_cookies as ec  # noqa: E402
from collectorkit import cli  # noqa: E402


def build_cookiedb(path):
    c = sqlite3.connect(path)
    c.execute(
        "CREATE TABLE moz_cookies (id INTEGER PRIMARY KEY, host TEXT, name TEXT, "
        "value TEXT, path TEXT, expiry INTEGER, isSecure INTEGER, isHttpOnly INTEGER, "
        "sameSite INTEGER)")
    rows = [
        # angellist, millisecond expiry (13-digit), Lax, httpOnly+secure
        (".angellist.com", "_angellist_v2", "sess", "/", 1783326718663, 1, 1, 1),
        # angellist, Strict, secure
        ("venture.angellist.com", "last-login-brand", "b", "/", 1815466977000, 1, 0, 2),
        # angellist, session cookie (expiry 0 -> -1); sameSite None + secure -> stays None
        (".angellist.com", "session_only", "s", "/", 0, 1, 1, 0),
        # non-angellist host -> filtered out
        ("example.com", "other", "y", "/", 1800000000000, 0, 0, 1),
    ]
    c.executemany(
        "INSERT INTO moz_cookies (host,name,value,path,expiry,isSecure,isHttpOnly,sameSite) "
        "VALUES (?,?,?,?,?,?,?,?)", rows)
    c.commit()
    c.close()


def test_extract(tmp_path):
    db = tmp_path / "cookies.sqlite"
    build_cookiedb(db)
    cookies = ec.extract(db, "angellist")
    by = {c["name"]: c for c in cookies}

    # only angellist hosts; example.com dropped
    assert set(by) == {"_angellist_v2", "last-login-brand", "session_only"}

    # millisecond expiry normalized to seconds
    assert by["_angellist_v2"]["expires"] == 1783326718
    assert by["last-login-brand"]["expires"] == 1815466977
    # session cookie (expiry 0) -> -1 sentinel
    assert by["session_only"]["expires"] == -1

    # sameSite mapping
    assert by["_angellist_v2"]["sameSite"] == "Lax"
    assert by["last-login-brand"]["sameSite"] == "Strict"
    # None + secure stays None (Playwright requires secure for None)
    assert by["session_only"]["sameSite"] == "None"

    # flags + domain
    assert by["_angellist_v2"]["httpOnly"] is True
    assert by["_angellist_v2"]["secure"] is True
    assert by["last-login-brand"]["httpOnly"] is False
    assert by["_angellist_v2"]["domain"] == ".angellist.com"
    assert by["_angellist_v2"]["path"] == "/"


def test_no_match(tmp_path):
    db = tmp_path / "cookies.sqlite"
    build_cookiedb(db)
    assert ec.extract(db, "nonexistent-host") == []


# --- the --require-valid fast path (login reuses a still-valid session) ---

def _db_with(path, name, expiry_ms):
    """A cookies.sqlite holding a single angellist cookie (Firefox stores
    expiry in milliseconds; extract() normalizes)."""
    c = sqlite3.connect(path)
    c.execute(
        "CREATE TABLE moz_cookies (id INTEGER PRIMARY KEY, host TEXT, name TEXT, "
        "value TEXT, path TEXT, expiry INTEGER, isSecure INTEGER, isHttpOnly INTEGER, "
        "sameSite INTEGER)")
    c.execute(
        "INSERT INTO moz_cookies (host,name,value,path,expiry,isSecure,isHttpOnly,sameSite) "
        "VALUES (?,?,?,?,?,?,?,?)", (".angellist.com", name, "tok", "/", expiry_ms, 1, 1, 1))
    c.commit()
    c.close()


def test_has_valid_session():
    now = int(time.time())
    assert ec.has_valid_session([{"name": "_angellist_v2", "expires": now + 86400}])
    assert ec.has_valid_session([{"name": "_angellist_v2", "expires": -1}])
    assert not ec.has_valid_session([{"name": "_angellist_v2", "expires": now - 86400}])
    assert not ec.has_valid_session([{"name": "other", "expires": now + 86400}])


def test_require_valid_live_session(tmp_path):
    db, out = tmp_path / "cookies.sqlite", tmp_path / "out.json"
    _db_with(db, "_angellist_v2", (int(time.time()) + 30 * 86400) * 1000)
    assert ec.main(["--db", str(db), "--out", str(out), "--require-valid"]) == 0
    assert "_angellist_v2" in {c["name"] for c in json.loads(out.read_text())}


def test_require_valid_expired(tmp_path):
    db, out = tmp_path / "cookies.sqlite", tmp_path / "out.json"
    _db_with(db, "_angellist_v2", (int(time.time()) - 86400) * 1000)
    assert ec.main(["--db", str(db), "--out", str(out), "--require-valid"]) == cli.EXIT_NEEDS_PERSON
    assert not out.exists()          # output left untouched on a stale session


def test_require_valid_missing_session_cookie(tmp_path):
    db, out = tmp_path / "cookies.sqlite", tmp_path / "out.json"
    _db_with(db, "other", (int(time.time()) + 86400) * 1000)
    assert ec.main(["--db", str(db), "--out", str(out), "--require-valid"]) == cli.EXIT_NEEDS_PERSON
    assert not out.exists()


def test_require_valid_no_profile(tmp_path):
    db, out = tmp_path / "absent.sqlite", tmp_path / "out.json"
    assert ec.main(["--db", str(db), "--out", str(out), "--require-valid"]) == cli.EXIT_NEEDS_PERSON


def test_require_valid_unreadable_db_is_no_verdict(tmp_path):
    # A DB that is there but cannot be read says nothing about the
    # session: no verdict, and the jar is left as it is.
    db, out = tmp_path / "cookies.sqlite", tmp_path / "out.json"
    db.write_bytes(b"not a database, " * 64)
    assert ec.main(["--db", str(db), "--out", str(out), "--require-valid"]) == cli.EXIT_NO_VERDICT
    assert not out.exists()


def test_an_unreadable_db_after_a_login_fails(tmp_path):
    db, out = tmp_path / "cookies.sqlite", tmp_path / "out.json"
    db.write_bytes(b"not a database, " * 64)
    assert ec.main(["--db", str(db), "--out", str(out)]) == cli.EXIT_FAILED
    assert not out.exists()


def test_the_jar_is_written_owner_only_in_place_of_the_old_one(tmp_path):
    # The jar replaces an older, wider-moded one whole: 0600, the new
    # cookies only, and no tmp file left beside it.
    db, out = tmp_path / "cookies.sqlite", tmp_path / "out.json"
    _db_with(db, "_angellist_v2", (int(time.time()) + 30 * 86400) * 1000)
    out.write_text('[{"name": "stale"}]')
    out.chmod(0o644)
    assert ec.main(["--db", str(db), "--out", str(out)]) == 0
    assert out.stat().st_mode & 0o777 == 0o600
    assert {c["name"] for c in json.loads(out.read_text())} == {"_angellist_v2"}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cookies.sqlite",
                                                          "out.json"]


def test_a_login_that_did_not_finish_keeps_the_old_jar(tmp_path, caplog):
    # Firefox closed before the sign-in: the site's anonymous cookies, no
    # session cookie, or an expired one.
    for name, expiry in (("last-login-brand", time.time() + 86400),
                         ("_angellist_v2", time.time() - 86400)):
        db, out = tmp_path / f"{name}.sqlite", tmp_path / f"{name}.json"
        _db_with(db, name, int(expiry) * 1000)
        out.write_text('[{"name": "kept"}]')
        assert ec.main(["--db", str(db), "--out", str(out)]) == cli.EXIT_FAILED
        assert out.read_text() == '[{"name": "kept"}]'
    assert "the sign-in did not finish" in caplog.text
