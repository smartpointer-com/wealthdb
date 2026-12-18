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
      or running; then "outside-tests JOB" for each failed job that
      failed outside its tests (outside_tests); then "run-state STATUS",
      the run's own status as GitHub states it (queued, in_progress,
      completed, ...); then "run-attempt N"; then "run URL". GitHub lists
      a run before its jobs, so a run that is not completed may show
      none yet. No run prints "none". Status 0.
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

Status 2 is a usage error, 4 an API that could not be read or an answer
cut off, and 5 a call that cannot be done (no token, a token that may
not, no run), with a line on stderr that holds GitHub's own words when
it gave any, and never the token.

shared/deb/ci-sums.py reads the API with get() here, and so with the
token when one is named. For tests, WEALTHDB_GITHUB_API moves the API
(the token goes to GitHub's own API and to a loopback one alone), and
WEALTHDB_GITHUB_LISTED_S sets the pause between two looks for a run just
asked for. Standard library only.
"""
from __future__ import annotations

import hashlib
import http.client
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
# The steps of the release check that set a job up, build or talk to a
# registry, and test nothing: a failure in one of them is the
# infrastructure's as often as the tree's (outside_tests). Steps that
# run an action, and GitHub's own, go by their prefixes.
SETUP_STEPS = frozenset({"Build", "Build the test image", "Make room", "Push",
                         "Join the architectures", "Lock"})
SETUP_PREFIXES = ("Set up ", "Run actions/", "Post ", "Complete job")
# A release's version: the tag without its v.
VERSION_RE = re.compile(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}")
# What a failed job's log is cut down to: lines that say FAIL, and the
# lines that end at the first error GitHub marks.
FAIL_LINES = 20
ERROR_CONTEXT = 10


class Failure(Exception):
    pass


class NotPublished(Exception):
    """The tag has no published release."""


GITHUB_API = "https://api.github.com"


def api() -> str:
    return os.environ.get("WEALTHDB_GITHUB_API", GITHUB_API).rstrip("/")


def token() -> str:
    """The token of WEALTHDB_GITHUB_TOKEN_FILE, or "" when none is named.
    A file that holds none, or more than one line, is refused: the calls
    would go out without a token, or http.client would refuse the header
    with a message that quotes it."""
    path = os.environ.get("WEALTHDB_GITHUB_TOKEN_FILE", "")
    if not path:
        return ""
    try:
        if os.stat(path).st_mode & 0o077:
            raise Failure(f"{path} can be read by others: chmod 600 it")
        with open(path, encoding="ascii") as f:
            value = f.read().strip()
    except (OSError, ValueError):
        raise Failure(f"{path} holds no token that can be read") from None
    if not re.fullmatch(r"[!-~]+", value):
        raise Failure(f"{path} must hold the token alone, on one line")
    return value


class _TokenStaysBehind(urllib.request.HTTPRedirectHandler):
    """A job's log lies in storage outside the API: the redirect there
    is followed without the token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.remove_header("Authorization")
        return new


def error_message(e: urllib.error.HTTPError) -> str:
    """GitHub's own words on an error: the message of its answer."""
    try:
        message = json.loads(e.read()).get("message")
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return ""
    return message if isinstance(message, str) else ""


def call(path: str, body: dict | None = None) -> bytes:
    """The answer to a GET of path, or to a POST of body. An error
    raises its HTTPError, with GitHub's message after the status. A
    refusal is the token's on a 401, and on a 403 only when GitHub's
    words say the token may not: GitHub also answers 403 to a rate
    limit, and to a request the run's state does not allow."""
    headers = {"Accept": "application/vnd.github+json"}
    secret = token()
    if secret:
        if api() != GITHUB_API and not api().startswith("http://127.0.0.1:"):
            raise Failure(f"the token goes to {GITHUB_API} alone, not to {api()}")
        headers["Authorization"] = f"Bearer {secret}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(api() + path, data=data, headers=headers)
    try:
        with urllib.request.build_opener(_TokenStaysBehind).open(req, timeout=TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        message = error_message(e)
        if message:
            e.msg = f"{e.msg}: {message}"
        if secret and (e.code == 401 or (e.code == 403 and "Resource not accessible" in message)):
            raise Failure(f"GitHub refuses the token (HTTP {e.code}{': ' + message if message else ''}): "
                          'it needs "Actions: read and write" on the repository') from None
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


def outside_tests(job: dict) -> bool:
    """Whether a failed job failed outside its tests. Its first step
    that did not pass decides: none (the runner never took the job, or
    lost it), or one that only sets the job up, builds or talks to a
    registry (SETUP_STEPS, SETUP_PREFIXES). A job a person canceled
    did not fail on its own, and a step that tests is the tree's."""
    if job.get("conclusion") == "cancelled":
        return False
    bad = next((s for s in job.get("steps") or []
                if s.get("conclusion") in ("failure", "cancelled", "timed_out")), None)
    if bad is None:
        return True
    name = bad.get("name", "")
    return name in SETUP_STEPS or name.startswith(SETUP_PREFIXES)


def check(commit: str) -> list[str]:
    newest = newest_run(commit)
    if newest is None:
        return ["none"]
    jobs = jobs_of(newest)
    return [*(f"{job['name']} {state}" for job, state in jobs),
            *(f"outside-tests {job['name']}" for job, state in jobs
              if state == "failed" and outside_tests(job)),
            f"run-state {newest.get('status') or 'unknown'}",
            f"run-attempt {newest.get('run_attempt', 1)}",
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
    """An asset's sha256: the digest GitHub states, else its download's.
    The download is read in one piece, which fails when it is cut off; a
    read in pieces would end early, with another sum."""
    digest = asset.get("digest") or ""
    if digest.startswith("sha256:"):
        return digest.removeprefix("sha256:")
    with urllib.request.urlopen(asset["browser_download_url"], timeout=TIMEOUT) as r:  # noqa: S310
        return hashlib.sha256(r.read()).hexdigest()


def release(tag: str, notes: str, files: list[str]) -> list[str]:
    try:
        rel = get(f"/repos/{REPO}/releases/tags/{tag}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise NotPublished(tag) from None
        raise
    if rel.get("draft"):
        raise NotPublished(tag)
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
            if not VERSION_RE.fullmatch(argv[2]):
                print(f"github.py: '{argv[2]}' is no version such as 1.2.3", file=sys.stderr)
                return 2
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
            except NotPublished:
                return 3
            for d in diffs:
                print(d)
            return 1 if diffs else 0
    except Failure as e:
        print(f"github.py: {e}", file=sys.stderr)
        return 5
    except (OSError, ValueError, KeyError, http.client.HTTPException) as e:
        print(f"github.py: {e}", file=sys.stderr)
        return 4
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
