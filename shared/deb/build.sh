#!/bin/sh
# build.sh VERSION OUT [REF [LOCK]] — build the Debian package
# wealthdb_VERSION_amd64.deb into the folder OUT, from the tree at REF
# (default HEAD; a release passes its tag, vVERSION). LOCK is the
# release's images.lock (shared/release/lock.py), which the package
# installs at the copy's root, so its collectors that run in a container
# run the release's images. A package built without one installs none,
# and those collectors stop with a message.
#
# The tree is git's archive of REF, as the Homebrew formula's source is,
# so nothing git does not track reaches the package and the engine states
# the commit it was built from. It is built in wealthdb/deb-build
# (shared/images/deb-build.Dockerfile), an x86-64 Ubuntu 22.04:
# configured for the native engine with the prefix /usr, staged (make
# install DESTDIR) and packaged (package.sh beside this file).
#
# Two builds of one commit write the same package, byte for byte, so a
# second build vouches for a release's package (release-check.yml). The
# same:
#   - Go: wealthdb/Dockerfile pins its image by digest;
#   - C compiler and libraries: Ubuntu's own x86-64 ones, from Ubuntu's
#     archive of the day (UTC). The build image is made with the newest
#     ubuntu:22.04 and made again each day, so two builds of one day
#     take the same. Ubuntu's cross compilers link an older C library,
#     so a cross build differs;
#   - dates: SOURCE_DATE_EPOCH, the commit's time, for dpkg-deb.
# Where Docker runs arm64 (a Mac with Apple silicon), the image runs
# under emulation (QEMU, which Colima's VM registers by default), all
# but its Go: the arm64 build of the pinned Go image, which runs
# natively and builds for x86-64. There the C compiler crashes now and
# then, nearly always when several run at once. So an emulated build
# compiles one file at a time (GOFLAGS -p=1), which changes nothing in
# the program, and a failed engine build is tried again, up to ten
# times; Go keeps what built and compiles the rest.
#
# It prints the Go and the C toolchain, the sha256 of the engine and of
# the lock the package holds, and of the package. A package that should
# hold a lock and does not fails the build.
#
# WEALTHDB_DEB_DOCKER_CONTEXT is the Docker context, the current one by
# default. OUT and LOCK are under the home folder, which Docker's VM
# shares.
set -eu

usage() { echo "usage: build.sh VERSION OUT [REF [LOCK]]" >&2; exit 2; }
fail() { echo "build.sh: $*" >&2; exit 1; }
[ "$#" -ge 2 ] && [ "$#" -le 4 ] || usage
VERSION="$1" OUT="$2" REF="${3:-HEAD}" LOCK="${4:-}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
. "$ROOT/shared/wrappers/image-tag.sh"

