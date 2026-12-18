#!/usr/bin/env bash
# Behavior test of shared/brew/bottle.sh, in a tree of its own with a
# tag, and a stand-in for limactl that starts no virtual machine: it
# notes each call, and hands back what a guest's build would, as the
# test shapes it.
#   - without limactl, or without the guest, it exits 3 and says how to
#     make the guest; a `limactl list` that fails is a failure;
#   - a stopped guest is started and stopped again, also when its start
#     fails, and a running one is left running;
#   - the formula, the lock and bottle-guest.sh go in, a trial's source
#     archive too, and the bottle comes out into OUT, with its file, tag
#     and sha256 printed, and nothing else in OUT;
#   - a bottle is refused when the guest's wealthdb states another
#     version, when its engine's Go is not the tag's toolchain, when
#     Homebrew does not call it relocatable or names another tag, or
#     when a file in it names a home folder, this account's or the
#     guest's, however many files do; and when the build fails or gives
#     no bottle, or several;
#   - --go REV passes when the guest's Homebrew, brought up to date,
#     installs the Go that REV's go.mod names, and builds nothing. A
#     go.mod with no toolchain line names the Go of its go line.
# Nothing leaves the host.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
: > "$TMP/gitconfig"
export GIT_CONFIG_GLOBAL="$TMP/gitconfig" GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid

T="$TMP/tree"
mkdir -p "$T/shared/brew" "$T/wealthdb" "$TMP/bin" "$TMP/home"
cp "$ROOT/shared/brew/bottle.sh" "$ROOT/shared/brew/bottle-guest.sh" "$T/shared/brew/"
printf 'module example.invalid/w\n\ngo 1.99.0\n\ntoolchain go1.99.1\n' > "$T/wealthdb/go.mod"
git -C "$T" init -q && git -C "$T" add -A && git -C "$T" commit -q -m one && git -C "$T" tag -a -m v1.2.3 v1.2.3 ||
    { bad "a git tree"; summary "brew bottle tests"; exit 1; }
B="$T/shared/brew/bottle.sh"
printf 'formula of 1.2.3\n' > "$TMP/wealthdb.rb"
printf 'a lock\n' > "$TMP/images.lock"

# limactl: STUB_GUESTS is what `list` prints, and STUB_LIST_RC its
# status; a start exits STUB_START_RC. A copy out of the guest writes
# the build's results: a bottle whose file holds STUB_TEXT, and so do
# STUB_FILES more files in it, a second bottle with STUB_TWO_BOTTLES, a
# description with the cellar STUB_CELLAR and the tag STUB_TAG, and the
# facts STUB_GO and STUB_VERSION. The build fails with STUB_BUILD_RC.
# Homebrew's Go is STUB_BREW_GO; with STUB_BREW_NO_JSON it answers no
# JSON.
cat > "$TMP/bin/limactl" <<'STUB'
#!/bin/sh
echo "limactl $*" >> "$STUB_LOG"
case "$1" in
    list) printf '%s\n' "$STUB_GUESTS"; exit "${STUB_LIST_RC:-0}" ;;
    start) exit "${STUB_START_RC:-0}" ;;
    shell)
        case "$*" in
            *bottle-guest.sh*) exit "${STUB_BUILD_RC:-0}" ;;
            *"brew info"*)
                [ -z "${STUB_BREW_NO_JSON:-}" ] || { echo "Error: No available formula"; exit 0; }
                printf '[{"name": "go", "versions": {"stable": "%s", "head": "HEAD"}}]\n' "${STUB_BREW_GO:-1.99.1}" ;;
        esac ;;
    copy)
        [ "$2" = -r ] || exit 0
        out="$4/out"
        mkdir -p "$out/x/wealthdb/1.2.3/bin"
        printf '%s\n' "${STUB_TEXT:-an engine}" > "$out/x/wealthdb/1.2.3/bin/wealthdb"
        i=0
        while [ "$i" -lt "${STUB_FILES:-0}" ]; do
            i=$((i + 1))
            printf '%s\n' "${STUB_TEXT:-an engine}" > "$out/x/wealthdb/1.2.3/bin/part-of-a-long-file-name-$i"
        done
        if [ -z "${STUB_NO_BOTTLE:-}" ]; then
            tar -czf "$out/wealthdb-1.2.3.arm64_test.bottle.tar.gz" -C "$out/x" wealthdb
            [ -z "${STUB_TWO_BOTTLES:-}" ] ||
                cp "$out/wealthdb-1.2.3.arm64_test.bottle.tar.gz" "$out/wealthdb-1.2.3.arm64_other.bottle.tar.gz"
        fi
        rm -rf "$out/x"
        printf '{"t/wealthdb": {"bottle": {"cellar": "%s", "tags": {"%s": {}}}}}\n' \
            "${STUB_CELLAR:-any_skip_relocation}" "${STUB_TAG:-arm64_test}" > "$out/bottle.json"
        printf 'go %s\nversion %s\nmacos 99.1\nhomebrew 9.9\n' "${STUB_GO:-go1.99.1}" \
            "${STUB_VERSION:-wealthdb v1.2.3}" > "$out/facts"
        ;;
