#!/bin/sh
# release-deb.sh VERSION OUT — build the Debian package of the release
# vVERSION into the folder OUT, hold it to the release check's build of
# the same commit, and print the lines for the release notes.
#
# A release's package is built here, from the tag (build.sh), and goes on
# the release. The release check, run on the commit with the version,
# builds it a second time on GitHub's x86-64 runner and shows the sha256
# of that package, of its engine and of the images.lock it holds
# (release-check.yml, ci-sums.py). Two builds of one commit are the same
# file, so the two must be equal: then no single build machine has to be
# trusted. A package that differs is refused, saying whether its engine
# differs too.
#
# The package holds the release's images.lock (shared/release/lock.py),
# written here into OUT from what GHCR holds for the version. It goes on
# the release too, for the Homebrew formula. A lock that is not the
# release check's is refused before anything is built.
#
# Run it on a checkout whose tags are trusted: the tag is the reference.
# The scripts that build must be as the tag has them.
set -eu

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
fail() { echo "release-deb.sh: $*" >&2; exit 1; }
[ "$#" -eq 2 ] || { echo "usage: release-deb.sh VERSION OUT" >&2; exit 2; }
VERSION="$1" OUT="$2"
# is_version TEXT: TEXT is a release's version, three numbers such as 1.2.3.
is_version() {
    case "$1" in *[!0-9.]*) return 1 ;; esac
    printf '%s\n' "$1" | grep -Eqx '(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}'
}
case "$VERSION" in v*) echo "release-deb.sh: the version is the tag without its v" >&2; exit 2 ;; esac
is_version "$VERSION" || { echo "release-deb.sh: '$VERSION' is no version such as 1.2.3" >&2; exit 2; }
TAG="v$VERSION"
commit="$(git -C "$ROOT" rev-parse -q --verify "refs/tags/$TAG^{commit}")" ||
    fail "this checkout has no tag $TAG"
git -C "$ROOT" diff --quiet "refs/tags/$TAG" -- shared/deb shared/release shared/images/deb-build.Dockerfile \
    shared/wrappers/image-tag.sh wealthdb/Dockerfile ||
    fail "the scripts that build differ from $TAG here; check the tag out first"

# The release check's sums first: without them there is nothing to hold
# the package to, and no reason to build it.
ci="$(python3 -I "$ROOT/shared/deb/ci-sums.py" "$commit" "$VERSION")" || exit 1
ci_package="$(printf '%s\n' "$ci" | sed -n 's/^package //p')"
ci_engine="$(printf '%s\n' "$ci" | sed -n 's/^engine //p')"
ci_lock="$(printf '%s\n' "$ci" | sed -n 's/^lock //p')"

mkdir -p "$OUT"
# Read as Homebrew and apt read it, without a sign-in: lock.py would send
# a GHCR_TOKEN of the environment.
env -u GHCR_TOKEN python3 -I "$ROOT/shared/release/lock.py" "$VERSION" smartpointer-com > "$OUT/images.lock" ||
    fail "no images.lock of $TAG: GHCR must hold its images, public"
lock="$(shasum -a 256 "$OUT/images.lock" 2>/dev/null || sha256sum "$OUT/images.lock")"
lock="$(printf '%s' "$lock" | cut -d' ' -f1)"
[ "$lock" = "$ci_lock" ] ||
    fail "the images GHCR holds for $TAG are not the ones the release check's package locks (lock here $lock, there $ci_lock)"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
# build.sh prints as it goes; its lines are kept for the sums. sh has no
# pipefail, so its status travels in a file.
{
    rc=0
    "$ROOT/shared/deb/build.sh" "$VERSION" "$OUT" "$TAG" "$OUT/images.lock" || rc=$?
    echo "$rc" > "$tmp/rc"
} | tee "$tmp/log"
[ "$(cat "$tmp/rc")" = 0 ] || fail "the build failed"
deb="wealthdb_${VERSION}_amd64.deb"
package="$(sed -n "s/^build.sh: sha256 \([0-9a-f]*\)  $deb\$/\1/p" "$tmp/log")"
engine="$(sed -n 's/^build.sh: engine sha256 \([0-9a-f]*\)$/\1/p' "$tmp/log")"
[ -n "$package" ] && [ -n "$engine" ] || fail "build.sh printed no sha256"

# Each build takes Ubuntu's archive of the day (UTC) its build image was
# made (build.sh). A build image made here before an update of that day
# is stale.
stale="Compare the toolchains the two builds print; make cleanall-native drops the build image here, and the next build makes it anew."
if [ "$package" != "$ci_package" ]; then
    if [ "$engine" != "$ci_engine" ]; then
        fail "$deb is not the release check's: the engine differs too (here $engine, there $ci_engine). $stale"
    fi
    fail "$deb is not the release check's, though the engine is (package here $package, there $ci_package). $stale"
fi
echo
echo "release-deb.sh: $OUT/$deb is the release check's own build of $TAG."
echo "Both files go on the release. For the release notes:"
echo
echo "    $deb  sha256 $package"
echo "    images.lock  sha256 $lock"
