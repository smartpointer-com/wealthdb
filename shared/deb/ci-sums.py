#!/usr/bin/env python3
"""ci-sums.py COMMIT VERSION — the sha256 of the Debian package, of its
engine and of the images.lock it holds, that the release check built of
COMMIT as vVERSION.

The deb job of release-check.yml, run with a version, shows the three as
notices ("deb vVERSION package", "deb vVERSION engine", "deb vVERSION
lock"). They are read here from GitHub's API with
shared/release/github.py: without a sign-in for a public repository,
with the token when WEALTHDB_GITHUB_TOKEN_FILE names one. Of several
runs on the commit, the newest deb job that passed and shows all three
counts. Prints:

    package HEX
    engine HEX
    lock HEX

Status 1 when no deb job of the version passed, 2 a usage error, 4 an
API that could not be read or an answer cut off, 5 a token that cannot
be used, each with a line on stderr. WEALTHDB_GITHUB_API moves the API
(tests). Standard library only.
"""

import http.client
import importlib.util
import re
import sys
from pathlib import Path

HEX_RE = re.compile(r"^[0-9a-f]{64}$")
KINDS = ("package", "engine", "lock")


def _load_github():
    """shared/release/github.py, by its path: `python3 -I` puts no
    script's folder on the import path."""
    path = Path(__file__).resolve().parents[2] / "shared" / "release" / "github.py"
    spec = importlib.util.spec_from_file_location("wealthdb_release_github", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


github = _load_github()


class NoSums(Exception):
    pass


def sums(commit, version):
    """{"package": HEX, "engine": HEX, "lock": HEX} of the newest passed
    deb job."""
    runs = github.get(f"/repos/{github.REPO}/commits/{commit}/check-runs"
                      "?check_name=deb&filter=all&per_page=100")
    try:
        passed = sorted((r for r in runs["check_runs"] if r["conclusion"] == "success"),
                        key=lambda r: r["id"], reverse=True)
    except (KeyError, TypeError) as e:
        raise ValueError(f"the check runs of {commit[:12]} read as no list ({e})") from e
    want = {f"deb v{version} {kind}": kind for kind in KINDS}
    for run in passed:
        found = {}
        for note in github.get(f"/repos/{github.REPO}/check-runs/{run['id']}/annotations?per_page=100"):
            kind = want.get(note.get("title"))
            message = (note.get("message") or "").strip()
            if kind and HEX_RE.match(message):
                found[kind] = message
        if len(found) == len(want):
            return found
    raise NoSums(f"no deb job of the release check passed on {commit[:12]} with version "
                 f"{version}: run release-check there, with the version {version}")


def main(argv):
    if len(argv) != 2:
        print("usage: ci-sums.py COMMIT VERSION", file=sys.stderr)
        return 2
    commit, version = argv
    if not github.VERSION_RE.fullmatch(version):
        print(f"ci-sums.py: '{version}' is no version such as 1.2.3", file=sys.stderr)
        return 2
    try:
        found = sums(commit, version)
    except NoSums as e:
        print(f"ci-sums.py: {e}", file=sys.stderr)
        return 1
    except github.Failure as e:
        print(f"ci-sums.py: {e}", file=sys.stderr)
        return 5
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException) as e:
        print(f"ci-sums.py: GitHub's API could not be read: {e}", file=sys.stderr)
        return 4
    for kind in KINDS:
        print(f"{kind} {found[kind]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
