#!/usr/bin/env python3
"""Lock the wheels an installed copy fetches for a host collector.

A copy installed with Homebrew or the Debian package has no Python
environment of its own. A collector whose scripts run on the computer
and import packages gets one at its first run, made from
collectors/<name>/requirements.lock (shared/wrappers/host-lib.sh).
This script writes that file.

    lock-wheels.py [--root DIR] NAME...   lock each NAME that needs packages

For each target an installed copy runs on (TARGETS: a platform and a
Python version), pip resolves requirements.txt to wheels alone, so
nothing compiles on the computer that installs them. Each wheel is then
pinned by version and by the SHA-256 of every file PyPI has for that
version that fits the target: pip on a newer macOS or glibc picks
another file of the same version than the one resolved here. pytest
is left out; it runs the tests alone.

pip evaluates a dependency's markers against the Python and the
machine it runs on, not the target. So the closure is read again here
with each target's own markers. What the target needs and pip left out
is fetched as well, and what pip took and the target does not need is
left out of its section. The lock then depends only on
requirements.txt and PyPI, not on the computer that writes it.

A NAME whose requirements name no package beyond pytest has no lock,
and one it had is removed. A failed lock changes no file. It runs in
the Python base image (`make update-wheels`) and reads PyPI.
"""

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

from pip._vendor.packaging import tags
from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.utils import canonicalize_name, parse_wheel_filename

LOCK = "requirements.lock"
PYPI = "https://pypi.org/pypi"
TIMEOUT = 60
# The oldest platform each target resolves for: macOS 14 on Apple
# silicon (Homebrew's oldest), glibc 2.35 on x86-64 (Ubuntu 22.04).
MAC_FLOOR = (14, 0)
GLIBC_FLOOR = 35
# (name, platform, Python): the Python of each place an installed copy
# runs. Homebrew's formula and a `make install` on a Mac; Ubuntu
# 22.04, 24.04 and 26.04.
TARGETS = (
    ("macos-arm64-cp312", "macos", (3, 12)),
    ("macos-arm64-cp313", "macos", (3, 13)),
    ("macos-arm64-cp314", "macos", (3, 14)),
    ("linux-x86_64-cp310", "linux", (3, 10)),
    ("linux-x86_64-cp312", "linux", (3, 12)),
    ("linux-x86_64-cp314", "linux", (3, 14)),
)


class Failure(Exception):
    pass


def resolve_platforms(platform):
    """The platform tags pip resolves for: the oldest system first fits."""
    if platform == "macos":
        return list(tags.mac_platforms(MAC_FLOOR, "arm64"))
    return manylinux(GLIBC_FLOOR)


def manylinux(top):
    out = [f"manylinux_2_{m}_x86_64" for m in range(top, 4, -1)]
    return out + ["manylinux2014_x86_64", "manylinux2010_x86_64", "manylinux1_x86_64"]


def accepted_tags(platform, py):
    """Every tag a newer system of the target accepts, for the hashes."""
    if platform == "macos":
        plats = list(tags.mac_platforms((40, 0), "arm64"))
    else:
        plats = manylinux(80)
    interp = f"cp{py[0]}{py[1]}"
    return set(tags.cpython_tags(py, platforms=plats)) | set(
        tags.compatible_tags(py, interp, plats))


def environment(platform, py):
    """The marker environment of a target."""
    mac = platform == "macos"
    return {
        "implementation_name": "cpython",
        "implementation_version": f"{py[0]}.{py[1]}.0",
        "os_name": "posix",
        "platform_machine": "arm64" if mac else "x86_64",
        "platform_python_implementation": "CPython",
        "platform_release": "",
        "platform_system": "Darwin" if mac else "Linux",
        "platform_version": "",
        "python_full_version": f"{py[0]}.{py[1]}.0",
        "python_version": f"{py[0]}.{py[1]}",
        "sys_platform": "darwin" if mac else "linux",
    }


def requirements(path):
    """The requirements of a requirements.txt, pytest left out."""
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            req = Requirement(line)
            if canonicalize_name(req.name) != "pytest":
                out.append(req)
    return out


def applies(req, env, extras=()):
    if req.marker is None:
        return True
    return any(req.marker.evaluate({**env, "extra": e}) for e in (extras or ("",)))


def without_marker(req):
    """A requirement as pip takes it once its marker has been evaluated."""
    extras = f"[{','.join(sorted(req.extras))}]" if req.extras else ""
    return f"{req.name}{extras}{req.specifier}"


def wheel_requires(path):
    """The Requires-Dist lines of a wheel's METADATA."""
    with zipfile.ZipFile(path) as z:
        meta = next(n for n in z.namelist()
                    if n.endswith(".dist-info/METADATA") and n.count("/") == 1)
        text = z.read(meta).decode("utf-8")
    out = []
    for line in text.split("\n\n", 1)[0].splitlines():
        if line.startswith("Requires-Dist:"):
            out.append(Requirement(line.split(":", 1)[1].strip()))
    return out


