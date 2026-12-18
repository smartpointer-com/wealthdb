#!/usr/bin/env python3
"""apt.py — the apt repository of wealthdb's releases.

The repository is the git repository smartpointer-com/apt, which GitHub
Pages serves at apt.smartpointer.com. Its git tree holds the index under
dists/, signed, and the key that signs it, wealthdb.asc. The packages
are not in git: each is a file of a wealthdb release, which the Pages
workflow downloads and holds to the index (site).

    apt.py write DEB REPO
        Put the package DEB into REPO's index: the Packages file of its
        architecture lists it, with its size and sha256. The index keeps
        the newest three versions of each package. A version older than
        those changes nothing. Also writes what REPO's Pages workflow
        runs: the workflow, a copy of pages.yml beside this file, and
        apt.py, a copy of this file.
    apt.py release REPO
        Print the Release file of REPO's index: the hash of each
        Packages file. Signed, it becomes dists/stable/InRelease.
    apt.py verify REPO INRELEASE
        Whether INRELEASE is signed with the key of REPO's wealthdb.asc
        and names REPO's Packages files as they are.
    apt.py site REPO OUT [--releases URL]
        Write the site into the empty folder OUT: the verified index,
        each package it names, held to its size and sha256, the key and
        the sources file. A package is the file of that name on the
        release of its version, under URL (wealthdb's releases).
    apt.py sources REPO
        Print the sources file a computer puts in
        /etc/apt/sources.list.d: the site's address and REPO's key.
    apt.py fingerprint REPO
        Print the fingerprint of the key in REPO's wealthdb.asc.
    apt.py served REPO
        Whether the site serves REPO's index as it is: its
        dists/stable/InRelease and each Packages file.

WEALTHDB_APT_URL is the site's address (https://apt.smartpointer.com).
SOURCE_DATE_EPOCH fixes the date that release writes.

Exit status: 0 done, or yes; 1 a refusal or no, with a line on stderr
that says why; 2 a usage error; 4 a site or a release that could not be
read. verify and site need gpgv; fingerprint needs gpg.
"""

import argparse
import base64
import dataclasses
import hashlib
import http.client
import io
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

URL = os.environ.get("WEALTHDB_APT_URL") or "https://apt.smartpointer.com"
RELEASES = "https://github.com/smartpointer-com/wealthdb/releases/download"
SUITE = "stable"
COMPONENT = "main"
DIST = f"dists/{SUITE}"
INRELEASE = f"{DIST}/InRelease"
KEY = "wealthdb.asc"
SOURCES = "wealthdb.sources"
WORKFLOW = ".github/workflows/pages.yml"
KEEP = 3
ORIGIN = "SmartPointer AG"
HERE = pathlib.Path(__file__).resolve().parent


class Refused(Exception):
    """The input is not what the command needs; the message says why."""


class Unread(Exception):
    """A site or a release could not be read."""


@dataclasses.dataclass
class Entry:
    """One package of a Packages file: its paragraph, and the fields the
    index orders and finds it by."""

    text: str
    package: str
    version: str
    arch: str
    filename: str
    size: int
    sha256: str


def fields(paragraph):
    """The fields of one deb822 paragraph, by name. A continuation line
    belongs to the field above it."""
    out, name = {}, None
    for line in paragraph.splitlines():
        if line[:1] in (" ", "\t") and name:
            out[name] += "\n" + line
        elif ":" in line:
            name, _, value = line.partition(":")
            out[name] = value.strip()
    return out


def version_key(version):
    """The order of a release's version, such as 1.2.3. A release is
    three numbers, so a numeric order is dpkg's order."""
    if not re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", version):
        raise Refused(f"'{version}' is no release version such as 1.2.3")
    return tuple(int(p) for p in version.split("."))


def entry(text):
    f = fields(text)
    for name in ("Package", "Version", "Architecture", "Filename", "Size", "SHA256"):
        if not f.get(name):
            raise Refused(f"a package of the index has no {name}")
    return Entry(text, f["Package"], f["Version"], f["Architecture"], f["Filename"],
                 int(f["Size"]), f["SHA256"])


