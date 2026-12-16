#!/usr/bin/env python3
"""connect_path.py WEALTHDB WORKDIR: walk the practice bank from
`wealthdb config` to a first report, as it runs at a terminal.

WEALTHDB is the launcher to test: a checkout's wealthdb/wealthdb, or the
one an install linked. WORKDIR is made, and holds a setup of its own: the
config, the data and the secrets folder. Nothing is read from the network.

The steps, each with its own check:

  1. `wealthdb config` at a pseudo-terminal: a primary currency, the
     practice bank picked from the list, and the database. It ends with
     the sources that have no data yet, and offers to collect them, or
     names `wealthdb refresh` where its engine cannot run it.
  2. That run, or `wealthdb refresh`, at the pseudo-terminal. It asks for
     the username and the password, and Ctrl-C stops it there. Its end
     names the one command that goes on.
  3. `wealthdb refresh` again. The setup check writes practice.env. The
     sign-in shows its code, refuses a wrong one, and takes the right one.
     The whole history is downloaded and loaded, in the setup's primary
     currency, and the accounts show.
  4. `wealthdb refresh` with no terminal fetches and loads what is new, and
     a holdings report shows a practice fund in that currency.

`make test-wealthdb` runs this on the built engine, and the native walk
(shared/native/e2e.sh) on an installed copy. The exit status is 0 when
every step passed.
"""

from __future__ import annotations

import codecs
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

# The longest a command is given to end once it has been told to, in
# seconds.
GRACE_S = 5

# What the walk's commands must not inherit: another setup's config and
# data, every PRACTICE_* setting, and values that would answer the setup
# check's questions.
INHERITED = ("WEALTHDB_CONFIG", "WEALTHDB_DATA_ROOT", "WEALTHDB_SETUP_ASK")
INHERITED_PREFIX = "PRACTICE_"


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
        self._decode = codecs.getincrementaldecoder("utf-8")("replace")
        # A \r that ended the last read, held until the next one shows
        # whether a \n follows.
        self._cr = ""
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
        chunk = self._cr + self._decode.decode(data, final=not data)
        self._cr = ""
        if data and chunk.endswith("\r"):
            chunk, self._cr = chunk[:-1], "\r"
        self.text += chunk.replace("\r\n", "\n")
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
                self.close(wait_s=0)
                raise Failed(f"{' '.join(self.argv)}: no {pattern!r} in:\n"
                             f"{_tail(self.text)}")

    def more(self, pattern: str) -> bool:
        """Does the command print `pattern` before it ends?"""
        deadline = time.monotonic() + WAIT_S
        while not (found := re.search(pattern, self.text[self._seen:])):
            if not self._read(deadline):
                return False
        self._seen += found.end()
        return True

    def interrupt(self) -> None:
        """Type Ctrl-C."""
        os.write(self._fd, b"\x03")

    def type(self, line: str) -> None:
        os.write(self._fd, line.encode() + b"\n")

    def close(self, wait_s: float = WAIT_S) -> int:
        """Read to the command's end, for at most `wait_s` seconds, and
        return its exit status. A command that has not ended by then gets
        a SIGHUP, and a SIGKILL GRACE_S seconds later."""
        deadline = time.monotonic() + wait_s
        while self._read(deadline):
            pass
        ended = time.monotonic() < deadline
        if not ended:
            self._signal(signal.SIGHUP)
        try:
            os.close(self._fd)
        except OSError:
            pass
        status = self._wait(None if ended else GRACE_S)
        if status is None and not ended:
            self._signal(signal.SIGKILL)
            status = self._wait(None)
        return -1 if status is None else os.waitstatus_to_exitcode(status)

    def _signal(self, sig: int) -> None:
        try:
            os.kill(self._pid, sig)
        except ProcessLookupError:
            pass

    def _wait(self, wait_s: float | None) -> int | None:
        """The command's wait status, or None when it has not ended within
        `wait_s` seconds (None: no limit) or has already been reaped."""
        deadline = None if wait_s is None else time.monotonic() + wait_s
        while True:
            try:
                pid, status = os.waitpid(
                    self._pid, 0 if deadline is None else os.WNOHANG)
            except ChildProcessError:
                return None
            if pid:
                return status
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)


