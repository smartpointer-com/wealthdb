#!/usr/bin/env bash
# bottle.sh VERSION FORMULA LOCK OUT — build the Homebrew bottle of the
# release vVERSION in a clean macOS guest, and put it in OUT: the
# built engine, so that `brew install` compiles nothing and needs no Go.
#
# bottle.sh --go REV — say whether a bottle of the commit REV could be
# built today: whether the Go that Homebrew installs in the guest, once
# brought up to date, is the one REV's go.mod names. A release asks
# before it signs its tag, while the tree's Go can still move.
#
# The Go a go.mod names is its toolchain line, or else its go line, as
# Go itself reads it: Go drops a toolchain line that equals the go line.
#
# FORMULA is the release's formula without a bottle
# (release-formula.sh), LOCK its images.lock. The guest is a Lima
# virtual machine with macOS and Homebrew alone, named wealthdb-bottle
# (WEALTHDB_BOTTLE_GUEST names another), made once from
# bottle-guest.yaml beside this file. It shares no folder with this
# computer: the formula, the lock and bottle-guest.sh are copied in, and
# the bottle is copied out. A guest that was stopped is started, and
# stopped again at the end.
#
# The guest downloads the tag's source archive from GitHub, as the
# formula says. For a trial before the tag is pushed,
# WEALTHDB_BOTTLE_SOURCE names an archive to build in its place: the one
# whose checksum FORMULA states.
#
# The bottle is taken only when
#   - `wealthdb version` in the guest names the release;
#   - its engine was built with the Go that the tag's go.mod names, the
#     one the release check tested with;
#   - Homebrew calls it relocatable (cellar :any_skip_relocation), so it
#     pours into any prefix with no rewriting;
#   - no file in it names this account's home folder, or the guest's.
# It prints the bottle's file, its tag (the macOS it serves, such as
# arm64_tahoe) and its sha256, one "KEY VALUE" line each.
#
# Exit status: 0 with the bottle in OUT, or with the same Go; 1 when a
# step or a check failed; 2 a usage error; 3 when there is no limactl or
# no guest, with how to make one.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
fail() { echo "bottle.sh: $*" >&2; exit 1; }
usage() { printf 'usage: bottle.sh VERSION FORMULA LOCK OUT\n       bottle.sh --go REV\n' >&2; exit 2; }
if [[ "${1:-}" == --go ]]; then
    [[ $# -eq 2 ]] || usage
    VERSION= rev="$2" what="commit $2"
else
    [[ $# -eq 4 ]] || usage
    VERSION="$1" FORMULA="$2" LOCK="$3" OUT="$4"
    [[ "$VERSION" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] ||
        { echo "bottle.sh: '$VERSION' is no version such as 1.2.3" >&2; exit 2; }
    [[ -f "$FORMULA" ]] || fail "$FORMULA is no file"
    [[ -f "$LOCK" ]] || fail "$LOCK is no file"
    rev="refs/tags/v$VERSION" what="tag v$VERSION"
fi
GUEST="${WEALTHDB_BOTTLE_GUEST:-wealthdb-bottle}"
git -C "$ROOT" rev-parse -q --verify "$rev^{commit}" > /dev/null ||
    fail "this checkout has no $what"
gomod="$(git -C "$ROOT" show "$rev:wealthdb/go.mod" 2> /dev/null)" || true
go="$(sed -n 's/^toolchain //p' <<<"$gomod")"
[[ -n "$go" ]] || go="$(sed -n 's/^go /go/p' <<<"$gomod")"
[[ -n "$go" ]] || fail "the go.mod of ${VERSION:+v}${VERSION:-$rev} names no Go"
# differs GO: what to do when the guest's Go is GO and not the tree's.
differs() {
    echo "Homebrew's Go is $1, and the tree's is $go: a release's bottle is built with the Go its tests ran on. make update moves the tree to the Go of its image; when that is not Homebrew's yet, wait for it. A newer release line in Homebrew (1.28, the tree on 1.27) needs an edit of wealthdb/Dockerfile's tag first, then make update"
}

no_guest() {
    {
        echo "bottle.sh: $1"
        echo "Make the guest once (a few minutes; the first time it downloads macOS, about 18 GB):"
        echo "  limactl start --name=$GUEST --tty=false shared/brew/bottle-guest.yaml"
    } >&2
    exit 3
}
command -v limactl > /dev/null 2>&1 || no_guest "no limactl here (brew install lima)"
state="$(limactl list --format '{{.Name}} {{.Status}}' 2> /dev/null | sed -n "s/^$GUEST //p")" ||
    fail "limactl list failed; run it to see why"
[[ -n "$state" ]] || no_guest "no Lima guest named $GUEST"

tmp="$(mktemp -d)"
started= part=
cleanup() {
    rm -rf "$tmp"
    [[ -z "$part" ]] || rm -f "$part"
    [[ -z "$started" ]] || limactl stop "$GUEST" > /dev/null 2>&1 || true
}
trap cleanup EXIT
if [[ "$state" != Running ]]; then
    echo "bottle.sh: starting the guest $GUEST"
    # Marked before the start: a start that fails can leave the guest
    # running, and the stop at the end is harmless when it is not.
    started=1
    limactl start "$GUEST" > "$tmp/start.log" 2>&1 || { tail -n 5 "$tmp/start.log" >&2; fail "the guest did not start"; }
fi
guest() { limactl shell --workdir / "$GUEST" bash -lc "$1"; }

if [[ -z "$VERSION" ]]; then
    theirs="$(guest 'brew update > /dev/null 2>&1; brew info --json=v1 go' | python3 -I -c '
import json, sys
print("go" + json.load(sys.stdin)[0]["versions"]["stable"])')" || fail "the guest's Homebrew names no Go"
    [[ "$theirs" == "$go" ]] || fail "$(differs "$theirs")"
    echo "the guest's Homebrew builds with $go, as the tree does"
    exit 0
fi

guest 'cd && rm -rf wealthdb-bottle && mkdir wealthdb-bottle' || fail "the guest takes no command"
cp "$FORMULA" "$tmp/wealthdb.rb"
cp "$LOCK" "$tmp/images.lock"
set -- "$tmp/wealthdb.rb" "$tmp/images.lock" "$ROOT/shared/brew/bottle-guest.sh"
if [[ -n "${WEALTHDB_BOTTLE_SOURCE:-}" ]]; then
    cp "$WEALTHDB_BOTTLE_SOURCE" "$tmp/source.tar.gz" || fail "$WEALTHDB_BOTTLE_SOURCE is no file"
    set -- "$@" "$tmp/source.tar.gz"
fi
limactl copy "$@" "$GUEST:~/wealthdb-bottle/" || fail "the files could not be copied into the guest"
guest "bash ~/wealthdb-bottle/bottle-guest.sh $VERSION" || fail "the build in the guest failed"
limactl copy -r "$GUEST:~/wealthdb-bottle/out" "$tmp/" || fail "the bottle could not be copied out of the guest"

set -- "$tmp"/out/wealthdb-"$VERSION".*.bottle.tar.gz
[[ $# -eq 1 && -f "$1" ]] || fail "the guest gave no bottle of $VERSION, or several"
bottle="$1"
tag="${bottle##*/wealthdb-"$VERSION".}"
tag="${tag%.bottle.tar.gz}"
[[ "$tag" =~ ^[a-z0-9_]+$ ]] || fail "the bottle's name states no tag: ${bottle##*/}"
fact() { sed -n "s/^$1 //p" "$tmp/out/facts"; }
[[ "$(fact version)" == "wealthdb v$VERSION" ]] ||
    fail "the guest's wealthdb says '$(fact version)', not 'wealthdb v$VERSION'"
[[ "$(fact go)" == "$go" ]] || fail "$(differs "$(fact go)")"
python3 -I - "$tmp/out/bottle.json" "$tag" <<'PY' || fail "Homebrew does not call the bottle relocatable"
import json, sys
(desc,) = json.load(open(sys.argv[1])).values()
sys.exit(0 if desc["bottle"]["cellar"] == "any_skip_relocation" and sys.argv[2] in desc["bottle"]["tags"] else 1)
PY
mkdir "$tmp/files"
tar -xzf "$bottle" -C "$tmp/files" || fail "the bottle does not unpack"
# The guest's account is this one's name with a suffix, so one prefix
# finds both home folders. grep's own status tells a match from a file
# it could not read.
rc=0
named="$(grep -rlaF -e "/Users/$(id -un)" -e "$HOME" "$tmp/files")" || rc=$?
case "$rc" in
    0) named="$(head -n 3 <<<"$named")"
       fail "the bottle names a home folder in: ${named//$tmp\/files\//}" ;;
    1) ;;
    *) fail "the bottle's files could not all be read" ;;
esac

# Copied under a temporary name, then renamed: a copy cut short leaves
# no file under the bottle's name.
mkdir -p "$OUT"
part="$OUT/.${bottle##*/}.part"
cp "$bottle" "$part" && mv "$part" "$OUT/${bottle##*/}" || fail "the bottle could not be put in $OUT"
echo "bottle $OUT/${bottle##*/}"
echo "tag $tag"
echo "sha256 $({ sha256sum "$bottle" 2> /dev/null || shasum -a 256 "$bottle"; } | cut -d' ' -f1)"
echo "built with $go on macOS $(fact macos), Homebrew $(fact homebrew)" >&2
