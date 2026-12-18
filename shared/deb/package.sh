#!/bin/sh
# package.sh VERSION STAGE OUT — build the Debian package of the install
# staged in STAGE, into the file OUT.
#
# STAGE is what this, run in a tree that ./configure set up for the
# native engine with --prefix=/usr --libexecdir=/usr/lib, stages:
#
#   make install DESTDIR=STAGE
#
# so STAGE holds usr/lib/wealthdb (the copy) and usr/bin (its two links).
# This adds the package's metadata and the copyright file and runs
# dpkg-deb. Every file belongs to root, whoever runs it.
#
# The package holds no Metabase: the dashboards download theirs on first
# start (web/web). What it depends on, by Ubuntu's names: the libraries
# the engine links, the Python of the launcher's helpers, the Java of the
# dashboards and the curl of their download. The libraries' floors are
# the versions of Ubuntu 22.04, which the engine is linked on (build.sh):
# its glibc 2.35, and the libstdc++ of GCC 12. apt then refuses a release
# older than that, where the engine would not load. Docker, for the
# collectors that drive a browser, is recommended, not required: Ubuntu's
# docker.io, or Docker's own docker-ce-cli, the docker command that
# Docker Engine and Docker Desktop install.
#
# The Maintainer is SmartPointer AG at the address its site publishes,
# the same for every build, so two builds of one commit are the same
# file (build.sh). The description sends a problem to the repository's
# issues.
#
# WEALTHDB_DEB_ARCH overrides the architecture, dpkg's own by default.
# --control prints the control file only, and needs no dpkg-deb.
#
# POSIX sh.
set -eu

usage() { echo "usage: package.sh [--control] VERSION STAGE OUT" >&2; exit 2; }
fail() { echo "package.sh: $*" >&2; exit 1; }

control_only=0
if [ "${1:-}" = --control ]; then control_only=1; shift; fi
[ "$#" -eq 3 ] || usage
VERSION="$1" STAGE="$2" OUT="$3"

# is_version TEXT: TEXT is a release's version, three numbers such as 1.2.3.
is_version() {
    case "$1" in *[!0-9.]*) return 1 ;; esac
    printf '%s\n' "$1" | grep -Eqx '(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}'
}
case "$VERSION" in v*) fail "the version is the tag without its v" ;; esac
is_version "$VERSION" || fail "'$VERSION' is no version such as 1.2.3"
[ -x "$STAGE/usr/lib/wealthdb/wealthdb/wealthdb" ] ||
    fail "$STAGE holds no staged copy (./configure ... --libexecdir=/usr/lib, then make install DESTDIR=$STAGE)"
[ -L "$STAGE/usr/bin/wealthdb" ] || fail "$STAGE holds no usr/bin/wealthdb link"
[ -z "$(find "$STAGE" -name '*.jar' -print)" ] || fail "$STAGE holds a jar; the package carries no Metabase"

arch="${WEALTHDB_DEB_ARCH:-}"
if [ -z "$arch" ]; then
    command -v dpkg >/dev/null 2>&1 || fail "no dpkg here to name the architecture; set WEALTHDB_DEB_ARCH"
    arch="$(dpkg --print-architecture)"
fi
# Installed-Size in KiB: the bytes of each file, and 1 KiB for each
# folder, link or other entry, rounded up once, much as dpkg-gencontrol
# counts. The sizes are the ones the files state, not the blocks a file
# system gives them, so the build's file system does not change the
# field. A batch of wc -c ends with a line of its total, which is
# skipped.
bytes="$(find "$STAGE/usr" -type f -exec wc -c {} + |
    awk '$0 !~ /^ *[0-9]+ total$/ { n += $1 } END { printf "%.0f\n", n }')"
others="$(find "$STAGE/usr" ! -type f | wc -l | tr -d ' ')"
size=$(( (bytes + 1024 * others + 1023) / 1024 ))
maintainer="SmartPointer AG <hello@smartpointer.com>"

control() {
    cat <<EOF
Package: wealthdb
Version: $VERSION
Architecture: $arch
Maintainer: $maintainer
Installed-Size: $size
Depends: libc6 (>= 2.35), libstdc++6 (>= 12), python3 (>= 3.10), python3-venv, openjdk-21-jre-headless, curl
Recommends: docker.io | docker-ce-cli
Section: utils
Priority: optional
Homepage: https://github.com/smartpointer-com/wealthdb
Description: household finances from every bank and broker, in one local database
 wealthdb collects what banks and brokers show into one database on the
 computer, and reports on it. Run 'wealthdb config' to set it up.
 .
 Report a problem at https://github.com/smartpointer-com/wealthdb/issues
EOF
}

if [ "$control_only" = 1 ]; then
    control
    exit 0
fi
command -v dpkg-deb >/dev/null 2>&1 || fail "no dpkg-deb here"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
[ -f "$ROOT/LICENSE" ] || fail "no LICENSE beside this script's tree"

mkdir -p "$STAGE/DEBIAN" "$STAGE/usr/share/doc/wealthdb"
control > "$STAGE/DEBIAN/control"
cp "$ROOT/LICENSE" "$STAGE/usr/share/doc/wealthdb/copyright"
chmod 0644 "$STAGE/DEBIAN/control" "$STAGE/usr/share/doc/wealthdb/copyright"
dpkg-deb --root-owner-group --build "$STAGE" "$OUT" >/dev/null
echo "package.sh: $OUT"
