#!/usr/bin/env python3
"""ci-sums.py COMMIT VERSION — the sha256 of the Debian package, of its
engine and of the images.lock it holds, that the release check built of
COMMIT as vVERSION.

The deb job of release-check.yml, run with a version, shows the three as
notices ("deb vVERSION package", "deb vVERSION engine", "deb vVERSION
lock"). They are read here from GitHub's API, which needs no sign-in for
a public repository. Of several runs on the commit, the newest deb job
that passed and shows all three counts. Prints:

    package HEX
    engine HEX
    lock HEX

WEALTHDB_GITHUB_API moves the API (tests). Standard library only.
"""

import json
import os
import re
import sys
import urllib.request

REPO = "smartpointer-com/wealthdb"
TIMEOUT = 60
HEX_RE = re.compile(r"^[0-9a-f]{64}$")
KINDS = ("package", "engine", "lock")


class Failure(Exception):
    pass


def get(url):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.load(r)
    except (OSError, ValueError) as e:
        raise Failure(f"{url}: {e}") from e


def sums(api, commit, version):
    """{"package": HEX, "engine": HEX, "lock": HEX} of the newest passed
    deb job."""
    runs = get(f"{api}/repos/{REPO}/commits/{commit}/check-runs"
               "?check_name=deb&filter=all&per_page=100")
    try:
        passed = sorted((r for r in runs["check_runs"] if r["conclusion"] == "success"),
                        key=lambda r: r["id"], reverse=True)
    except (KeyError, TypeError) as e:
        raise Failure(f"the check runs of {commit} read as no list ({e})") from e
    want = {f"deb v{version} {kind}": kind for kind in KINDS}
    for run in passed:
        found = {}
        for note in get(f"{api}/repos/{REPO}/check-runs/{run['id']}/annotations?per_page=100"):
            kind = want.get(note.get("title"))
            message = (note.get("message") or "").strip()
            if kind and HEX_RE.match(message):
                found[kind] = message
        if len(found) == len(want):
            return found
    raise Failure(f"no deb job of the release check passed on {commit[:12]} with version "
                  f"{version}: run release-check there, with the version {version}")


def main(argv):
    if len(argv) != 2:
        print("usage: ci-sums.py COMMIT VERSION", file=sys.stderr)
        return 2
    commit, version = argv
    api = os.environ.get("WEALTHDB_GITHUB_API", "https://api.github.com").rstrip("/")
    try:
        found = sums(api, commit, version)
    except Failure as e:
        print(f"ci-sums.py: {e}", file=sys.stderr)
        return 1
    for kind in KINDS:
        print(f"{kind} {found[kind]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
