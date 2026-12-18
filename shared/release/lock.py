#!/usr/bin/env python3
"""lock.py VERSION OWNER [NAME...] — print the images.lock of release VERSION.

The lock names, for each collector that runs in a container (each NAME,
else every collectors/*/Dockerfile of this tree), its image
ghcr.io/OWNER/wealthdb-NAME at the tag VERSION, pinned by the digest of
the index the registry holds for that tag. An installed copy runs these
images (shared/wrappers/wrapper-lib.sh, _wrapper_lock_image):

    # wealthdb v1.2.3: the image of each collector that runs in a container
    chase ghcr.io/OWNER/wealthdb-chase@sha256:<64 hex>

The lines are sorted by name, so two runs over the same images write the
same bytes: the release check writes the lock right after its push, and
the release's maintainer writes it again to compare.

A tag the registry lacks, or an index without both linux/amd64 and
linux/arm64, stops the lock with status 1: it lists the release's images
whole or not at all. The digest is that of the index's own bytes.

The registry is asked as the Docker registry API has it: without a
token first, then with one from the realm a 401 names. That works for a
public package. GHCR_TOKEN, a GitHub token that may read the packages,
is sent to the realm, for packages not yet public (the release check's
own token). WEALTHDB_REGISTRY names another registry than ghcr.io, as
http://HOST:PORT for a test. Standard library only.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

INDEX_TYPES = ("application/vnd.oci.image.index.v1+json",
               "application/vnd.docker.distribution.manifest.list.v2+json")
PLATFORMS = ("linux/amd64", "linux/arm64")
ROOT = Path(__file__).resolve().parents[2]


class LockError(Exception):
    pass


def _get(url: str, headers: dict[str, str]) -> tuple[bytes, dict[str, str]]:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 - the registry's own URL
        return resp.read(), dict(resp.headers)


def _challenge(header: str) -> dict[str, str]:
    """The fields of a `WWW-Authenticate: Bearer realm=...,...` header."""
    if not header.lower().startswith("bearer "):
        raise LockError(f"the registry asks for no bearer token: {header!r}")
    return dict(re.findall(r'(\w+)="([^"]*)"', header))


def _token(challenge: dict[str, str]) -> str:
    realm = challenge.get("realm", "")
    if not realm.startswith("https://") and not realm.startswith("http://127.0.0.1"):
        raise LockError(f"the registry names no token service to trust: {realm!r}")
    query = {k: v for k, v in challenge.items() if k in ("service", "scope")}
    headers = {}
    secret = os.environ.get("GHCR_TOKEN", "")
    if secret:
        pair = base64.b64encode(f"token:{secret}".encode()).decode()
        headers["Authorization"] = f"Basic {pair}"
    body, _ = _get(f"{realm}?{urllib.parse.urlencode(query)}", headers)
    try:
        doc = json.loads(body)
    except ValueError:
        raise LockError("the token service answered no JSON") from None
    token = (doc.get("token") or doc.get("access_token")) if isinstance(doc, dict) else None
    # http.client refuses a header of other characters, and quotes it.
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
        raise LockError("the token service answered no token")
    return token


def index(base: str, repo: str, tag: str) -> bytes:
    """The bytes of the index the registry at base holds for repo:tag."""
    url = f"{base}/v2/{repo}/manifests/{urllib.parse.quote(tag)}"
    headers = {"Accept": ", ".join(INDEX_TYPES)}
    try:
        body, _ = _get(url, headers)
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise LockError(f"{repo}:{tag}: the registry answered HTTP {e.code}") from None
        try:
            token = _token(_challenge(e.headers.get("WWW-Authenticate", "")))
        except urllib.error.HTTPError as e2:
            raise LockError(f"{repo}: the registry gives no token to read it (HTTP {e2.code}); "
                            "a package that is not public needs GHCR_TOKEN") from None
        headers["Authorization"] = f"Bearer {token}"
        try:
            body, _ = _get(url, headers)
        except urllib.error.HTTPError as e2:
            raise LockError(f"{repo}:{tag}: the registry answered HTTP {e2.code}") from None
    return body


def check(repo: str, tag: str, body: bytes) -> str:
    """The digest of an index that holds both PLATFORMS, or LockError."""
    try:
        doc = json.loads(body)
    except ValueError:
        raise LockError(f"{repo}:{tag}: the answer is no JSON") from None
    if doc.get("mediaType") not in INDEX_TYPES:
        raise LockError(f"{repo}:{tag} is no index of images for several platforms "
                        f"({doc.get('mediaType')})")
    held = {f"{m.get('platform', {}).get('os')}/{m.get('platform', {}).get('architecture')}"
            for m in doc.get("manifests", [])}
    missing = [p for p in PLATFORMS if p not in held]
    if missing:
        raise LockError(f"{repo}:{tag} holds no image for {', '.join(missing)}")
    return "sha256:" + hashlib.sha256(body).hexdigest()


def collectors() -> list[str]:
    """Every collector of this tree that runs in a container."""
    return sorted(p.parent.name for p in (ROOT / "collectors").glob("*/Dockerfile"))


def lock(version: str, owner: str, names: list[str]) -> str:
    base = os.environ.get("WEALTHDB_REGISTRY", "https://ghcr.io").rstrip("/")
    host = urllib.parse.urlsplit(base).netloc
    lines = [f"# wealthdb v{version}: the image of each collector that runs in a container"]
    for name in sorted(names):
        repo = f"{owner}/wealthdb-{name}"
        digest = check(repo, version, index(base, repo, version))
        lines.append(f"{name} {host}/{repo}@{digest}")
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    version, owner, names = argv[0], argv[1], argv[2:]
    if not re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", version):
        print(f"lock.py: {version!r} is no version such as 1.2.3 (the tag without its v)", file=sys.stderr)
        return 2
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", owner):
        print(f"lock.py: {owner!r} is no owner name in lower case", file=sys.stderr)
        return 2
    try:
        sys.stdout.write(lock(version, owner, names or collectors()))
    except (LockError, OSError, ValueError, http.client.HTTPException) as e:
        print(f"lock.py: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
