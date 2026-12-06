#!/usr/bin/env python3
"""connect_path.py WEALTHDB WORKDIR: walk the practice bank from
`wealthdb config` to a first report, as it runs at a terminal.

WEALTHDB is the launcher to test: a checkout's wealthdb/wealthdb, or the
one an install linked. WORKDIR is made, and holds a setup of its own: the
config, the data and the secrets folder. Nothing is read from the network.

The steps, each with its own check:

  1. `wealthdb config` at a pseudo-terminal: a primary currency, the
     practice bank picked from the list, and the database.
  2. `collect practice login` at a pseudo-terminal. The setup check asks
     for the username and the password and writes practice.env. The
     sign-in shows its code, refuses a wrong one, and takes the right one.
  3. `login --check`, `download --lookback all` and `load`, with no
     terminal. The statements are in the setup's primary currency.
  4. `wealthdb load -a`, and a holdings report that shows a practice fund
     in that currency.

`make test-wealthdb` runs this on the built engine, and the native walk
(shared/native/e2e.sh) on an installed copy. The exit status is 0 when
every step passed.
"""

from __future__ import annotations

import json
import os
import pty
import re
import select
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

# The longest a step waits for the text it expects, in seconds. An engine
# in a container takes a few seconds to start.
WAIT_S = 180

CURRENCY = "CHF"
USERNAME = "alex"
SECRET = "any-word-works"

# What the walk's commands must not inherit: another setup's config and
# data, and values that would answer the setup check's questions.
INHERITED = ("WEALTHDB_CONFIG", "WEALTHDB_DATA_ROOT", "WEALTHDB_SETUP_ASK",
             "PRACTICE_SECRETS_DIR", "PRACTICE_USERNAME", "PRACTICE_PASSWORD",
             "PRACTICE_CURRENCY")


class Failed(Exception):
    """A step did not go as expected. The message names the step and
    shows the end of what the command printed."""


def _tail(text: str, lines: int = 30) -> str:
    return "\n".join("       " + line for line in text.splitlines()[-lines:])


class Terminal:
    """A command that runs at a pseudo-terminal, read and typed at the way
    a person does."""

    def __init__(self, argv: list[str], env: dict[str, str]):
        self.argv = argv
        self.text = ""
        self._seen = 0
        self._pid, self._fd = pty.fork()
        if self._pid == 0:
            try:
                os.execvpe(argv[0], argv, env)
            finally:
                os._exit(127)

    def _read(self, deadline: float) -> bool:
        """Read what the command printed next. False once it has ended or
        the deadline has passed."""
        ready, _, _ = select.select([self._fd], [], [],
                                    max(0.0, deadline - time.monotonic()))
        if not ready:
            return False
        try:
            data = os.read(self._fd, 65536)
        except OSError:
            return False
        self.text += data.decode("utf-8", "replace").replace("\r\n", "\n")
        return bool(data)

    def expect(self, pattern: str) -> re.Match:
        """Wait until the command has printed `pattern`, after the last
        text matched, and return the match."""
        deadline = time.monotonic() + WAIT_S
        while True:
            found = re.search(pattern, self.text[self._seen:])
            if found:
                self._seen += found.end()
                return found
            if not self._read(deadline):
                self.close()
                raise Failed(f"{' '.join(self.argv)}: no {pattern!r} in:\n"
                             f"{_tail(self.text)}")

    def type(self, line: str) -> None:
        os.write(self._fd, line.encode() + b"\n")

    def close(self) -> int:
        """Read to the command's end and return its exit status. A command
        that has not ended by the deadline is ended."""
        deadline = time.monotonic() + WAIT_S
        while self._read(deadline):
            pass
        if time.monotonic() >= deadline:
            try:
                os.kill(self._pid, signal.SIGHUP)
            except ProcessLookupError:
                pass
        try:
            os.close(self._fd)
        except OSError:
            pass
        try:
            _, status = os.waitpid(self._pid, 0)
        except ChildProcessError:
            return -1
        return os.waitstatus_to_exitcode(status)