def ar_members(path):
    """The members of the ar archive a Debian package is: name, bytes.
    data.tar is skipped, unread."""
    with open(path, "rb") as fh:
        if fh.read(8) != b"!<arch>\n":
            raise Refused(f"{path} is no Debian package")
        while header := fh.read(60):
            if len(header) < 60:
                raise Refused(f"{path} ends inside an ar header")
            name = header[:16].decode("ascii", "replace").strip().rstrip("/")
            size = int(header[48:58])
            if name.startswith("data.tar"):
                fh.seek(size + (size & 1), os.SEEK_CUR)
                continue
            yield name, fh.read(size)
            fh.seek(size & 1, os.SEEK_CUR)


def unzstd(data):
    try:
        from compression import zstd  # Python 3.14
    except ImportError:
        try:
            return subprocess.run(["zstd", "-dcq"], input=data, capture_output=True, check=True).stdout
        except FileNotFoundError:
            raise Refused("a zstd control archive needs Python 3.14 or the zstd command") from None
    return zstd.decompress(data)


def control_of(deb):
    """The control file of the Debian package DEB, as its text."""
    for name, data in ar_members(deb):
        if not name.startswith("control.tar"):
            continue
        if name.endswith(".zst"):
            data = unzstd(data)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as t:
            for m in t.getmembers():
                if m.name in ("./control", "control") and m.isfile():
                    return t.extractfile(m).read().decode()
        raise Refused(f"{deb} has no control file")
    raise Refused(f"{deb} has no control archive")


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def packages_file(arch):
    return f"{DIST}/{COMPONENT}/binary-{arch}/Packages"


def read_packages(repo):
    """Every package REPO's index lists, by the path of its Packages file."""
    out = {}
    for path in sorted(pathlib.Path(repo).glob(f"{DIST}/{COMPONENT}/binary-*/Packages")):
        rel = path.relative_to(repo).as_posix()
        out[rel] = [entry(p.strip("\n")) for p in re.split(r"\n\s*\n", path.read_text()) if p.strip()]
    return out


def write(deb, repo):
    deb, repo = pathlib.Path(deb), pathlib.Path(repo)
    if not repo.is_dir():
        raise Refused(f"{repo} is no folder")
    control = control_of(deb).strip("\n")
    f = fields(control)
    package, version, arch = f.get("Package"), f.get("Version"), f.get("Architecture")
    if not (package and version and arch):
        raise Refused(f"{deb}'s control names no package, version or architecture")
    version_key(version)
    if arch == "all":
        raise Refused(f"{deb} is for every architecture, which this index does not list")
    filename = f"pool/{COMPONENT}/{package[0]}/{package}/{deb.name}"
    text = f"{control}\nFilename: {filename}\nSize: {deb.stat().st_size}\nSHA256: {sha256_of(deb)}"
    path = packages_file(arch)
    entries = [e for e in read_packages(repo).get(path, [])
               if not (e.package == package and e.version == version)]
    entries.append(entry(text))
    entries.sort(key=lambda e: (e.package, tuple(-n for n in version_key(e.version))))
    kept, seen = [], {}
    for e in entries:
        seen[e.package] = seen.get(e.package, 0) + 1
        if seen[e.package] <= KEEP:
            kept.append(e)
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n\n".join(e.text for e in kept) + "\n")
    workflow = repo / WORKFLOW
    workflow.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(HERE / "pages.yml", workflow)
    shutil.copyfile(HERE / "apt.py", repo / "apt.py")


def release(repo):
    index = read_packages(repo)
    if not index:
        raise Refused(f"{repo} has no index: {packages_file('ARCH')}")
    stamp = time.gmtime(int(os.environ.get("SOURCE_DATE_EPOCH") or time.time()))
    days = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    date = (f"{days[stamp.tm_wday]}, {stamp.tm_mday:02d} {months[stamp.tm_mon - 1]} {stamp.tm_year} "
            + time.strftime("%H:%M:%S", stamp) + " UTC")
    archs = sorted({e.arch for entries in index.values() for e in entries})
    lines = [f"Origin: {ORIGIN}", f"Label: {ORIGIN}", f"Suite: {SUITE}", f"Codename: {SUITE}",
             f"Date: {date}", f"Architectures: {' '.join(archs)}", f"Components: {COMPONENT}",
             "Description: wealthdb's releases", "SHA256:"]
    for path in index:
        p = pathlib.Path(repo) / path
        lines.append(f" {sha256_of(p)} {p.stat().st_size} {path.removeprefix(DIST + '/')}")
    return "\n".join(lines) + "\n"