esac
STUB
chmod +x "$TMP/bin/limactl"
export STUB_LOG="$TMP/log" STUB_GUESTS="wealthdb-bottle Stopped"
# The stand-in comes first on PATH, so it is the limactl bottle.sh runs.
bottle() { : > "$STUB_LOG"; HOME="$TMP/home" PATH="$TMP/bin:/usr/bin:/bin" "$B" "$@" 2>&1; }
calls() { cat "$STUB_LOG"; }

echo "no guest:"
# A PATH of the tools bottle.sh runs before it looks for limactl, and no
# other: a limactl of the system's own is not on it.
mkdir "$TMP/nolima"
for tool in bash dirname git sed; do
    ln -s "$(command -v "$tool")" "$TMP/nolima/$tool"
done
out="$(: > "$STUB_LOG"; HOME="$TMP/home" PATH="$TMP/nolima" "$B" 1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out" 2>&1)"; rc=$?
[ "$rc" = 3 ] && has "without limactl it exits 3" "no limactl here" "$out" || bad "exit $rc: $out"
has "...and says how to make the guest" \
    "limactl start --name=wealthdb-bottle --tty=false shared/brew/bottle-guest.yaml" "$out"
out="$(STUB_GUESTS="another Running" bottle 1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out")"; rc=$?
[ "$rc" = 3 ] && has "without the guest it exits 3" "no Lima guest named wealthdb-bottle" "$out" || bad "exit $rc: $out"
lacks "...and starts none" "limactl start" "$(calls)"
out="$(STUB_GUESTS="another Running" WEALTHDB_BOTTLE_GUEST=another bottle 1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out")"; rc=$?
[ "$rc" = 0 ] && has "WEALTHDB_BOTTLE_GUEST names another guest" "shell --workdir / another " "$(calls)" || bad "exit $rc: $out"
rm -rf "$TMP/out"
out="$(STUB_LIST_RC=1 bottle 1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out")"; rc=$?
[ "$rc" = 1 ] && has "a limactl list that fails is a failure, with a reason" "limactl list failed" "$out" ||
    bad "exit $rc: $out"
lacks "...and starts no guest" "limactl start" "$(calls)"

echo "the build:"
out="$(bottle 1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out")"; rc=$?
[ "$rc" = 0 ] && ok "a bottle that passes every check is taken" || bad "exit $rc: $out"
[ -f "$TMP/out/wealthdb-1.2.3.arm64_test.bottle.tar.gz" ] && ok "...into OUT" || bad "no bottle in OUT"
[ "$(ls -A "$TMP/out")" = wealthdb-1.2.3.arm64_test.bottle.tar.gz ] && ok "...which holds nothing else" ||
    bad "OUT holds: $(ls -A "$TMP/out")"