# is_version TEXT: TEXT is a release's version, three numbers such as 1.2.3.
is_version() {
    case "$1" in *[!0-9.]*) return 1 ;; esac
    printf '%s\n' "$1" | grep -Eqx '(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}'
}
case "$VERSION" in v*) fail "the version is the tag without its v" ;; esac
is_version "$VERSION" || fail "'$VERSION' is no version such as 1.2.3"
commit="$(git -C "$ROOT" rev-parse --verify -q "$REF^{commit}")" || fail "$REF is no commit here"
mkdir -p "$OUT" && OUT="$(cd "$OUT" && pwd)"
case "$OUT" in "$HOME"/*) ;; *) fail "OUT must be under $HOME, which Docker's VM shares" ;; esac
if [ -n "$LOCK" ]; then
    [ -f "$LOCK" ] || fail "$LOCK is no file"
    LOCK="$(cd "$(dirname "$LOCK")" && pwd)/$(basename "$LOCK")"
    case "$LOCK" in "$HOME"/*) ;; *) fail "LOCK must be under $HOME, which Docker's VM shares" ;; esac
fi

ctx="${WEALTHDB_DEB_DOCKER_CONTEXT:-}"
dock() { if [ -n "$ctx" ]; then docker --context "$ctx" "$@"; else docker "$@"; fi; }
# Under emulation, one compile at a time (see the header).
emulated= goflags=-mod=readonly
case "$(dock info --format '{{.Architecture}}' 2>/dev/null)" in
    x86_64 | amd64) ;;
    *) emulated=", under emulation" goflags="$goflags -p=1" ;;
esac
# The tag names the build image, and a Dockerfile's FROM can hold it.
wealthdb_export_image_tag "$ROOT" || exit 2
image="wealthdb/deb-build:$WEALTHDB_IMAGE_TAG"
go_image="$(wealthdb_from_ref "$ROOT/wealthdb/Dockerfile")"
epoch="$(git -C "$ROOT" log -1 --format=%ct "$commit")"

echo "build.sh: $image (Ubuntu 22.04, x86-64$emulated)"
dock build --quiet --pull --provenance=false --platform linux/amd64 \
    --build-arg GO_IMAGE="$go_image" --build-arg APT_DAY="$(date -u +%F)" \
    -t "$image" - < "$ROOT/shared/images/deb-build.Dockerfile" >/dev/null ||
    fail "no build image${emulated:+; Docker must run x86-64 programs here (Colima: binfmt: true)}"

deb="wealthdb_${VERSION}_amd64.deb"
echo "build.sh: building $deb from $(printf '%.12s' "$commit")"
git -C "$ROOT" archive --format=tar --prefix=wealthdb/ "$commit" |
    dock run --rm -i --pull=never --platform linux/amd64 --user "$(id -u):$(id -g)" \
        -e HOME=/work/home -e GOFLAGS="$goflags" -e GOTOOLCHAIN=local \
        -e SOURCE_DATE_EPOCH="$epoch" \
        -e VERSION="$VERSION" -e DEB="$deb" \
        -v "$OUT:/out" ${LOCK:+-v "$LOCK:/images.lock:ro"} "$image" sh -euc '
            mkdir -p "$HOME" && tar -xf -
            echo "build.sh: $(go version | cut -d" " -f3); $(dpkg-query -W \
                -f "\${Package} \${Version}; " gcc-11 libc6-dev binutils dpkg)"
            cd wealthdb
            # The Python and Java every supported release puts at these
            # names once the package'"'"'s dependencies are installed.
            ./configure --engine=native --prefix=/usr --libexecdir=/usr/lib \
                PYTHON=/usr/bin/python3 JAVA=/usr/bin/java
            n=1
            until make --no-print-directory build-wealthdb; do
                [ "$n" -lt 10 ] || exit 1
                n=$((n + 1))
                echo "build.sh: the engine did not build; try $n of 10" >&2
            done
            if [ -f /images.lock ]; then cp /images.lock images.lock; fi
            make --no-print-directory install DESTDIR=/work/stage
            WEALTHDB_DEB_ARCH=amd64 shared/deb/package.sh "$VERSION" /work/stage "/out/$DEB"
            # The engine and the lock as the package holds them, read
            # with dpkg-deb.
            dpkg-deb --fsys-tarfile "/out/$DEB" > /work/data.tar
            tar -xOf /work/data.tar ./usr/lib/wealthdb/wealthdb/wealthdb-engine > /work/engine
            echo "build.sh: engine sha256 $(sha256sum /work/engine | cut -d" " -f1)"
            if [ -f /images.lock ]; then
                tar -xOf /work/data.tar ./usr/lib/wealthdb/images.lock > /work/lock || {
                    echo "build.sh: the package holds no images.lock" >&2
                    exit 1
                }
                echo "build.sh: lock sha256 $(sha256sum /work/lock | cut -d" " -f1)"
            fi
        '
sum="$(shasum -a 256 "$OUT/$deb" 2>/dev/null || sha256sum "$OUT/$deb")"
echo "build.sh: sha256 $(printf '%s' "$sum" | cut -d' ' -f1)  $deb"
