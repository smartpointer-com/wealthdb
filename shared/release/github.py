#!/usr/bin/env python3
"""github.py — what a release needs to know from GitHub, read from its
API, which needs no sign-in for a public repository.

  github.py check COMMIT
      The newest run of the release check (release-check.yml) on COMMIT,
      one line per job: "JOB STATE", STATE being passed, failed, skipped
      or running, then "run URL". No run prints "none". Status 0.
  github.py release TAG NOTES FILE...
      Whether the published release of TAG has the notes in the file
      NOTES and holds each FILE, by name, with the same sha256. One line
      per difference. Status 0 when there is none, 1 when there is, 3
      when TAG has no published release (a draft is not one).

Status 2 is a usage error, and 4 an API that could not be read.
WEALTHDB_GITHUB_API moves the API (tests). Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

REPO = "smartpointer-com/wealthdb"
WORKFLOW = "release-check.yml"
TIMEOUT = 60


class Failure(Exception):
    pass


def api() -> str:
    return os.environ.get("WEALTHDB_GITHUB_API", "https://api.github.com").rstrip("/")


def get(path: str):
    req = urllib.request.Request(api() + path, headers={"Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 - GitHub's API
        return json.load(r)


def check(commit: str) -> list[str]:
    runs = get(f"/repos/{REPO}/actions/workflows/{WORKFLOW}/runs?head_sha={commit}&per_page=100")
    newest = max(runs.get("workflow_runs", []), key=lambda r: r["id"], default=None)
    if newest is None:
        return ["none"]
    jobs = get(f"/repos/{REPO}/actions/runs/{newest['id']}/jobs?per_page=100").get("jobs", [])
    lines = []
    for job in sorted(jobs, key=lambda j: j["name"]):
        if job.get("status") != "completed":
            state = "running"
        else:
            state = {"success": "passed", "skipped": "skipped"}.get(job.get("conclusion"), "failed")
        lines.append(f"{job['name']} {state}")
    return [*lines, f"run {newest.get('html_url', '')}"]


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
        if len(argv) >= 3 and argv[0] == "release":
            try:
                diffs = release(argv[1], argv[2], argv[3:])
            except LookupError:
                return 3
            for d in diffs:
                print(d)
            return 1 if diffs else 0
    except (OSError, ValueError, KeyError) as e:
        print(f"github.py: {e}", file=sys.stderr)
        return 4
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
