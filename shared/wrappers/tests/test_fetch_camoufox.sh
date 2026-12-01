#!/usr/bin/env bash
# Behaviour test of shared/images/fetch-camoufox.py's download check,
# against a stand-in of the camoufox package: its fetcher "downloads" a
# small file of known bytes into a temporary file and unpacks it with
# extract_zip, as camoufox-py's does.
#   - a download whose SHA-256 is the pinned one is unpacked, and the
#     build goes on;
#   - one with another SHA-256 is never unpacked, and the script stops
#     naming both sums;
#   - with no sum pinned for the architecture, nothing is downloaded.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"
FETCH="$HERE/../../images/fetch-camoufox.py"
PY="${PYTHON:-python3}"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/pkg/camoufox"
: > "$TMP/pkg/camoufox/__init__.py"
cat > "$TMP/pkg/camoufox/addons.py" <<PY
import enum, os
class DefaultAddons(enum.Enum):
    UBO = "ubo"
def get_addon_path(name):
    return os.path.join("$TMP", "addon-" + name)
def maybe_download_addons(addons):
    for a in addons:
        open(get_addon_path(a.name), "w").close()
PY
cat > "$TMP/pkg/camoufox/locale.py" <<PY
MMDB_FILE = "$TMP/geo.mmdb"
MMDB_REPO = "example/geo"
class MaxMindDownloader:
    def get_asset(self):
        return ""
def download_mmdb():
    open(MMDB_FILE, "w").close()
PY
cat > "$TMP/pkg/camoufox/pkgman.py" <<PY
import os, tempfile
OS_NAME = "lin"
STATE = "$TMP/installed"
LOG = "$TMP/log"
class Version:
    def __init__(self, release=None, version=None):
        self.release, self.version = release, version
    @property
    def full_string(self):
        return f"{self.version}-{self.release}"
    @classmethod
    def from_path(cls):
        if not os.path.exists(STATE):
            raise FileNotFoundError(STATE)
        v, r = open(STATE).read().split("-", 1)
        return cls(release=r, version=v)
class CamoufoxFetcher:
    arch = "arm64"
    def __init__(self):
        self._url = None
        self._version_obj = None
        self.fetch_latest()
    def fetch_latest(self):
        raise RuntimeError("asked GitHub for the newest release")
    @property
    def url(self):
        return self._url
    @property
    def version(self):
        return self._version_obj.version
    @property
    def release(self):
        return self._version_obj.release
    def extract_zip(self, zip_file):
        open(LOG, "a").write("unpacked\n")
        open(STATE, "w").write(f"{self.version}-{self.release}")
    def install(self):
        open(LOG, "a").write("downloaded " + self.url + "\n")
        with tempfile.NamedTemporaryFile() as f:
            f.write(b"a stand-in for the browser build")
            self.extract_zip(f)
PY
SUM="$(printf 'a stand-in for the browser build' | "$PY" -c 'import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())')"
OTHER="$(printf '0%.0s' {1..64})"
fetch() { PYTHONPATH="$TMP/pkg" "$PY" "$FETCH" 152.0.4-beta.26 "$1" 2>&1; }

echo "fetch-camoufox download check:"
out="$(fetch "$SUM")"; rc=$?
[[ "$rc" == 0 ]] && ok "a download with the pinned sum: exit 0" || bad "exit $rc: $out"
has "...after unpacking it" "unpacked" "$(cat "$TMP/log")"
has "...from the pinned release's asset" \
    "downloaded https://github.com/daijro/camoufox/releases/download/v152.0.4-beta.26/camoufox-152.0.4-beta.26-lin.arm64.zip" \
    "$(cat "$TMP/log")"

rm -f "$TMP/installed" "$TMP/log"
out="$(fetch "$OTHER")"; rc=$?
[[ "$rc" != 0 ]] && ok "a download with another sum fails" || bad "another sum exits 0"
has "...naming both sums" "the downloaded zip has SHA-256 $SUM, not the pinned $OTHER" "$out"
lacks "...and is never unpacked" "unpacked" "$(cat "$TMP/log")"

rm -f "$TMP/installed" "$TMP/log"
out="$(fetch "")"; rc=$?
[[ "$rc" == 1 ]] && ok "no sum pinned: exit 1" || bad "no sum exits $rc"
has "...saying so" "no zip checksum is pinned for this architecture, so 152.0.4-beta.26 is not downloaded" "$out"
[[ ! -e "$TMP/log" ]] && ok "...and nothing is downloaded" || bad "it downloaded: $(cat "$TMP/log")"

echo
summary "fetch-camoufox tests"
