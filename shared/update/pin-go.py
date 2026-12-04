#!/usr/bin/env python3
"""Pin the engine's Go image to the image its tag names today.

wealthdb/Dockerfile builds FROM golang:TAG@sha256:DIGEST. The tag names
a Go release line (1.27-bookworm) and moves with each patch release of
Go; the digest holds one image. So every machine that builds the engine
builds it with the same Go, and two builds of one commit are the same
file: a release's Debian package is checked that way
(shared/deb/build.sh). `make update` then copies the image's Go into
go.mod's toolchain line. The builds outside the image take that Go:
the release check's Mac job and the Homebrew bottle.

    pin-go.py [--root DIR]                      pin the digest the tag names today
    pin-go.py --digest sha256:HEX [--root DIR]  pin the digest given

The digest is the image index's, which the registry names for the tag.
The tag stays as written: a new Go release line is an edit of the tag.
A failed read changes no file. Standard library only.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request

DOCKERFILE = "wealthdb/Dockerfile"
FROM_RE = re.compile(
    r"^FROM golang:([A-Za-z0-9_][A-Za-z0-9_.-]*)(?:@(sha256:[0-9a-f]{64}))?$", re.M)
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
REGISTRY = "https://registry-1.docker.io"
AUTH = "https://auth.docker.io/token"
INDEX_TYPES = ("application/vnd.oci.image.index.v1+json, "
               "application/vnd.docker.distribution.manifest.list.v2+json")
TIMEOUT = 60


class Failure(Exception):
    pass


def read_from(path):
    """The Dockerfile's text and its one golang FROM line's match."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise Failure(f"{DOCKERFILE}: {e.strerror}") from e
    found = list(FROM_RE.finditer(text))
    if len(found) != 1:
        raise Failure(f"{DOCKERFILE}: {len(found)} lines 'FROM golang:TAG[@sha256:...]', want 1")
    return text, found[0]


def tag_digest(tag, registry, auth):
    """The digest the registry names for golang:tag."""
    headers = {"Accept": INDEX_TYPES}
    if auth:
        query = urllib.parse.urlencode({"service": "registry.docker.io",
                                        "scope": "repository:library/golang:pull"})
        try:
            with urllib.request.urlopen(f"{auth}?{query}", timeout=TIMEOUT) as r:
                headers["Authorization"] = "Bearer " + json.load(r)["token"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise Failure(f"{auth}: no token ({e})") from e
    url = f"{registry}/v2/library/golang/manifests/{tag}"
    req = urllib.request.Request(url, method="HEAD", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            digest = r.headers.get("Docker-Content-Digest", "")
    except (OSError, ValueError) as e:
        raise Failure(f"{url}: {e}") from e
    if not DIGEST_RE.match(digest):
        raise Failure(f"{url}: no digest in the answer ({digest!r})")
    return digest


def write(path, text):
    """Swap the file in whole, keeping its mode."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".pin-go.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        os.replace(tmp, path)
    except OSError:
        os.unlink(tmp)
        raise


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Pin the engine's Go image to the image its tag names today.",
        **({"color": False} if sys.version_info >= (3, 14) else {}))
    p.add_argument("--root", default=os.path.join(os.path.dirname(__file__), "..", ".."),
                   help="the checkout (default: the one this script is in)")
    p.add_argument("--digest", help="pin this sha256:HEX instead of asking the registry")
    p.add_argument("--registry", default=REGISTRY, help=argparse.SUPPRESS)
    p.add_argument("--auth", default=AUTH, help=argparse.SUPPRESS)
    args = p.parse_args(argv)

    path = os.path.join(args.root, DOCKERFILE)
    try:
        text, m = read_from(path)
        tag, old = m.group(1), m.group(2)
        if args.digest is not None:
            if not DIGEST_RE.match(args.digest):
                raise Failure(f"--digest {args.digest!r} is not sha256: and 64 hex digits")
            new = args.digest
        else:
            new = tag_digest(tag, args.registry, args.auth)
        if new == old:
            print(f"go: golang:{tag} already pinned to {new}")
            return 0
        write(path, text[:m.start()] + f"FROM golang:{tag}@{new}" + text[m.end():])
    except Failure as e:
        print(f"pin-go.py: {e}", file=sys.stderr)
        return 1
    print(f"go: golang:{tag} pinned to {new}" + (f" (was {old})" if old else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