class Walk:
    def __init__(self, launcher: str, work: Path):
        self.work = work
        self.config = work / "wealthdb.cfg"
        self.secrets = work / "secrets"
        self.bronze = work / "practice"
        self.base = [launcher, "-c", str(self.config)]
        self.env = {k: v for k, v in os.environ.items() if k not in INHERITED}
        self.env.update(WEALTHDB_SECRETS_DIR=str(self.secrets), NO_COLOR="1")

    def terminal(self, *args: str) -> Terminal:
        return Terminal([*self.base, *args], self.env)

    def run(self, *args: str) -> str:
        """Run one command with no terminal and return what it printed. A
        status other than 0 fails the step."""
        argv = [*self.base, *args]
        done = subprocess.run(
            argv, env=self.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            timeout=WAIT_S, check=False)
        if done.returncode != 0:
            raise Failed(f"{' '.join(argv)}: exit {done.returncode}:\n"
                         f"{_tail(done.stdout)}")
        return done.stdout

    def setup(self) -> None:
        t = self.terminal("config")
        t.expect(r"Currency \[[A-Z]{3}\]: ")
        t.type(CURRENCY)
        number = t.expect(r"Testing\n +(\d+) +Practice Bank ").group(1)
        t.expect(r"Enter when done: ")
        t.type(number)
        t.expect(r"Added Practice Bank\.")
        t.expect(r"Enter when done: ")
        t.type("")
        for _ in ("the dashboards", "the MCP server"):
            t.expect(r"\[off\]: ")
            t.type("")
        t.expect(r"\[Y/n\]: ")
        t.type("y")
        t.expect(r"collect practice login")
        status = t.close()
        if status != 0:
            raise Failed(f"wealthdb config: exit {status}:\n{_tail(t.text)}")
        sources = json.loads(self.config.read_text()).get("silver_sources", [])
        if [s.get("kind") for s in sources] != ["practice"]:
            raise Failed(f"the config's sources are {sources}")

    def sign_in(self) -> None:
        env_file = self.secrets / "practice.env"
        if env_file.exists():
            raise Failed(f"{env_file} is there before the setup check ran")
        t = self.terminal("collect", "practice", "login")
        t.expect(r"username[^\n]*: ")
        t.type(USERNAME)
        t.expect(r"password[^\n]*: ")
        t.type(SECRET)
        code = t.expect(r"shows it here: (\d+)").group(1)
        t.expect(r"Code: ")
        t.type(f"{(int(code) + 1) % 10 ** len(code):0{len(code)}d}")
        t.expect(r"that code is not right")
        t.expect(r"Code: ")
        t.type(code)
        t.expect(r"collect practice download --lookback all")
        status = t.close()
        if status != 0:
            raise Failed(f"collect practice login: exit {status}:\n"
                         f"{_tail(t.text)}")
        mode = stat.S_IMODE(env_file.stat().st_mode)
        if mode != 0o600:
            raise Failed(f"{env_file} has mode {mode:o}, not 600")
        written = env_file.read_text()
        if f"PRACTICE_USERNAME='{USERNAME}'" not in written or SECRET not in written:
            raise Failed(f"{env_file} does not hold the typed answers")

    def collect(self) -> None:
        said = self.run("collect", "practice", "login", "--check")
        if "ALIVE" not in said:
            raise Failed(f"login --check: no ALIVE in:\n{_tail(said)}")
        self.run("collect", "practice", "download", "--lookback", "all")
        manifests = sorted(self.bronze.glob("*/run.json"))
        if len(manifests) != 1:
            raise Failed(f"{len(manifests)} run dirs under {self.bronze}")
        manifest = json.loads(manifests[0].read_text())
        if (manifest.get("status"), manifest.get("currency")) != ("complete", CURRENCY):
            raise Failed(f"the run's manifest is {manifest}")
        self.run("collect", "practice", "load")
        if not (self.bronze / "practice.db").is_file():
            raise Failed(f"no practice.db under {self.bronze}")

    def report(self) -> None:
        self.run("load", "-a")
        said = self.run("-r", "holdings", "positions")
        for want in ("Practice Investment Account", "PB-WORLD",
                     f"value_{CURRENCY}"):
            if want not in said:
                raise Failed(f"holdings positions: no {want!r} in:\n"
                             f"{_tail(said)}")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: connect_path.py WEALTHDB WORKDIR", file=sys.stderr)
        return 2
    work = Path(argv[1])
    work.mkdir(parents=True, exist_ok=True)
    walk = Walk(argv[0], work.resolve())
    steps = (
        ("the setup lists the practice bank and adds it", walk.setup),
        ("the sign-in writes the env file and takes the typed code",
         walk.sign_in),
        ("the download and the load run on the saved session", walk.collect),
        ("a report shows a practice holding", walk.report),
    )
    for what, step in steps:
        try:
            step()
        except (Failed, OSError, ValueError, subprocess.TimeoutExpired) as e:
            print(f"  FAIL {what}\n       {e}")
            print("the practice bank's connect path: failed")
            return 1
        print(f"  ok   {what}")
    print("the practice bank's connect path: all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