def public_key(repo):
    """The armored public key of REPO's wealthdb.asc, refusing anything
    else: a secret key never belongs in the repository."""
    path = pathlib.Path(repo) / KEY
    try:
        text = path.read_text()
    except FileNotFoundError:
        raise Refused(f"{repo} has no {KEY}, the public key of the index's signature") from None
    if "PRIVATE KEY" in text:
        raise Refused(f"{path} holds a secret key; only the public key belongs there")
    blocks = re.findall(r"-----BEGIN PGP PUBLIC KEY BLOCK-----\n.*?\n-----END PGP PUBLIC KEY BLOCK-----",
                        text, re.S)
    if len(blocks) != 1:
        raise Refused(f"{path} holds {len(blocks)} armored public keys, not one")
    return blocks[0]


def dearmor(armored):
    """The binary key of an armored block, as gpgv reads a keyring."""
    body = armored.split("\n\n", 1)[1] if "\n\n" in armored else ""
    data = "".join(line for line in body.splitlines()
                   if line and not line.startswith(("=", "-----")))
    try:
        return base64.b64decode(data, validate=True)
    except ValueError:
        raise Refused("the key's armor does not decode") from None


def verify(repo, inrelease):
    """The signed text of INRELEASE, once its signature is the key's and
    it names each Packages file of REPO with its sha256 and size."""
    repo = pathlib.Path(repo)
    with tempfile.TemporaryDirectory() as tmp:
        keyring = pathlib.Path(tmp, "key.gpg")
        keyring.write_bytes(dearmor(public_key(repo)))
        try:
            # A home of its own: gpgv then trusts this key alone, never
            # a keyring of the computer's. The signed text comes on
            # stdout: gpgv 2.5 leaves a file it writes as FILE.part.
            r = subprocess.run(["gpgv", "--homedir", tmp, "--keyring", str(keyring),
                                "--output", "-", str(inrelease)],
                               capture_output=True, text=True)
        except FileNotFoundError:
            raise Refused("no gpgv here to check the signature") from None
        if r.returncode != 0:
            why = (r.stderr.strip().splitlines() or ["no reason given"])[-1]
            raise Refused(f"{inrelease} is not signed with the key of {KEY}: {why}")
    text = r.stdout
    f = fields(text)
    if f.get("Suite") != SUITE or COMPONENT not in f.get("Components", "").split():
        raise Refused(f"{inrelease} is not the index of {SUITE}/{COMPONENT}")
    index = read_packages(repo)
    if not index:
        raise Refused(f"{repo} has no index to check {inrelease} against")
    named = {}
    for line in f.get("SHA256", "").splitlines():
        parts = line.split()
        if len(parts) == 3:
            named[f"{DIST}/{parts[2]}"] = (parts[0], int(parts[1]))
    for path in index:
        p = repo / path
        if named.get(path) != (sha256_of(p), p.stat().st_size):
            raise Refused(f"{inrelease} does not name {path} as it is")
    return text


def sources(repo, url=None):
    key = public_key(repo)
    archs = sorted({e.arch for entries in read_packages(repo).values() for e in entries})
    lines = [
        "# wealthdb's releases, from SmartPointer AG's apt repository.",
        "# apt reads it only when the key below signs its index.",
        "Types: deb",
        f"URIs: {url or URL}",
        f"Suites: {SUITE}",
        f"Components: {COMPONENT}",
    ]
    if archs:
        lines.append(f"Architectures: {' '.join(archs)}")
    lines.append("Signed-By:")
    lines += [" " + (line or ".") for line in key.splitlines()]
    return "\n".join(lines) + "\n"


