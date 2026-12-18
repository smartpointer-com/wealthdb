"""Unit tests of shared/apt/apt.py: the index of the apt repository, its
signature, its site and its sources file. The keys are throwaway ones,
made with gpg in a home of their own; a test that needs gpg is skipped
where there is none."""

import contextlib
import functools
import hashlib
import http.server
import io
import os
import pathlib
import shutil
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import apt  # noqa: E402

HAVE_GPG = bool(shutil.which("gpg") and shutil.which("gpgv"))
needs_gpg = unittest.skipUnless(HAVE_GPG, "no gpg here")


def control(version="1.0.0", package="wealthdb", arch="amd64"):
    return (f"Package: {package}\nVersion: {version}\nArchitecture: {arch}\n"
            "Maintainer: Example <hello@example.invalid>\nDepends: python3 (>= 3.10)\n"
            "Description: a package of the test\n second line of the description\n")


def tar_of(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def compress(data, kind):
    if kind == "gz":
        import gzip
        return gzip.compress(data, mtime=0)
    if kind == "xz":
        import lzma
        return lzma.compress(data)
    try:
        from compression import zstd
        return zstd.compress(data)
    except ImportError:
        return subprocess.run(["zstd", "-q"], input=data, capture_output=True, check=True).stdout


def ar_member(name, data):
    head = f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}`\n".encode()
    return head + data + (b"\n" if len(data) % 2 else b"")


def make_deb(folder, text=None, kind="gz", payload=b"", name=None):
    """A Debian package of the control TEXT, its control archive
    compressed with KIND, in FOLDER."""
    text = text or control()
    f = apt.fields(text)
    path = pathlib.Path(folder) / (name or f"{f['Package']}_{f['Version']}_{f['Architecture']}.deb")
    ctl = compress(tar_of({"./control": text.encode()}), kind)
    data = compress(tar_of({"./usr/share/doc/x": payload or f["Version"].encode()}), "gz")
    path.write_bytes(b"!<arch>\n" + ar_member("debian-binary", b"2.0\n")
                     + ar_member(f"control.tar.{kind}", ctl) + ar_member("data.tar.gz", data))
    return path


def can_zstd():
    try:
        from compression import zstd  # noqa: F401
        return True
    except ImportError:
        return bool(shutil.which("zstd"))


class Gpg:
    """A gpg home of its own with one key, made without a passphrase."""

    def __init__(self, folder, name):
        self.home = pathlib.Path(folder) / f"g-{name}"
        self.home.mkdir(mode=0o700)
        self.run("--passphrase", "", "--quick-gen-key", f"{name} <{name}@example.invalid>", "ed25519", "sign", "never")
        self.armored = self.run("--armor", "--export").stdout
        self.fpr = [line.split(":")[9] for line in self.run("--with-colons", "--list-keys").stdout.splitlines()
                    if line.startswith("fpr:")][0]

    def run(self, *args):
        return subprocess.run(["gpg", "--homedir", str(self.home), "--batch", "--quiet", *args],
                              capture_output=True, text=True, check=True)

    def clearsign(self, src, dest):
        self.run("--yes", "--digest-algo", "SHA512", "--output", str(dest), "--clearsign", str(src))

    def close(self):
        subprocess.run(["gpgconf", "--homedir", str(self.home), "--kill", "gpg-agent"], capture_output=True)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.debs = self.tmp / "debs"
        self.debs.mkdir()

    def gpg(self, name="key"):
        g = Gpg(self.tmp, name)
        self.addCleanup(g.close)
        return g

    def listen(self, handler):
        """The address of a loopback server that answers with HANDLER."""
        # socketserver's server: http.server's looks up the host's name
        # first, which takes seconds on some Macs.
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def packages(self):
        return (self.repo / apt.packages_file("amd64")).read_text()

    def versions(self):
        return [e.version for e in apt.read_packages(self.repo)[apt.packages_file("amd64")]]

    def signed_repo(self, versions=("1.0.0",)):
        """REPO with an index of VERSIONS, signed with a key of its own;
        the packages are under DEBS as a release keeps them."""
        g = self.gpg()
        (self.repo / apt.KEY).write_text(g.armored)
        for v in versions:
            folder = self.debs / f"v{v}"
            folder.mkdir()
            apt.write(make_deb(folder, control(v)), self.repo)
        (self.tmp / "Release").write_text(apt.release(self.repo))
        g.clearsign(self.tmp / "Release", self.repo / apt.INRELEASE)
        return g


class TestControl(Case):
    def test_reads_the_control_file_of_each_compression(self):
        kinds = ["gz", "xz"] + (["zst"] if can_zstd() else [])
        for kind in kinds:
            with self.subTest(kind=kind):
                deb = make_deb(self.debs, kind=kind, name=f"{kind}.deb")
                self.assertEqual(apt.control_of(deb), control())

    def test_refuses_a_file_that_is_no_package(self):
        bad = self.tmp / "x.deb"
        bad.write_bytes(b"not an archive")
        with self.assertRaisesRegex(apt.Refused, "no Debian package"):
            apt.control_of(bad)

    def test_refuses_a_package_without_a_control_archive(self):
        deb = self.tmp / "x.deb"
        deb.write_bytes(b"!<arch>\n" + ar_member("debian-binary", b"2.0\n"))
        with self.assertRaisesRegex(apt.Refused, "no control archive"):
            apt.control_of(deb)


class TestWrite(Case):
    def test_lists_the_package_with_its_place_size_and_sha256(self):
        deb = make_deb(self.debs)
        apt.write(deb, self.repo)
        text = self.packages()
        self.assertTrue(text.startswith(control()))
        self.assertIn("Filename: pool/main/w/wealthdb/wealthdb_1.0.0_amd64.deb\n", text)
        self.assertIn(f"Size: {deb.stat().st_size}\n", text)
        self.assertIn(f"SHA256: {hashlib.sha256(deb.read_bytes()).hexdigest()}\n", text)

    def test_writes_what_the_pages_workflow_runs(self):
        apt.write(make_deb(self.debs), self.repo)
        here = pathlib.Path(apt.__file__).parent
        self.assertEqual((self.repo / apt.WORKFLOW).read_bytes(), (here / "pages.yml").read_bytes())
        self.assertEqual((self.repo / "apt.py").read_bytes(), (here / "apt.py").read_bytes())

    def test_lists_the_newest_versions_first_and_keeps_three(self):
        for v in ("1.0.0", "1.10.0", "1.2.0", "1.9.1"):
            apt.write(make_deb(self.debs, control(v)), self.repo)
        self.assertEqual(self.versions(), ["1.10.0", "1.9.1", "1.2.0"])

    def test_an_older_version_than_those_kept_changes_nothing(self):
        for v in ("2.0.0", "2.1.0", "2.2.0"):
            apt.write(make_deb(self.debs, control(v)), self.repo)
        before = self.packages()
        apt.write(make_deb(self.debs, control("1.0.0")), self.repo)
        self.assertEqual(self.packages(), before)

    def test_a_version_written_again_replaces_its_entry(self):
        apt.write(make_deb(self.debs, payload=b"first"), self.repo)
        deb = make_deb(self.debs, payload=b"second")
        apt.write(deb, self.repo)
        entries = apt.read_packages(self.repo)[apt.packages_file("amd64")]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].sha256, hashlib.sha256(deb.read_bytes()).hexdigest())

    def test_keeps_another_package_of_the_architecture(self):
        apt.write(make_deb(self.debs, control("1.0.0", package="other")), self.repo)
        apt.write(make_deb(self.debs), self.repo)
        names = [e.package for e in apt.read_packages(self.repo)[apt.packages_file("amd64")]]
        self.assertEqual(names, ["other", "wealthdb"])

    def test_each_architecture_has_a_packages_file_of_its_own(self):
        apt.write(make_deb(self.debs), self.repo)
        apt.write(make_deb(self.debs, control(arch="arm64")), self.repo)
        self.assertEqual(sorted(apt.read_packages(self.repo)),
                         [apt.packages_file("amd64"), apt.packages_file("arm64")])

    def test_refuses_what_the_index_does_not_list(self):
        cases = {"every architecture": control(arch="all"), "1.2.3": control("1.0.0~rc1"),
                 "1.2.3 of two parts": control("1.2"), "1.2.3 of four parts": control("1.2.3.4")}
        for why, text in cases.items():
            with self.subTest(why=why), self.assertRaisesRegex(apt.Refused, why.split()[0]):
                apt.write(make_deb(self.debs, text, name="x.deb"), self.repo)
        with self.assertRaisesRegex(apt.Refused, "no folder"):
            apt.write(make_deb(self.debs), self.tmp / "absent")


class TestRelease(Case):
    def test_names_each_packages_file_by_its_sha256_and_size(self):
        apt.write(make_deb(self.debs), self.repo)
        with mock_env(SOURCE_DATE_EPOCH="0"):
            text = apt.release(self.repo)
        p = self.repo / apt.packages_file("amd64")
        self.assertIn("Suite: stable\nCodename: stable\nDate: Thu, 01 Jan 1970 00:00:00 UTC\n", text)
        self.assertIn("Architectures: amd64\nComponents: main\n", text)
        self.assertTrue(text.endswith(
            f"SHA256:\n {hashlib.sha256(p.read_bytes()).hexdigest()} {p.stat().st_size} main/binary-amd64/Packages\n"))

    def test_refuses_a_repository_without_an_index(self):
        with self.assertRaisesRegex(apt.Refused, "no index"):
            apt.release(self.repo)


KEY = ("-----BEGIN PGP PUBLIC KEY BLOCK-----\n\nmDMEAAAAABYJKwYBBAHaRw8BAQdA\n=abcd\n"
       "-----END PGP PUBLIC KEY BLOCK-----\n")


class TestSources(Case):
    def test_holds_the_address_and_the_key_apt_reads(self):
        (self.repo / apt.KEY).write_text(KEY)
        apt.write(make_deb(self.debs), self.repo)
        text = apt.sources(self.repo, "https://apt.example.invalid")
        lines = text.splitlines()
        self.assertTrue(all(line.startswith("# ") for line in lines[:2]))
        self.assertEqual(lines[2:9], [
            "Types: deb", "URIs: https://apt.example.invalid", "Suites: stable", "Components: main",
            "Architectures: amd64", "Signed-By:", " -----BEGIN PGP PUBLIC KEY BLOCK-----"])
        self.assertEqual(lines[9:], [" .", " mDMEAAAAABYJKwYBBAHaRw8BAQdA", " =abcd",
                                     " -----END PGP PUBLIC KEY BLOCK-----"])

    def test_refuses_a_secret_key_and_a_file_of_two_keys(self):
        for text, why in [(KEY.replace("PUBLIC", "PRIVATE"), "secret key"), (KEY + KEY, "2 armored")]:
            with self.subTest(why=why):
                (self.repo / apt.KEY).write_text(text)
                with self.assertRaisesRegex(apt.Refused, why):
                    apt.sources(self.repo)
        (self.repo / apt.KEY).unlink()
        with self.assertRaisesRegex(apt.Refused, "no wealthdb.asc"):
            apt.sources(self.repo)


@needs_gpg
class TestKey(Case):
    def test_dearmor_gives_the_key_gpg_exports(self):
        g = self.gpg()
        (self.repo / apt.KEY).write_text(g.armored)
        binary = subprocess.run(["gpg", "--homedir", str(g.home), "--batch", "--export"],
                                capture_output=True, check=True).stdout
        self.assertEqual(apt.dearmor(apt.public_key(self.repo)), binary)

    def test_fingerprint_is_the_keys(self):
        g = self.gpg()
        (self.repo / apt.KEY).write_text(g.armored)
        self.assertEqual(apt.fingerprint(self.repo), g.fpr)


@needs_gpg
class TestVerify(Case):
    def test_accepts_the_index_the_key_signs(self):
        self.signed_repo()
        self.assertIn("Suite: stable", apt.verify(self.repo, self.repo / apt.INRELEASE))

    def test_refuses_a_signature_of_another_key(self):
        self.signed_repo()
        other = self.gpg("other")
        other.clearsign(self.tmp / "Release", self.repo / apt.INRELEASE)
        with self.assertRaisesRegex(apt.Refused, "not signed with the key"):
            apt.verify(self.repo, self.repo / apt.INRELEASE)

    def test_trusts_no_keyring_of_the_computer(self):
        self.signed_repo()
        other = self.gpg("other")
        other.clearsign(self.tmp / "Release", self.repo / apt.INRELEASE)
        # The other key in the default keyring gpgv would read.
        export = subprocess.run(["gpg", "--homedir", str(other.home), "--batch", "--export"],
                                capture_output=True, check=True).stdout
        subprocess.run(["gpg", "--homedir", str(other.home), "--batch", "--no-default-keyring",
                        "--keyring", str(other.home / "trustedkeys.kbx"), "--import"],
                       input=export, capture_output=True, check=True)
        with mock_env(GNUPGHOME=str(other.home)), self.assertRaises(apt.Refused):
            apt.verify(self.repo, self.repo / apt.INRELEASE)

    def test_refuses_an_index_changed_after_the_signature(self):
        self.signed_repo()
        p = self.repo / apt.packages_file("amd64")
        p.write_text(p.read_text().replace("Size:", "Size: 1\nX-Size:"))
        with self.assertRaisesRegex(apt.Refused, "does not name"):
            apt.verify(self.repo, self.repo / apt.INRELEASE)

    def test_refuses_an_unsigned_file(self):
        self.signed_repo()
        with self.assertRaisesRegex(apt.Refused, "not signed with the key"):
            apt.verify(self.repo, self.tmp / "Release")


@needs_gpg
class TestSite(Case):
    def releases(self):
        return self.debs.as_uri()

    def test_writes_the_index_each_package_the_key_and_the_sources_file(self):
        self.signed_repo(("1.0.0", "1.1.0"))
        out = self.tmp / "site"
        apt.site(self.repo, out, self.releases())
        for v in ("1.0.0", "1.1.0"):
            name = f"wealthdb_{v}_amd64.deb"
            self.assertEqual((out / "pool/main/w/wealthdb" / name).read_bytes(),
                             (self.debs / f"v{v}" / name).read_bytes())
        for path in (apt.INRELEASE, apt.packages_file("amd64"), apt.KEY):
            self.assertEqual((out / path).read_bytes(), (self.repo / path).read_bytes())
        self.assertEqual((out / apt.SOURCES).read_text(), apt.sources(self.repo))

    def test_refuses_a_package_that_differs_from_the_index(self):
        self.signed_repo()
        make_deb(self.debs / "v1.0.0", payload=b"another build")
        out = self.tmp / "site"
        with self.assertRaisesRegex(apt.Refused, "not the package the index names"):
            apt.site(self.repo, out, self.releases())
        self.assertEqual([p.name for p in out.rglob("*.deb*")], [])

    def test_a_release_file_that_cannot_be_read_is_unread(self):
        self.signed_repo()
        shutil.rmtree(self.debs / "v1.0.0")
        with self.assertRaises(apt.Unread):
            apt.site(self.repo, self.tmp / "site", self.releases())

    def test_refuses_an_index_the_key_does_not_sign(self):
        self.signed_repo()
        self.gpg("other").clearsign(self.tmp / "Release", self.repo / apt.INRELEASE)
        with self.assertRaisesRegex(apt.Refused, "not signed"):
            apt.site(self.repo, self.tmp / "site", self.releases())

    def test_refuses_a_folder_that_is_not_empty(self):
        self.signed_repo()
        out = self.tmp / "site"
        out.mkdir()
        (out / "x").write_text("x")
        with self.assertRaisesRegex(apt.Refused, "not empty"):
            apt.site(self.repo, out, self.releases())


class TestFetch(Case):
    DATA = b"the package of the test"

    def fetch(self, handler, size):
        """What fetch downloads from HANDLER, for an index that names SIZE
        bytes of DATA. It leaves no .part file behind."""
        dest = self.tmp / "x.deb"
        try:
            apt.fetch(self.listen(handler) + "/x.deb", dest, size, hashlib.sha256(self.DATA[:size]).hexdigest())
        finally:
            self.assertEqual(list(self.tmp.glob("*.part")), [])
        return dest.read_bytes()

    def answering(self, body, announced):
        """A server that announces a body of ANNOUNCED bytes, sends BODY
        and closes the connection."""
        class Handler(Quiet):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(announced))
                self.end_headers()
                self.wfile.write(body)
        return Handler

    def test_a_whole_download_is_kept(self):
        self.assertEqual(self.fetch(self.answering(self.DATA, len(self.DATA)), len(self.DATA)), self.DATA)

    def test_a_download_that_ends_early_is_unread(self):
        with self.assertRaisesRegex(apt.Unread, "ended early"):
            self.fetch(self.answering(self.DATA[:5], len(self.DATA)), len(self.DATA))

    def test_a_whole_file_of_another_size_is_refused(self):
        for size in (len(self.DATA) - 1, len(self.DATA) + 1):
            with self.subTest(size=size), self.assertRaisesRegex(apt.Refused, "not the package"):
                self.fetch(self.answering(self.DATA, len(self.DATA)), size)


class TestServed(Case):
    def serve(self, folder):
        return self.listen(functools.partial(Quiet, directory=str(folder)))

    def test_compares_the_index_the_site_serves(self):
        packages = apt.packages_file("amd64")
        apt.write(make_deb(self.debs), self.repo)
        (self.repo / apt.INRELEASE).write_text("signed index\n")
        site = self.tmp / "site"
        (site / packages).parent.mkdir(parents=True)
        url = self.serve(site)
        with mock_attr(apt, "URL", url):
            self.assertFalse(apt.served(self.repo))
            (site / apt.INRELEASE).write_text("an older index\n")
            self.assertFalse(apt.served(self.repo))
            # The new InRelease, while the cache has no Packages file, or
            # the one before it.
            (site / apt.INRELEASE).write_text("signed index\n")
            self.assertFalse(apt.served(self.repo))
            (site / packages).write_text("an older list\n")
            self.assertFalse(apt.served(self.repo))
            shutil.copyfile(self.repo / packages, site / packages)
            self.assertTrue(apt.served(self.repo))

    def test_refuses_a_repository_without_a_signed_index(self):
        with self.assertRaisesRegex(apt.Refused, "no dists/stable/InRelease"):
            apt.served(self.repo)

    def test_a_site_that_does_not_answer_is_unread(self):
        (self.repo / apt.DIST).mkdir(parents=True)
        (self.repo / apt.INRELEASE).write_text("signed index\n")
        with mock_attr(apt, "URL", "http://127.0.0.1:9"), self.assertRaises(apt.Unread):
            apt.served(self.repo)


class TestMain(Case):
    def run_main(self, *argv):
        err = io.StringIO()
        out = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            rc = apt.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_exit_statuses(self):
        rc, _, err = self.run_main("release", str(self.repo))
        self.assertEqual((rc, err.startswith("apt.py: ")), (1, True))
        apt.write(make_deb(self.debs), self.repo)
        rc, out, _ = self.run_main("release", str(self.repo))
        self.assertEqual(rc, 0)
        self.assertIn("SHA256:", out)
        with mock_attr(apt, "URL", "http://127.0.0.1:9"):
            (self.repo / apt.INRELEASE).write_text("x")
            self.assertEqual(self.run_main("served", str(self.repo))[0], 4)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
            apt.main(["write"])
        self.assertEqual(e.exception.code, 2)


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@contextlib.contextmanager
def mock_env(**env):
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@contextlib.contextmanager
def mock_attr(obj, name, value):
    old = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, old)


if __name__ == "__main__":
    unittest.main()