has "it prints the bottle's file" "bottle $TMP/out/wealthdb-1.2.3.arm64_test.bottle.tar.gz" "$out"
has "...its tag" "tag arm64_test" "$out"
sum="$({ sha256sum "$TMP/out/wealthdb-1.2.3.arm64_test.bottle.tar.gz" 2>/dev/null || shasum -a 256 "$TMP/out/wealthdb-1.2.3.arm64_test.bottle.tar.gz"; } | cut -d' ' -f1)"
has "...and its sha256" "sha256 $sum" "$out"
has "a stopped guest is started" "limactl start wealthdb-bottle" "$(calls)"
has "...and stopped again" "limactl stop wealthdb-bottle" "$(calls)"
copied="$(calls | grep '^limactl copy ' | grep -v ' -r ')"
has "the formula goes in" "/wealthdb.rb " "$copied"
has "...and the lock" "/images.lock " "$copied"
has "...and the guest's script, into the guest's folder" "/shared/brew/bottle-guest.sh wealthdb-bottle:~/wealthdb-bottle/" "$copied"
lacks "...and no source archive" "source.tar.gz" "$copied"
has "the guest builds the version" "bash ~/wealthdb-bottle/bottle-guest.sh 1.2.3" "$(calls)"
printf 'an archive' > "$TMP/src.tar.gz"
out="$(WEALTHDB_BOTTLE_SOURCE="$TMP/src.tar.gz" bottle 1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out")"
has "a trial's source archive goes in too" "/source.tar.gz wealthdb-bottle:~/wealthdb-bottle/" "$(calls)"
out="$(STUB_GUESTS="wealthdb-bottle Running" bottle 1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out")"
lacks "a running guest is not started" "limactl start" "$(calls)"
lacks "...nor stopped" "limactl stop" "$(calls)"
rm -rf "$TMP/out"
out="$(STUB_START_RC=1 bottle 1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out")"; rc=$?
[ "$rc" = 1 ] && has "a guest that does not start is a failure" "the guest did not start" "$out" || bad "exit $rc: $out"
has "...and is stopped, in case it came up" "limactl stop wealthdb-bottle" "$(calls)"
[ ! -e "$TMP/out" ] && ok "...with no bottle in OUT" || bad "OUT after a failed start: $(ls -A "$TMP/out")"
if [ "$(id -u)" != 0 ]; then
    mkdir "$TMP/out" && chmod 555 "$TMP/out"
    out="$(bottle 1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out")"; rc=$?
    [ "$rc" = 1 ] && has "an OUT that takes no file is a failure" "the bottle could not be put in $TMP/out" "$out" ||
        bad "exit $rc: $out"
    chmod 755 "$TMP/out"
    [ -z "$(ls -A "$TMP/out")" ] && ok "...that leaves no file in it" || bad "OUT holds: $(ls -A "$TMP/out")"
    rm -rf "$TMP/out"
fi

echo "a bottle that is refused:"
# refused DESC NEEDLE [VAR=VALUE...]: with the build shaped so, bottle.sh
# exits 1, says NEEDLE, puts no bottle in OUT and stops the guest it
# started.
refused() {
    local desc="$1" needle="$2" out rc
    shift 2
    rm -rf "$TMP/out"
    : > "$STUB_LOG"
    out="$(env "$@" HOME="$TMP/home" PATH="$TMP/bin:/usr/bin:/bin" "$B" 1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out" 2>&1)"; rc=$?
    [ "$rc" = 1 ] && has "$desc" "$needle" "$out" || bad "$desc: exit $rc: $out"
    [ ! -e "$TMP/out" ] || bad "$desc: a bottle is in OUT"
    grep -qx "limactl stop wealthdb-bottle" "$STUB_LOG" || { bad "$desc: the guest is not stopped"; stopped=0; }
}
stopped=1
refused "a wealthdb of another version" "says 'wealthdb v1.2.2 nightly abc', not 'wealthdb v1.2.3'" \
    "STUB_VERSION=wealthdb v1.2.2 nightly abc"
refused "an engine built with another Go than the tag's" "Homebrew's Go is go1.99.2, and the tree's is go1.99.1" \
    STUB_GO=go1.99.2
refused "a bottle Homebrew does not call relocatable" "does not call the bottle relocatable" STUB_CELLAR=any
refused "a bottle whose description names another tag" "does not call the bottle relocatable" STUB_TAG=arm64_other
refused "a file that names a home folder" "the bottle names a home folder in: wealthdb/1.2.3/bin/wealthdb" \
    "STUB_TEXT=built in $TMP/home/build"
refused "a file that names the guest's home folder" "the bottle names a home folder in: wealthdb/1.2.3/bin/wealthdb" \
    "STUB_TEXT=built in /Users/$(id -un).guest/build"
# More names than a pipe holds: a check that cut the list short in a
# pipe would lose grep's status, and take the bottle.
refused "a thousand files that name a home folder" "the bottle names a home folder in: " \
    "STUB_TEXT=built in $TMP/home/build" STUB_FILES=1000
refused "a build that fails" "the build in the guest failed" STUB_BUILD_RC=1
refused "a build that gives no bottle" "the guest gave no bottle of 1.2.3" STUB_NO_BOTTLE=1
refused "a build that gives two bottles" "the guest gave no bottle of 1.2.3, or several" STUB_TWO_BOTTLES=1
[ "$stopped" = 1 ] && ok "a guest that was started is stopped after each refusal"

