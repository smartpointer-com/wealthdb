"""The practice wrapper: a first download asks the setup for its currency.

Run on a copy of the wrapper and the shared host libs. The interpreter is
a stand-in that prints the currency it is handed, and the engine is one
that names CHF as the setup's primary currency. The env file holds
invented values."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]


@pytest.fixture
def wrapper(tmp_path):
    """run(*args): the wrapper's download in a tree of its own. Returns
    the currency the interpreter was handed, and whether the engine was
    asked."""
    home = tmp_path / "collectors" / "practice"
    (home / ".venv" / "bin").mkdir(parents=True)
    shutil.copy(HERE / "practice", home / "practice")
    shutil.copy(HERE / "setup.txt", home / "setup.txt")
    shutil.copytree(ROOT / "shared" / "wrappers", tmp_path / "shared" / "wrappers",
                    ignore=shutil.ignore_patterns("tests"))
    asked = tmp_path / "asked"
    engine = tmp_path / "wealthdb" / "wealthdb"
    engine.parent.mkdir()
    engine.write_text(f"#!/bin/sh\ntouch '{asked}'\n"
                      "echo \"WEALTHDB_DEFAULT_CURRENCY='CHF'\"\n")
    engine.chmod(0o755)
    python = home / ".venv" / "bin" / "python"
    python.write_text('#!/bin/sh\necho "${PRACTICE_CURRENCY-unset}"\n')
    python.chmod(0o755)
    config = tmp_path / "config"
    config.mkdir()
    (config / "wealthdb.cfg").write_text("{}\n")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "practice.env").write_text(
        "PRACTICE_USERNAME=example-name\nPRACTICE_PASSWORD=example-word\n")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PRACTICE_", "WEALTHDB_", "XDG_"))}
    env.update(HOME=str(tmp_path / "home"), XDG_CONFIG_HOME=str(config),
               WEALTHDB_BUILD_CONFIG="/dev/null")
    data = tmp_path / "data"

    def run(*args: str) -> tuple[str, bool]:
        asked.unlink(missing_ok=True)
        out = subprocess.run(
            ["bash", str(home / "practice"), "download", *args,
             "--secrets-dir", str(secrets), "--data-dir", str(data)],
            env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            check=True)
        return out.stdout.strip(), asked.exists()

    def earlier(slug: str, status: str) -> None:
        (data / slug).mkdir(parents=True)
        (data / slug / "run.json").write_text(json.dumps(
            {"currency": "EUR", "status": status}, indent=2, sort_keys=True))

    run.earlier = earlier
    return run


def test_a_first_download_takes_the_setups_currency(wrapper):
    assert wrapper() == ("CHF", True)


def test_a_run_that_stopped_half_way_leaves_the_next_download_a_first_one(
        wrapper):
    wrapper.earlier("20260301T000000Z", "in-progress")
    assert wrapper() == ("CHF", True)


def test_after_a_complete_run_the_setup_is_not_asked(wrapper):
    wrapper.earlier("20260301T000000Z", "in-progress")
    wrapper.earlier("20260302T000000Z", "complete")
    assert wrapper() == ("", False)


def test_a_currency_on_the_command_line_asks_nothing(wrapper):
    assert wrapper("--currency", "EUR") == ("", False)