def fetch(url, dest, size, sha256):
    """Download URL to DEST, refusing a file of another size or sha256.
    Nothing is left at DEST when it is refused. A download that ends
    before its announced length is Unread: what came says nothing of the
    file."""
    part = dest.with_name(dest.name + ".part")
    h, n = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(url, timeout=60) as resp, open(part, "wb") as out:
            announced = resp.headers.get("Content-Length")
            while chunk := resp.read(1 << 20):
                h.update(chunk)
                n += len(chunk)
                if n > size:
                    break
                out.write(chunk)
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        part.unlink(missing_ok=True)
        raise Unread(f"{url}: {e}") from None
    # A read past SIZE stopped by itself, so only a shorter one is cut off.
    if n <= size and announced and n < int(announced):
        part.unlink(missing_ok=True)
        raise Unread(f"{url}: the download ended early")
    if n != size or h.hexdigest() != sha256:
        part.unlink(missing_ok=True)
        raise Refused(f"{url} is not the package the index names (its size or sha256 differs)")
    part.rename(dest)


def site(repo, out, releases=RELEASES):
    repo, out = pathlib.Path(repo), pathlib.Path(out)
    if out.exists() and any(out.iterdir()):
        raise Refused(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    verify(repo, repo / INRELEASE)
    index = read_packages(repo)
    for entries in index.values():
        for e in entries:
            dest = out / e.filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            fetch(f"{releases.rstrip('/')}/v{e.version}/{pathlib.PurePosixPath(e.filename).name}",
                  dest, e.size, e.sha256)
    for path in [INRELEASE, *index]:
        (out / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(repo / path, out / path)
    shutil.copyfile(repo / KEY, out / KEY)
    (out / SOURCES).write_text(sources(repo))


def fingerprint(repo):
    with tempfile.TemporaryDirectory() as home:
        try:
            r = subprocess.run(["gpg", "--homedir", home, "--batch", "--with-colons", "--show-keys"],
                               input=public_key(repo), capture_output=True, text=True)
        except FileNotFoundError:
            raise Refused("no gpg here") from None
    fprs = [line.split(":")[9] for line in r.stdout.splitlines() if line.startswith("fpr:")]
    if r.returncode != 0 or not fprs:
        raise Refused(f"gpg reads no key in {KEY}")
    return fprs[0]


def served(repo):
    """Whether the site serves REPO's index, byte for byte: InRelease and
    each Packages file. Its cache holds each file by itself, so one can be
    new while another is still the one before it."""
    repo = pathlib.Path(repo)
    if not (repo / INRELEASE).is_file():
        raise Refused(f"{repo} has no {INRELEASE}")
    for path in (INRELEASE, *read_packages(repo)):
        try:
            with urllib.request.urlopen(f"{URL}/{path}", timeout=30) as resp:
                theirs = resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
            raise Unread(f"{URL}/{path}: {e}") from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            raise Unread(f"{URL}/{path}: {e}") from None
        if theirs != (repo / path).read_bytes():
            return False
    return True


def main(argv=None):
    kw = {"color": False} if sys.version_info >= (3, 14) else {}
    p = argparse.ArgumentParser(prog="apt.py", description=__doc__.split("\n\n")[0], **kw)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("write", **kw)
    s.add_argument("deb")
    s.add_argument("repo")
    for name in ("release", "sources", "fingerprint", "served"):
        sub.add_parser(name, **kw).add_argument("repo")
    s = sub.add_parser("verify", **kw)
    s.add_argument("repo")
    s.add_argument("inrelease")
    s = sub.add_parser("site", **kw)
    s.add_argument("repo")
    s.add_argument("out")
    s.add_argument("--releases", default=RELEASES)
    a = p.parse_args(argv)
    try:
        if a.cmd == "write":
            write(a.deb, a.repo)
        elif a.cmd == "release":
            sys.stdout.write(release(a.repo))
        elif a.cmd == "verify":
            verify(a.repo, a.inrelease)
        elif a.cmd == "site":
            site(a.repo, a.out, a.releases)
        elif a.cmd == "sources":
            sys.stdout.write(sources(a.repo))
        elif a.cmd == "fingerprint":
            print(fingerprint(a.repo))
        elif a.cmd == "served":
            if not served(a.repo):
                print(f"apt.py: {URL} does not serve this index yet", file=sys.stderr)
                return 1
    except Refused as e:
        print(f"apt.py: {e}", file=sys.stderr)
        return 1
    except Unread as e:
        print(f"apt.py: {e}", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
