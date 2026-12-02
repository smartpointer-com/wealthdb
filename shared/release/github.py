#!/usr/bin/env python3
"""github.py — what a release needs from GitHub's API.

Reading a public repository needs no sign-in. Starting the release
check, running its failed jobs again and reading a job's log need a
token: WEALTHDB_GITHUB_TOKEN_FILE names a file that holds it alone and
that its owner alone can read. With one, every call is sent with it. The
token is a fine-grained one of the repository with "Actions: read and
write" and no right to its contents, so it cannot push.

  github.py check COMMIT
      The newest run of the release check (release-check.yml) on COMMIT,
      one line per job: "JOB STATE", STATE being passed, failed, skipped
      or running, then "run URL". No run prints "none". Status 0.
  github.py start COMMIT VERSION
      Start the release check on main with VERSION, and print "run URL"
      once GitHub lists the run. Status 5 when main is not COMMIT there.
  github.py rerun COMMIT
      Run the failed jobs of the newest run on COMMIT again, and return
      once GitHub lists the new attempt.
  github.py logs COMMIT DIR
      Save the log of each failed job of the newest run on COMMIT as
      DIR/JOB.log. Per job, print "JOB: FILE" and, indented, what the
      log says went wrong: each line with the word FAIL, 20 at most,
      then the lines that end at its first error.
  github.py release TAG NOTES FILE...
      Whether the published release of TAG has the notes in the file
      NOTES and holds each FILE, by name, with the same sha256. One line
      per difference. Status 0 when there is none, 1 when there is, 3
      when TAG has no published release (a draft is not one).

Status 2 is a usage error, 4 an API that could not be read, and 5 a
call that cannot be done (no token, a token that may not, no run), with
a line on stderr. For tests, WEALTHDB_GITHUB_API moves the API, and
WEALTHDB_GITHUB_LISTED_S sets the pause between two looks for a run just
asked for. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

REPO = "smartpointer-com/wealthdb"
WORKFLOW = "release-check.yml"
TIMEOUT = 60
# How often, and how many times, a run just asked for is looked up.
LISTED_S = float(os.environ.get("WEALTHDB_GITHUB_LISTED_S", "3"))
LISTED_TRIES = 20
# What a failed job's log is cut down to: lines that say FAIL, and the
# lines that end at the first error GitHub marks.
FAIL_LINES = 20
ERROR_CONTEXT = 10


class Failure(Exception):
    pass


def api() -> str:
    return os.environ.get("WEALTHDB_GITHUB_API", "https://api.github.com").rstrip("/")


def token() -> str:
    """The token of WEALTHDB_GITHUB_TOKEN_FILE, or "" when none is named."""
    path = os.environ.get("WEALTHDB_GITHUB_TOKEN_FILE", "")
    if not path:
        return ""
    try:
        if os.stat(path).st_mode & 0o077:
            raise Failure(f"{path} can be read by others: chmod 600 it")
        with open(path, encoding="ascii") as f:
            return f.read().strip()
    except (OSError, ValueError):
        raise Failure(f"{path} holds no token that can be read") from None


class _TokenStaysBehind(urllib.request.HTTPRedirectHandler):
    """A job's log lies in storage outside the API: the redirect there
    is followed without the token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.remove_header("Authorization")
        return new


