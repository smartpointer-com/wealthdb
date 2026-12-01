"""Tests for `download.py --check`, the credential probe behind `fred
login --check`.

FRED mints no session — the API key is the credential — so the fleet's
"probe the stored session without minting a new one" contract becomes the
cheapest possible authenticated read. The network call is mocked out: these
assert the probe's verdict mapping, not FRED's behaviour. A key that is
merely *present* must not pass; only one FRED accepts does.
"""
from __future__ import annotations

import http.client
import logging
import urllib.error
import urllib.request

import pytest
from collectorkit import cli

import download


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://api.stlouisfed.org/fred/series/observations",
        code=code, msg="synthetic", hdrs=None, fp=None,
    )


def test_check_parses_and_needs_no_bronze_dir():
    # A probe writes nothing, so --bronze-dir (required for a real download)
    # must not be required for it.
    args = download.parse_args(["--check"])
    assert args.check is True
    assert args.bronze_dir is None


def test_the_key_takes_no_flag(capsys):
    # A secret on the command line shows in `ps` and the shell history.
    with pytest.raises(SystemExit):
        download.parse_args(["--api-key", "SYNTHETIC"])
    assert "--api-key" in capsys.readouterr().err


def test_a_missing_key_names_its_variable():
    with pytest.raises(SystemExit) as caught:
        download.main(["--check"])
    assert str(caught.value) == ("Missing credential: set FRED_API_KEY in "
                                 "the env file.")


def test_bare_download_still_requires_bronze_dir(monkeypatch):
    # The probe's relaxation of --bronze-dir must not leak into the download
    # path.
    monkeypatch.setenv("FRED_API_KEY", "SYNTHETIC")
    with pytest.raises(SystemExit):
        download.main([])


def test_accepted_key_returns_zero(monkeypatch):
    seen = {}

    def fake_fetch(base_url, series_id, api_key, start, end, timeout=90):
        seen.update(series=series_id, key=api_key, days=(end - start).days)
        return {"observations": [{"date": "2026-01-02", "value": "1.05"}]}

    monkeypatch.setattr(download, "fetch_observations", fake_fetch)
    assert download._check_credential("https://example.invalid", "SYNTHETIC") == 0
    # Probes one real series over a short window — never a full backfill.
    assert seen["series"] in download.FX_SERIES
    assert seen["key"] == "SYNTHETIC"
    assert seen["days"] <= 31


@pytest.mark.parametrize("code", download.REFUSED)
def test_a_refused_key_is_dead(monkeypatch, code):
    # FRED answers a bad key with 400 + an error_message body. This is the
    # case a presence-only check would miss.
    monkeypatch.setattr(download, "fetch_observations",
                        lambda *a, **k: (_ for _ in ()).throw(_http_error(code)))
    assert download._check_credential("https://example.invalid",
                                      "BAD") == cli.EXIT_FAILED == 1


@pytest.mark.parametrize("code", [404, 429, 500, 503])
def test_another_http_status_gives_no_verdict(monkeypatch, code):
    # A rate limit or a fault on FRED's side says nothing about the key.
    monkeypatch.setattr(download, "fetch_observations",
                        lambda *a, **k: (_ for _ in ()).throw(_http_error(code)))
    assert download._check_credential("https://example.invalid",
                                      "SYNTHETIC") == cli.EXIT_NO_VERDICT == 3


@pytest.mark.parametrize("error", [
    urllib.error.URLError("no route"),
    TimeoutError("timed out"),
    http.client.IncompleteRead(b"{", 10),
])
def test_no_answer_gives_no_verdict(monkeypatch, error):
    monkeypatch.setattr(download, "fetch_observations",
                        lambda *a, **k: (_ for _ in ()).throw(error))
    assert download._check_credential("https://example.invalid",
                                      "SYNTHETIC") == cli.EXIT_NO_VERDICT


@pytest.mark.parametrize("answer", [
    ValueError("Expecting value: line 1 column 1 (char 0)"),
    ["not", "an", "object"],
    {"error_message": "Bad Request."},
])
def test_an_answer_of_another_shape_gives_no_verdict(monkeypatch, answer):
    # A proxy's HTML page, a bare list or a 200 that is no observations
    # document is no verdict, and no crash.
    def fetch(*a, **k):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(download, "fetch_observations", fetch)
    assert download._check_credential("https://example.invalid",
                                      "SYNTHETIC") == cli.EXIT_NO_VERDICT