class Walk:
    def __init__(self, launcher: str, work: Path):
        self.work = work
        self.config = work / "wealthdb.cfg"
        self.secrets = work / "secrets"
        self.env_file = self.secrets / "practice.env"
        self.bronze = work / "practice"
        self.base = [launcher, "-c", str(self.config)]
        self.env = {k: v for k, v in os.environ.items()
                    if k not in INHERITED and not k.startswith(INHERITED_PREFIX)}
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
        t.expect(r"One source has no data yet:\n\n +1  Practice Bank +needs you: sign in\n")
        t.expect(r" refresh\n")
        # The native engine runs it, and the container engine names it.
        if t.more(r"Collect it now\? \[Y/n\]: "):
            t.type("")
            self.first = t
        else:
            self.ended(t, 0)
            self.first = self.terminal("refresh")
        sources = json.loads(self.config.read_text()).get("silver_sources", [])
        if [s.get("kind") for s in sources] != ["practice"]:
            raise Failed(f"the config's sources are {sources}")

    def ended(self, t: Terminal, *wanted: int) -> None:
        """Read t to its end. A status not among `wanted` fails the step."""
        status = t.close()
        if status not in wanted:
            raise Failed(f"{' '.join(t.argv)}: exit {status}:\n{_tail(t.text)}")

    def to_password(self, t: Terminal) -> None:
        t.expect(r"Enter to start, s to skip: ")
        t.type("")
        t.expect(r"username[^\n]*: ")
        t.type(USERNAME)
        t.expect(r"password[^\n]*: ")

    def stop(self) -> None:
        t = self.first
        self.to_password(t)
        t.interrupt()
        t.expect(r"To go on with it, run this again at any time:\n\n[^\n]* refresh\n")
        # 130 from refresh itself, 0 from the setup that ran it.
        self.ended(t, 130, 0)
        if self.env_file.exists():
            raise Failed(f"{self.env_file} is there after a stop at the password")

    def sign_in(self) -> None:
        t = self.terminal("refresh")
        self.to_password(t)
        t.type(SECRET)
        code = t.expect(r"shows it here: (\d+)").group(1)
        t.expect(r"Code: ")
        t.type(f"{(int(code) + 1) % 10 ** len(code):0{len(code)}d}")
        t.expect(r"that code is not right")
        t.expect(r"Code: ")
        t.type(code)
        t.expect(r"Practice Investment Account")
        t.expect(r"Every source has data\.")
        self.ended(t, 0)
        mode = stat.S_IMODE(self.env_file.stat().st_mode)
        if mode != 0o600:
            raise Failed(f"{self.env_file} has mode {mode:o}, not 600")
        written = self.env_file.read_text()
        if f"PRACTICE_USERNAME='{USERNAME}'" not in written or SECRET not in written:
            raise Failed(f"{self.env_file} does not hold the typed answers")
        self.runs(1)
        if not (self.bronze / "practice.db").is_file():
            raise Failed(f"no practice.db under {self.bronze}")

    def runs(self, count: int) -> None:
        """Check that `count` complete runs are there, in the currency."""
        manifests = sorted(self.bronze.glob("*/run.json"))
        if len(manifests) != count:
            raise Failed(f"{len(manifests)} run dirs under {self.bronze}, not {count}")
        for path in manifests:
            run = json.loads(path.read_text())
            if (run.get("status"), run.get("currency")) != ("complete", CURRENCY):
                raise Failed(f"the run's manifest is {run}")

    def report(self) -> None:
        said = self.run("refresh")
        if "no data yet" in said:
            raise Failed(f"a later refresh lists a first run:\n{_tail(said)}")
        self.runs(2)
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
        ("the setup adds the practice bank and ends with the one command",
         walk.setup),
        ("a first run stopped at the password names the same command",
         walk.stop),
        ("the next one signs in, downloads, loads and shows the accounts",
         walk.sign_in),
        ("a later one needs no one, and a report shows a practice holding",
         walk.report),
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
