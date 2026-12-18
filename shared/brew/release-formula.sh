#!/bin/sh
# release-formula.sh VERSION [ARCHIVE [LOCK [BOTTLE]]] — print the
# Homebrew formula of the release vVERSION, for the tap, after holding
# the source archive it will name to this checkout's own tag, and the
# release's images.lock to the release check's.
#
# The formula tells Homebrew to download GitHub's archive of the tag and
# gives its checksum. A checksum taken from a download vouches only for
# what was downloaded. So the archive is first compared, member by
# member, with what `git archive` makes of the tag here (same_tree.py
# beside this file): the same names, each a file with the same bytes and
# execute bit, a link with the same target, or a folder. Nothing is
# unpacked. An archive that holds anything else, or lacks anything, is
# refused, and no formula is printed.
#
# The formula also names the release's images.lock, a file on the
# release, with its checksum: the images of the collectors that run in a
# container. That file must be the one the release check's Debian
# package holds, whose sha256 the check shows (shared/deb/ci-sums.py):
# Homebrew then installs the same images as the package.
#
# ARCHIVE and LOCK are files to check in place of the downloads; an
# empty one is downloaded. BOTTLE is the release's bottle as bottle.sh
# wrote it, wealthdb-VERSION.TAG.bottle.tar.gz: the formula then names
# it by that tag and its checksum. Without one, or with an empty one,
# the formula has no bottle, and Homebrew builds from the archive: that
# is the formula the bottle itself is built from.
#
# The formula comes from shared/brew/, so that folder must be as the tag
# has it, and so must ci-sums.py and the github.py it reads GitHub with.
#
# Run it on a checkout whose tags are trusted: the tag is the reference.
set -eu

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
fail() { echo "release-formula.sh: $*" >&2; exit 1; }

VERSION="${1:-}" ARCHIVE="${2:-}" LOCK="${3:-}" BOTTLE="${4:-}"
case "$#" in
    1 | 2 | 3 | 4) ;;
    *) echo "usage: release-formula.sh VERSION [ARCHIVE [LOCK [BOTTLE]]]" >&2; exit 2 ;;
esac
# is_version TEXT: TEXT is a release's version, three numbers such as 1.2.3.
is_version() {
    case "$1" in *[!0-9.]*) return 1 ;; esac
    printf '%s\n' "$1" | grep -Eqx '(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}'
}
case "$VERSION" in v*) echo "release-formula.sh: the version is the tag without its v" >&2; exit 2 ;; esac
is_version "$VERSION" || { echo "release-formula.sh: '$VERSION' is no version such as 1.2.3" >&2; exit 2; }
TAG="v$VERSION" REF="refs/tags/v$VERSION"
# The bottle needs no download, so it is checked before any.
if [ -n "$BOTTLE" ]; then
    [ -f "$BOTTLE" ] || fail "$BOTTLE is no file"
    bottle_tag="$(basename "$BOTTLE")"
    case "$bottle_tag" in
        "wealthdb-$VERSION".*.bottle.tar.gz) ;;
        *) fail "$BOTTLE is not named wealthdb-$VERSION.TAG.bottle.tar.gz" ;;
    esac
    bottle_tag="${bottle_tag#"wealthdb-$VERSION".}"
    bottle_tag="${bottle_tag%.bottle.tar.gz}"
fi
command -v python3 >/dev/null 2>&1 || fail "python3 is needed to compare the archive"

commit="$(git -C "$ROOT" rev-parse -q --verify "$REF^{commit}")" ||
    fail "this checkout has no tag $TAG"
git -C "$ROOT" diff --quiet "$REF" -- shared/brew shared/deb/ci-sums.py shared/release/github.py ||
    fail "shared/brew, shared/deb/ci-sums.py or shared/release/github.py differs from $TAG here; check the tag out first"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
if [ -n "$ARCHIVE" ]; then
    [ -f "$ARCHIVE" ] || fail "$ARCHIVE is no file"
    cp -- "$ARCHIVE" "$tmp/archive.tar.gz"
else
    url="https://github.com/smartpointer-com/wealthdb/archive/refs/tags/$TAG.tar.gz"
    curl -fsSL --proto '=https' --tlsv1.2 -o "$tmp/archive.tar.gz" "$url" ||
        fail "could not download $url"
fi

git -C "$ROOT" archive --format=tar -o "$tmp/tag.tar" "$REF" ||
    fail "git could not archive $TAG"
if ! python3 -I "$ROOT/shared/brew/same_tree.py" "$tmp/tag.tar" "$tmp/archive.tar.gz" > "$tmp/diff" 2>&1; then
    echo "release-formula.sh: the archive is not the tree of $TAG:" >&2
    cut -c1-200 "$tmp/diff" >&2
    exit 1
fi

sha() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
    else shasum -a 256 "$1" | cut -d' ' -f1; fi
}
sum="$(sha "$tmp/archive.tar.gz")"
echo "release-formula.sh: the archive is the tree of $TAG; sha256 $sum" >&2

ci="$(python3 -I "$ROOT/shared/deb/ci-sums.py" "$commit" "$VERSION")" || exit 1
ci_lock="$(printf '%s\n' "$ci" | sed -n 's/^lock //p')"
if [ -n "$LOCK" ]; then
    [ -f "$LOCK" ] || fail "$LOCK is no file"
    cp -- "$LOCK" "$tmp/images.lock"
else
    url="https://github.com/smartpointer-com/wealthdb/releases/download/$TAG/images.lock"
    curl -fsSL --proto '=https' --tlsv1.2 -o "$tmp/images.lock" "$url" ||
        fail "could not download $url"
fi
lock="$(sha "$tmp/images.lock")"
[ "$lock" = "$ci_lock" ] ||
    fail "the release's images.lock is not the one the release check's package holds (here $lock, there $ci_lock)"
echo "release-formula.sh: the lock is the release check's; sha256 $lock" >&2
if [ -z "$BOTTLE" ]; then
    # No exec: the trap above removes the archive when this shell ends.
    "$ROOT/shared/brew/formula.sh" "$VERSION" "$sum" "$lock"
    exit
fi
"$ROOT/shared/brew/formula.sh" "$VERSION" "$sum" "$lock" "$bottle_tag" "$(sha "$BOTTLE")"