def test_main_check_without_an_answer_exits_no_verdict(monkeypatch):
    # Through the real transport: urlopen finds no route.
    def urlopen(req, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("FRED_API_KEY", "SYNTHETIC")
    assert download.main(["--check"]) == cli.EXIT_NO_VERDICT


def test_main_check_probes_and_writes_nothing(monkeypatch, tmp_path):
    # Run from an empty dir, so a stray relative write would land in it.
    monkeypatch.chdir(tmp_path)
    calls = []
    monkeypatch.setattr(download, "fetch_observations",
                        lambda *a, **k: calls.append(a) or {"observations": []})
    monkeypatch.setenv("FRED_API_KEY", "SYNTHETIC")
    rc = download.main(["--check"])
    assert rc == 0
    assert len(calls) == 1          # exactly one probe request
    assert not list(tmp_path.iterdir())


def test_check_refuses_a_malformed_base_url_without_showing_the_key(
        monkeypatch, capsys, caplog):
    # urllib's error for a URL with no scheme quotes it whole, api_key
    # included. The probe refuses it at argument parsing, before any
    # request is built.
    requests = []
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: requests.append(req))
    monkeypatch.setenv("FRED_API_KEY", "SYNTHETIC_KEY")
    with caplog.at_level(logging.DEBUG), pytest.raises(SystemExit) as caught:
        download.main(["--check", "--base-url", "api.example.invalid/x"])
    assert caught.value.code != 0
    assert requests == []
    out = capsys.readouterr()
    assert "--base-url" in out.err
    assert "SYNTHETIC_KEY" not in out.out + out.err + caplog.text


# --- --env-file (credentials for a direct download.py run) ------------------

def test_env_file_is_sourced_before_the_credential_resolves(tmp_path,
                                                            monkeypatch):
    # The wrapper already sources <secrets>/fred.env; --env-file is what makes
    # a direct `download.py` run work, so it must land before resolution.
    env = tmp_path / "fred.env"
    env.write_text("FRED_API_KEY=FROM_FILE\n")
    seen = {}
    monkeypatch.setattr(download, "fetch_observations",
                        lambda base, sid, key, s, e, timeout=90:
                        seen.update(key=key) or {"observations": []})
    assert download.main(["--check", "--env-file", str(env)]) == 0
    assert seen["key"] == "FROM_FILE"


def test_env_file_env_var_is_honoured(tmp_path, monkeypatch):
    env = tmp_path / "fred.env"
    env.write_text("FRED_API_KEY=FROM_ENV_VAR_FILE\n")
    monkeypatch.setenv("FRED_ENV_FILE", str(env))
    seen = {}
    monkeypatch.setattr(download, "fetch_observations",
                        lambda base, sid, key, s, e, timeout=90:
                        seen.update(key=key) or {"observations": []})
    assert download.main(["--check"]) == 0
    assert seen["key"] == "FROM_ENV_VAR_FILE"


def test_env_file_is_read_by_bash_like_the_wrappers_source(tmp_path,
                                                          monkeypatch):
    # The wrapper sources the same file through bash. A value with a
    # comment or a reference must read the same here, or the direct run
    # would overwrite the wrapper's key with another one.
    # Set first, so the fixture restores it after the file writes over it.
    monkeypatch.setenv("FRED_PART", "inherited")
    env = tmp_path / "fred.env"
    env.write_text("FRED_PART=SYNTHETIC\n"
                   'export FRED_API_KEY="${FRED_PART}_KEY"  # note\n')
    seen = {}
    monkeypatch.setattr(download, "fetch_observations",
                        lambda base, sid, key, s, e, timeout=90:
                        seen.update(key=key) or {"observations": []})
    assert download.main(["--check", "--env-file", str(env)]) == 0
    assert seen["key"] == "SYNTHETIC_KEY"


def test_env_file_wins_over_the_inherited_key(tmp_path, monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "INHERITED")
    env = tmp_path / "fred.env"
    env.write_text("FRED_API_KEY=FROM_FILE\n")
    seen = {}
    monkeypatch.setattr(download, "fetch_observations",
                        lambda base, sid, key, s, e, timeout=90:
                        seen.update(key=key) or {"observations": []})
    assert download.main(["--check", "--env-file", str(env)]) == 0
    assert seen["key"] == "FROM_FILE"


def test_env_file_with_a_syntax_error_never_shows_its_line(tmp_path):
    # bash quotes the offending line; that line may hold the key.
    env = tmp_path / "fred.env"
    env.write_text("FRED_API_KEY=SYNTHETIC-VALUE)x\n")
    with pytest.raises(SystemExit) as caught:
        download.main(["--check", "--env-file", str(env)])
    assert "at line 1" in str(caught.value)
    assert "SYNTHETIC-VALUE" not in str(caught.value)


def test_missing_env_file_is_an_error(tmp_path, monkeypatch):
    # A file that was asked for but isn't there must fail loudly rather than
    # falling back to whatever the ambient environment happens to hold.
    monkeypatch.setenv("FRED_API_KEY", "AMBIENT")
    with pytest.raises(SystemExit):
        download.main(["--check", "--env-file", str(tmp_path / "nope.env")])