echo "the Go, before a tag:"
out="$(bottle --go HEAD)"; rc=$?
[ "$rc" = 0 ] && has "a guest whose Homebrew has the tree's Go passes" \
    "the guest's Homebrew builds with go1.99.1, as the tree does" "$out" || bad "exit $rc: $out"
has "...asked once Homebrew is up to date" "brew update" "$(calls)"
lacks "...and nothing is built" "bottle-guest.sh" "$(calls)"
has "...in a guest that is stopped again" "limactl stop wealthdb-bottle" "$(calls)"
out="$(STUB_BREW_GO=1.99.2 bottle --go HEAD)"; rc=$?
[ "$rc" = 1 ] && has "a newer Go in Homebrew fails, with both" "Homebrew's Go is go1.99.2, and the tree's is go1.99.1" "$out" ||
    bad "exit $rc: $out"
has "...and what moves the tree's" "make update moves the tree to the Go of its image" "$out"
has "...or, on a newer release line, the Dockerfile's tag" "an edit of wealthdb/Dockerfile's tag first" "$out"
out="$(STUB_BREW_NO_JSON=1 bottle --go HEAD)"; rc=$?
[ "$rc" = 1 ] && has "a Homebrew that answers no JSON fails" "the guest's Homebrew names no Go" "$out" ||
    bad "exit $rc: $out"
out="$(STUB_GUESTS= bottle --go HEAD)"; rc=$?
[ "$rc" = 3 ] && ok "without the guest it exits 3 too" || bad "exit $rc: $out"
out="$(bottle --go)"; rc=$?
[ "$rc" = 2 ] && has "--go with no commit: a usage error" "bottle.sh --go REV" "$out" || bad "exit $rc: $out"

echo "refusals:"
out="$(bottle 1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock")"; rc=$?
[ "$rc" = 2 ] && has "three arguments: a usage error" "usage: bottle.sh VERSION FORMULA LOCK OUT" "$out" || bad "exit $rc: $out"
out="$(bottle v1.2.3 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out")"; rc=$?
[ "$rc" = 2 ] && has "a version with its v: a usage error" "is no version such as 1.2.3" "$out" || bad "exit $rc: $out"
out="$(bottle 1.2 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out")"; rc=$?
[ "$rc" = 2 ] && has "a version of two parts: a usage error" "'1.2' is no version such as 1.2.3" "$out" || bad "exit $rc: $out"
out="$(bottle 9.9.9 "$TMP/wealthdb.rb" "$TMP/images.lock" "$TMP/out")"; rc=$?
[ "$rc" = 1 ] && [ "$out" = "bottle.sh: this checkout has no tag v9.9.9" ] && ok "a version with no tag fails, naming the tag" ||
    bad "exit $rc: $out"
out="$(bottle --go no-such-commit)"; rc=$?
[ "$rc" = 1 ] && [ "$out" = "bottle.sh: this checkout has no commit no-such-commit" ] &&
    ok "--go with no such commit fails, naming the commit" || bad "exit $rc: $out"
out="$(bottle 1.2.3 "$TMP/none.rb" "$TMP/images.lock" "$TMP/out")"; rc=$?
[ "$rc" = 1 ] && has "a formula that is no file fails" "none.rb is no file" "$out" || bad "exit $rc: $out"
[ -z "$(calls)" ] && ok "...before any call of limactl" || bad "limactl was called: $(calls)"

echo "the Go a go.mod names:"
# Go drops a toolchain line that equals the go line: the go line then
# names the Go.
printf 'module example.invalid/w\n\ngo 1.99.1\n' > "$T/wealthdb/go.mod"
git -C "$T" commit -q -am "no toolchain line"
out="$(bottle --go HEAD)"; rc=$?
[ "$rc" = 0 ] && has "a go.mod with no toolchain line names the Go of its go line" \
    "the guest's Homebrew builds with go1.99.1, as the tree does" "$out" || bad "exit $rc: $out"
printf 'module example.invalid/w\n' > "$T/wealthdb/go.mod"
git -C "$T" commit -q -am "no Go"
out="$(bottle --go HEAD)"; rc=$?
[ "$rc" = 1 ] && has "a go.mod with neither line fails" "the go.mod of HEAD names no Go" "$out" || bad "exit $rc: $out"
[ -z "$(calls)" ] && ok "...before any call of limactl" || bad "limactl was called: $(calls)"

summary "brew bottle tests"