def closure(wheels, top, env):
    """The target's closure of top over wheels: the requirements it
    needs that no wheel meets, and the wheels it reaches, in their
    order. A requirement's extras decide which of its own dependencies
    count. A wheel of a version a requirement excludes fails the lock."""
    have = {}
    for w in wheels:
        name, version, _, _ = parse_wheel_filename(os.path.basename(w))
        have[canonicalize_name(name)] = (w, version)
    want = [r for r in top if applies(r, env)]
    seen, out = set(), []
    while want:
        req = want.pop()
        name = canonicalize_name(req.name)
        if name not in have:
            if name not in {canonicalize_name(r.name) for r in out}:
                out.append(req)
            continue
        w, version = have[name]
        if not req.specifier.contains(version, prereleases=True):
            raise Failure(f"{env['sys_platform']} {env['python_version']}: "
                          f"{req.name}{req.specifier} is needed, and {version} is resolved")
        key = (name, tuple(sorted(req.extras)))
        if key in seen:
            continue
        seen.add(key)
        want += [d for d in wheel_requires(w) if applies(d, env, tuple(req.extras))]
    reached = {have[name][0] for name, _ in seen}
    return out, [w for w in wheels if w in reached]


def pypi_files(name, version):
    url = f"{PYPI}/{name}/{version}/json"
    with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
        return json.load(r)["urls"]


def fitting_hashes(files, accepted):
    """The SHA-256 of every wheel among files that a target accepts."""
    out = set()
    for f in files:
        fn = f["filename"]
        if not fn.endswith(".whl"):
            continue
        if parse_wheel_filename(fn)[3] & accepted:
            out.add(f["digests"]["sha256"])
    return sorted(out)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def section(target, platform, py, reqs, tmp):
    """The lines of one target's section."""
    env = environment(platform, py)
    top = [r for r in reqs if applies(r, env)]
    dest = os.path.join(tmp, target)
    cmd = [sys.executable, "-m", "pip", "download", "-q", "--disable-pip-version-check",
           "--only-binary=:all:", "--implementation", "cp",
           "--python-version", f"{py[0]}.{py[1]}", "--dest", dest]
    for p in resolve_platforms(platform):
        cmd += ["--platform", p]
    # What pip left out by its own markers is fetched on its own, then
    # the closure is read again, until nothing is missing. Only the
    # wheels the closure reaches are pinned.
    fetch, extra = top, []
    for _ in range(10):
        res = subprocess.run(cmd + extra + [without_marker(r) for r in fetch],
                             capture_output=True, text=True)
        if res.returncode != 0:
            raise Failure(f"{target}: pip could not resolve: {res.stderr.strip()[-600:]}")
        fetched = sorted(os.path.join(dest, w) for w in os.listdir(dest))
        fetch, wheels = closure(fetched, top, env)
        extra = ["--no-deps"]
        if not fetch:
            break
    else:
        raise Failure(f"{target}: still missing after ten rounds: {fetch}")
    accepted = accepted_tags(platform, py)
    lines, size = [], 0
    for w in wheels:
        name, version, _, _ = parse_wheel_filename(os.path.basename(w))
        hashes = fitting_hashes(pypi_files(name, str(version)), accepted)
        if sha256(w) not in hashes:
            raise Failure(f"{target}: {os.path.basename(w)} is not a file PyPI lists")
        size += os.path.getsize(w)
        lines.append(f"{name}=={version} " + " ".join(f"--hash=sha256:{h}" for h in hashes))
    mb = max(1, math.ceil(size / 1_000_000))
    return [f"[{target}] {mb} MB"] + sorted(lines)


def lock_text(name, req_sha, sections):
    head = [
        f"# The Python packages an installed copy of {name} fetches at its",
        "# first run, for each platform and Python: every wheel pinned by",
        "# version and by SHA-256 (shared/wrappers/host-lib.sh). Written by",
        "# `make update-wheels` from requirements.txt; not edited by hand.",
        f"# requirements.txt sha256:{req_sha}",
    ]
    body = []
    for s in sections:
        body += [""] + s
    return "\n".join(head + body) + "\n"


def build(root, name):
    """NAME's lock text, or None when it needs no packages."""
    req_path = os.path.join(root, "collectors", name, "requirements.txt")
    reqs = requirements(req_path)
    if not reqs:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        sections = [section(t, p, py, reqs, tmp) for t, p, py in TARGETS]
    print(f"{name}: " + ", ".join(s[0].strip("[").replace("]", ":") for s in sections))
    return lock_text(name, sha256(req_path), sections)


def write(root, name, text):
    folder = os.path.join(root, "collectors", name)
    out = os.path.join(folder, LOCK)
    if text is None:
        if os.path.exists(out):
            os.remove(out)
            print(f"{name}: needs no packages; {LOCK} removed")
        return
    fd, part = tempfile.mkstemp(dir=folder, prefix=f".{LOCK}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(part, 0o644)
        os.replace(part, out)
    except BaseException:
        os.unlink(part)
        raise


def main(argv):
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        # No color in the help (AGENTS.md §6).
        **({"color": False} if sys.version_info >= (3, 14) else {}))
    ap.add_argument("--root", default=".")
    ap.add_argument("names", nargs="+")
    args = ap.parse_args(argv)
    try:
        texts = {name: build(args.root, name) for name in args.names}
        for name, text in texts.items():
            write(args.root, name, text)
    except (Failure, OSError) as e:
        print(f"lock-wheels: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