def call(path: str, body: dict | None = None) -> bytes:
    """The answer to a GET of path, or to a POST of body."""
    headers = {"Accept": "application/vnd.github+json"}
    secret = token()
    if secret:
        if not api().startswith(("https://", "http://127.0.0.1:")):
            raise Failure(f"the token is not sent to {api()}")
        headers["Authorization"] = f"Bearer {secret}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(api() + path, data=data, headers=headers)
    try:
        with urllib.request.build_opener(_TokenStaysBehind).open(req, timeout=TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if secret and e.code in (401, 403):
            raise Failure(f"GitHub refuses the token (HTTP {e.code}): it needs "
                          '"Actions: read and write" on the repository') from None
        raise


def get(path: str):
    return json.loads(call(path))


def needs_token() -> None:
    if not token():
        raise Failure("this needs a token: WEALTHDB_GITHUB_TOKEN_FILE names its file")


def newest_run(commit: str) -> dict | None:
    """The newest run of the release check on commit. The runs are read
    unfiltered and picked here: GitHub's filter by commit (head_sha) misses
    a run for minutes after it was asked for, and the plain list has it
    at once."""
    runs = get(f"/repos/{REPO}/actions/workflows/{WORKFLOW}/runs?per_page=100")
    mine = [r for r in runs.get("workflow_runs", []) if r.get("head_sha") == commit]
    return max(mine, key=lambda r: r["id"], default=None)


def jobs_of(run: dict) -> list[tuple[dict, str]]:
    """Each job of the run's newest attempt with its state, by name."""
    jobs = get(f"/repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100").get("jobs", [])
    out = []
    for job in sorted(jobs, key=lambda j: j["name"]):
        if job.get("status") != "completed":
            state = "running"
        else:
            state = {"success": "passed", "skipped": "skipped"}.get(job.get("conclusion"), "failed")
        out.append((job, state))
    return out


def check(commit: str) -> list[str]:
    newest = newest_run(commit)
    if newest is None:
        return ["none"]
    return [*(f"{job['name']} {state}" for job, state in jobs_of(newest)),
            f"run {newest.get('html_url', '')}"]


def listed(commit: str, what: str, is_new) -> dict:
    """The newest run on commit once is_new holds for it: GitHub lists a
    run, or a new attempt of one, a moment after it is asked for."""
    for _ in range(LISTED_TRIES):
        run = newest_run(commit)
        if run is not None and is_new(run):
            return run
        time.sleep(LISTED_S)
    raise Failure(f"GitHub took the request, but lists no {what}")


def start(commit: str, version: str) -> list[str]:
    needs_token()
    head = get(f"/repos/{REPO}/branches/main")["commit"]["sha"]
    if head != commit:
        raise Failure(f"main on GitHub is {head[:8]}, not {commit[:8]}: the check runs on main")
    before = (newest_run(commit) or {"id": 0})["id"]
    call(f"/repos/{REPO}/actions/workflows/{WORKFLOW}/dispatches",
         {"ref": "main", "inputs": {"version": version}})
    run = listed(commit, "new run", lambda r: r["id"] > before)
    return [f"run {run.get('html_url', '')}"]


def rerun(commit: str) -> None:
    needs_token()
    run = newest_run(commit)
    if run is None:
        raise Failure(f"no run of the release check on {commit[:8]}")
    attempt = run.get("run_attempt", 1)
    call(f"/repos/{REPO}/actions/runs/{run['id']}/rerun-failed-jobs", {})
    listed(commit, "new attempt", lambda r: r.get("run_attempt", 1) > attempt)


def what_failed(log: str) -> list[str]:
    """What a job's log says went wrong, without time stamps and colors:
    its lines with the word FAIL, as this tree's tests and Go's print
    them, then the lines that end at the first error GitHub marks."""
    lines = [re.sub(r"^\S+Z ", "", re.sub(r"\x1b\[[0-9;]*m", "", line)) for line in log.splitlines()]
    first = next((i for i, line in enumerate(lines) if line.startswith("##[error]")), None)
    context = range(0, 0) if first is None else range(max(0, first - ERROR_CONTEXT + 1), first + 1)
    fails = [i for i, line in enumerate(lines) if re.search(r"\bFAIL\b", line) and i not in context]
    return [lines[i] for i in [*fails[:FAIL_LINES], *context] if lines[i].strip()]


def logs(commit: str, folder: str) -> list[str]:
    needs_token()
    run = newest_run(commit)
    if run is None:
        raise Failure(f"no run of the release check on {commit[:8]}")
    os.makedirs(folder, exist_ok=True)
    out = []
    for job, state in jobs_of(run):
        if state != "failed":
            continue
        raw = call(f"/repos/{REPO}/actions/jobs/{job['id']}/logs")
        path = os.path.join(folder, re.sub(r"[^A-Za-z0-9._-]+", "-", job["name"]).strip("-") + ".log")
        with open(path, "wb") as f:
            f.write(raw)
        out.append(f"{job['name']}: {path}")
        out.extend("    " + line for line in what_failed(raw.decode("utf-8", "replace")))
    return out


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def asset_sum(asset: dict) -> str:
    """An asset's sha256: the digest GitHub states, else its download's."""
    digest = asset.get("digest") or ""
    if digest.startswith("sha256:"):
        return digest.removeprefix("sha256:")
    h = hashlib.sha256()
    with urllib.request.urlopen(asset["browser_download_url"], timeout=TIMEOUT) as r:  # noqa: S310
        for chunk in iter(lambda: r.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def release(tag: str, notes: str, files: list[str]) -> list[str]:
    try:
        rel = get(f"/repos/{REPO}/releases/tags/{tag}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise LookupError(tag) from None
        raise
    if rel.get("draft"):
        raise LookupError(tag)
    diffs = []
    with open(notes, encoding="utf-8") as f:
        want = f.read().strip()
    if (rel.get("body") or "").replace("\r\n", "\n").strip() != want:
        diffs.append(f"the notes are not those of {notes}")
    assets = {a["name"]: a for a in rel.get("assets", [])}
    for path in files:
        name = os.path.basename(path)
        if name not in assets:
            diffs.append(f"{name} is not on the release")
        elif asset_sum(assets[name]) != sha256(path):
            diffs.append(f"{name} on the release is not the file {path}")
    return diffs


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 2 and argv[0] == "check":
            print("\n".join(check(argv[1])))
            return 0
        if len(argv) == 3 and argv[0] == "start":
            print("\n".join(start(argv[1], argv[2])))
            return 0
        if len(argv) == 2 and argv[0] == "rerun":
            rerun(argv[1])
            return 0
        if len(argv) == 3 and argv[0] == "logs":
            print("\n".join(logs(argv[1], argv[2])))
            return 0
        if len(argv) >= 3 and argv[0] == "release":
            try:
                diffs = release(argv[1], argv[2], argv[3:])
            except LookupError:
                return 3
            for d in diffs:
                print(d)
            return 1 if diffs else 0
    except Failure as e:
        print(f"github.py: {e}", file=sys.stderr)
        return 5
    except (OSError, ValueError, KeyError) as e:
        print(f"github.py: {e}", file=sys.stderr)
        return 4
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
