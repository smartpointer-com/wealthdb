#!/bin/sh
# test-install.sh DEB [RELEASE...] — install the Debian package DEB with
# apt into a clean x86-64 Ubuntu container of each RELEASE (default 22.04
# 24.04 26.04, the ones it supports), as a person would, and check that
# it runs there:
#   - apt reads an apt repository of DEB with no warning, and installs
#     the package from it. The repository is written as the release's
#     is (shared/apt/apt.py), signed with a throwaway key, and read
#     from a folder;
#   - apt resolves every dependency from Ubuntu's archive;
#   - `wealthdb version` names the engine, which loads its libraries;
#   - the Python and Java the copy recorded at build time exist;
#   - a config that is not set up yet is refused with the setup command;
#   - each collector that needs Python packages makes its environment
#     from its requirements.lock, and its `load` starts there;
#   - the package removes cleanly;
#   - the package installs as a downloaded file too.
# Prints one ok / FAIL line per check and exits 1 when any failed.
#
# It needs an x86-64 machine: emulation runs the package's apt steps, but
# not its engine. The release check runs it (release-check.yml). It needs
# python3, gpg and gpgv besides Docker.
# WEALTHDB_DEB_DOCKER_CONTEXT is the Docker context, as for build.sh.
# DEB lives under the home folder, which Docker's VM shares; so does the
# folder of the repository, under ~/.cache/wealthdb.
set -eu

[ "$#" -ge 1 ] || { echo "usage: test-install.sh DEB [RELEASE...]" >&2; exit 2; }
DEB="$1"
shift
[ -f "$DEB" ] || { echo "test-install.sh: $DEB is no file" >&2; exit 2; }
DEB="$(cd "$(dirname "$DEB")" && pwd)/$(basename "$DEB")"
[ "$#" -gt 0 ] || set -- 22.04 24.04 26.04
ctx="${WEALTHDB_DEB_DOCKER_CONTEXT:-}"
dock() { if [ -n "$ctx" ]; then docker --context "$ctx" "$@"; else docker "$@"; fi; }
for tool in python3 gpg gpgv; do
    command -v "$tool" >/dev/null 2>&1 || { echo "test-install.sh: no $tool here" >&2; exit 2; }
done
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

# The apt repository of DEB: its index, signed with a throwaway key, and
# the site apt reads, with DEB held to the index as a release's file.
name="$(basename "$DEB")"
version="${name#wealthdb_}"
version="${version%%_*}"
mkdir -p "$HOME/.cache/wealthdb"
work="$(mktemp -d "$HOME/.cache/wealthdb/test-install.XXXXXX")"
trap 'GNUPGHOME="$work/gnupg" gpgconf --kill gpg-agent 2>/dev/null; rm -rf "$work"' EXIT
apt_py() { python3 -I "$ROOT/shared/apt/apt.py" "$@"; }
mkdir -p "$work/repo" "$work/releases/v$version" "$work/sources"
cp "$DEB" "$work/releases/v$version/$name"
export GNUPGHOME="$work/gnupg"
mkdir -m 700 "$GNUPGHOME"
gpg --batch -q --passphrase '' --quick-gen-key 'test-install <test-install@example.invalid>' ed25519 sign never
gpg --batch --armor --export > "$work/repo/wealthdb.asc"
apt_py write "$work/releases/v$version/$name" "$work/repo"
apt_py release "$work/repo" > "$work/Release"
gpg --batch -q --digest-algo SHA512 --output "$work/repo/dists/stable/InRelease" --clearsign "$work/Release"
apt_py site "$work/repo" "$work/site" --releases "file://$work/releases"
WEALTHDB_APT_URL=file:/site apt_py sources "$work/repo" > "$work/sources/wealthdb.sources"

failed=0
for release in "$@"; do
    echo "Ubuntu $release:"
    if ! dock run --rm --platform linux/amd64 -v "$DEB:/tmp/wealthdb.deb:ro" -v "$work/site:/site:ro" \
        -v "$work/sources/wealthdb.sources:/etc/apt/sources.list.d/wealthdb.sources:ro" "ubuntu:$release" sh -euc '
        ok()  { echo "  ok   $1"; }
        bad() { echo "  FAIL $1"; fails=$((fails + 1)); }
        fails=0
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -q >/tmp/update.log 2>&1 || { bad "apt-get update: $(tail -n 3 /tmp/update.log | tr "\n" " ")"; exit 1; }
        warned="$(grep -E "^(W|E):" /tmp/update.log || true)"
        [ -z "$warned" ] && ok "apt reads the repository with no warning" || bad "apt-get update warns: $warned"
        if apt-get install -y -q wealthdb >/tmp/apt.log 2>&1; then ok "apt installs it from the repository, with its dependencies"
        else bad "apt install: $(tail -n 3 /tmp/apt.log | tr "\n" " ")"; exit 1; fi
        out="$(wealthdb version 2>&1)" && ok "wealthdb version: $out" || bad "wealthdb version: $out"
        cfg=/usr/lib/wealthdb/config.mk
        for tool in PYTHON JAVA; do
            p="$(sed -n "s/^$tool=//p" "$cfg")"
            if [ -n "$p" ] && [ -x "$p" ]; then ok "the recorded $tool is here ($p)"; else bad "the recorded $tool ($p) is not here"; fi
        done
        useradd -m someone
        out="$(su someone -c "wealthdb -c /home/someone/try/wealthdb.cfg status" 2>&1)" && rc=0 || rc=$?
        case "$rc $out" in
            2*"Not set up yet. Run: wealthdb -c /home/someone/try/wealthdb.cfg config"*) ok "a config not set up names the setup" ;;
            *) bad "status on no config: exit $rc: $out" ;;
        esac
        for lock in /usr/lib/wealthdb/collectors/*/requirements.lock; do
            name="$(basename "$(dirname "$lock")")"
            out="$(su someone -c "wealthdb-collect $name load --help" 2>&1)" && rc=0 || rc=$?
            case "$rc $out" in
                0*"fetching its Python packages"*usage:*) ok "$name fetches its Python packages, and its load starts" ;;
                *) bad "$name load --help: exit $rc: $(echo "$out" | tail -n 3 | tr "\n" " ")" ;;
            esac
        done
        if apt-get remove -y -q wealthdb >/dev/null 2>&1 && [ ! -e /usr/bin/wealthdb ] && [ ! -e /usr/lib/wealthdb ]; then
            ok "it removes cleanly"
        else bad "the removal left files"; fi
        if apt-get install -y -q /tmp/wealthdb.deb >/tmp/apt.log 2>&1 && [ -x /usr/lib/wealthdb/wealthdb/wealthdb ]; then
            ok "the downloaded file installs too"
        else bad "apt install of the file: $(tail -n 3 /tmp/apt.log | tr "\n" " ")"; fi
        exit "$fails"
    '; then
        failed=1
    fi
done
[ "$failed" = 0 ] && echo "test-install.sh: all passed" || echo "test-install.sh: FAILED"
exit "$failed"
