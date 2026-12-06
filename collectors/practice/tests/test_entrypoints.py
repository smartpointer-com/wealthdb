"""Regression guard: each entrypoint's argparse parser must build cleanly.

Running `<script> --help` evaluates every `add_argument(default=...)`
expression before argparse prints and exits, so this catches a NameError
or typo in a default that `py_compile` and import-only checks miss. No
side effects: `--help` exits before anything is read or written.
"""
import ast
import subprocess
import sys
from pathlib import Path

import pytest

_COLLECTOR_DIR = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("script", ["login.py", "download.py", "load.py",
                                    "prune.py"])
def test_entrypoint_help_builds(script):
    result = subprocess.run(
        [sys.executable, str(_COLLECTOR_DIR / script), "--help"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, (
        f"`{script} --help` exited {result.returncode}; the argparse "
        f"parser failed to build. stderr:\n{result.stderr}"
    )


# The standard library's modules that open a connection or start a
# program that does.
_NETWORK = {"asyncio", "ftplib", "http", "imaplib", "poplib", "smtplib",
            "socket", "socketserver", "ssl", "urllib", "webbrowser", "xmlrpc"}


def test_the_scripts_import_the_shared_library_and_no_network():
    """The collector runs in an installed copy with no network: the
    standard library and collectorkit are all it has, and it imports no
    module that opens a connection."""
    allowed = ((set(sys.stdlib_module_names) - _NETWORK) | {"collectorkit"}
               | {p.stem for p in _COLLECTOR_DIR.glob("*.py")})
    for path in _COLLECTOR_DIR.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module]
            else:
                continue
            for name in names:
                assert name.split(".")[0] in allowed, f"{path.name}: {name}"
