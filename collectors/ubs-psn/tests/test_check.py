"""Tests for `download.py --check`, the credential probe behind `ubs-psn
login --check`.

PSN mints no session — the RSA key is the credential — so the fleet's "probe
the stored session without minting a new one" contract becomes a connect that
authenticates and stops. The SSH transport is mocked out; these assert the
probe's verdict mapping and, above all, that it touches no files: UBS deletes
each queue zip on a successful download, so a probe that fetched one would
destroy data.

Synthetic client id only — no network, no real UBS data.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import paramiko
import pytest
from collectorkit import cli

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download  # noqa: E402


class _FakeClient:
    def __init__(self):
        self.closed = False
        self.sftp_opened = False

    def open_sftp(self):
        self.sftp_opened = True
        raise AssertionError("a probe must not open an SFTP channel")

    def close(self):
        self.closed = True


def _args(**kw) -> argparse.Namespace:
    base = dict(check=True, client_id="SYNTHETIC-ID", key=Path("/nonexistent"),
                host="sftp.example.invalid", port=26701,
                ignore_fingerprint_mismatch=False)
    base.update(kw)
    return argparse.Namespace(**base)


def test_check_flag_parses(monkeypatch):
    # parse_args() reads sys.argv directly here (no argv parameter).
    monkeypatch.setattr(sys, "argv", ["download.py", "--check"])
    assert download.parse_args().check is True
    monkeypatch.setattr(sys, "argv", ["download.py"])
    assert download.parse_args().check is False


def test_accepted_key_returns_zero_and_closes(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(download, "connect", lambda args: client)
    assert download._check_credential(_args()) == 0
    # The session is closed rather than leaked, and no SFTP channel is opened
    # — nothing is listed, nothing is consumed.
    assert client.closed is True
    assert client.sftp_opened is False


@pytest.mark.parametrize("error", [
    paramiko.AuthenticationException("not authorized"),
    paramiko.BadAuthenticationType("publickey refused", ["password"]),
])
def test_a_rejected_key_is_dead(monkeypatch, error):
    def boom(args):
        raise error
    monkeypatch.setattr(download, "connect", boom)
    assert download._check_credential(_args()) == cli.EXIT_FAILED == 1


@pytest.mark.parametrize("error", [
    paramiko.SSHException("Error reading SSH protocol banner"),
    OSError("connection refused"),
    TimeoutError("timed out"),
    paramiko.ssh_exception.NoValidConnectionsError(
        {("192.0.2.1", 26701): OSError("no route to host")}),
])
def test_a_session_that_ends_before_the_key_is_answered_gives_no_verdict(
        monkeypatch, error):
    def boom(args):
        raise error
    monkeypatch.setattr(download, "connect", boom)
    assert download._check_credential(_args()) == cli.EXIT_NO_VERDICT == 3


def test_an_untrusted_host_key_gives_no_verdict(monkeypatch):
    # The policy refuses the server before any key is offered, so UBS has
    # said nothing about the key.
    policy = download.FingerprintPolicy(frozenset({"SYNTHETIC-FINGERPRINT"}))
    host_key = paramiko.RSAKey.generate(1024)

    def boom(args):
        policy.missing_host_key(None, args.host, host_key)
    monkeypatch.setattr(download, "connect", boom)
    assert download._check_credential(_args()) == cli.EXIT_NO_VERDICT


def test_main_check_without_a_route_exits_no_verdict(monkeypatch):
    def boom(args):
        raise OSError("no route to host")
    monkeypatch.setattr(download, "connect", boom)
    monkeypatch.delenv("UBS_PSN_ENV_FILE", raising=False)
    monkeypatch.setattr(sys, "argv", ["download.py", "--check",
                                      "--client-id", "SYNTHETIC-ID"])
    assert download.main() == cli.EXIT_NO_VERDICT


def test_missing_key_file_still_exits(monkeypatch):
    # `connect` raises SystemExit for a missing/unloadable key; the probe
    # deliberately does not swallow it — the message already names the path.
    def boom(args):
        raise SystemExit("Private key not found: /nonexistent")
    monkeypatch.setattr(download, "connect", boom)
    with pytest.raises(SystemExit):
        download._check_credential(_args())


def test_probe_runs_before_the_bronze_dir_check(monkeypatch, tmp_path):
    # A probe writes nothing, so an absent/unwritable --bronze-dir must not
    # fail it.
    client = _FakeClient()
    monkeypatch.setattr(download, "connect", lambda args: client)
    monkeypatch.setattr(sys, "argv", [
        "download.py", "--check", "--client-id", "SYNTHETIC-ID",
        "--bronze-dir", str(tmp_path / "does-not-exist"),
    ])
    assert download.main() == 0
    assert client.closed is True


def test_a_named_env_file_supplies_the_client_id(monkeypatch, tmp_path):
    # The file a run names is sourced before the client id is resolved, and
    # its values win over what the environment already holds.
    env = tmp_path / "ubs-psn.env"
    env.write_text('UBS_PSN_CLIENT_ID="FILE-ID"\n', encoding="utf-8")
    monkeypatch.setenv("UBS_PSN_CLIENT_ID", "ENV-ID")
    seen = []
    client = _FakeClient()

    def connect(args):
        seen.append(args.client_id)
        return client
    monkeypatch.setattr(download, "connect", connect)
    monkeypatch.setattr(sys, "argv", ["download.py", "--check",
                                      "--env-file", str(env)])
    assert download.main() == 0
    assert seen == ["FILE-ID"]


def test_a_named_env_file_that_is_absent_exits(monkeypatch, tmp_path):
    monkeypatch.setattr(download, "connect", lambda args: _FakeClient())
    missing = tmp_path / "absent.env"
    monkeypatch.setattr(sys, "argv", ["download.py", "--check",
                                      "--env-file", str(missing)])
    with pytest.raises(SystemExit, match="--env-file names no file"):
        download.main()
    monkeypatch.setenv("UBS_PSN_ENV_FILE", str(missing))
    monkeypatch.setattr(sys, "argv", ["download.py", "--check"])
    with pytest.raises(SystemExit, match="UBS_PSN_ENV_FILE names no file"):
        download.main()
