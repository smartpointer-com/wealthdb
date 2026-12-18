#!/usr/bin/env bash
# Behavior test of shared/brew/formula.sh: the formula it prints holds
# no Metabase (the dashboards download theirs on first start), installs
# from the main branch without a release and from the release's archive
# alone with one, keeps the build to what a checksum names, refuses half
# a release, and is Ruby that parses; with a lock's checksum it installs
# the release's images.lock too. And of release-formula.sh: it prints a
# release's formula only for an archive that is the tag's tree, and a
# lock that is the release check's.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
F="$ROOT/shared/brew/formula.sh"

echo "the formula:"
head="$("$F")" || bad "formula.sh failed"
has "it is the wealthdb formula" "class Wealthdb < Formula" "$head"
lacks "it holds no Metabase: the dashboards download theirs" "resource " "$head"
lacks "...nor its address" "metabase.jar" "$head"
has "it configures the native engine" '"./configure", "--engine=native", "--prefix=#{prefix}"' "$head"
has "it installs from the main branch" 'head "https://github.com/smartpointer-com/wealthdb.git", branch: "main"' "$head"
lacks "with no release, it names no archive" "archive/refs/tags" "$head"
has "it names the first command to run" "wealthdb config" "$head"
# Colima and Docker are no dependency: a setup with no collector that
# runs in a container never downloads them (engine-lib.sh installs them
# when the first one does, after asking).
lacks "it depends on no Colima" 'depends_on "colima"' "$head"
lacks "...and no Docker" 'depends_on "docker"' "$head"
has "it says what a collector in a container will ask to install" "brew install colima docker" "$head"
has "the build may add no module to go.sum" 'ENV["GOFLAGS"] = "-mod=readonly"' "$head"
has "and downloads no other Go" 'ENV["GOTOOLCHAIN"] = "local"' "$head"

# A checksum's shape, made here: 64 hex digits.
sum="$(printf '%032d' 0 | tr 0 a)$(printf '%032d' 0)"
rel="$("$F" 1.2.3 "$sum")" || bad "formula.sh 1.2.3 SUM failed"
has "a release names its archive" 'url "https://github.com/smartpointer-com/wealthdb/archive/refs/tags/v1.2.3.tar.gz"' "$rel"
has "and its checksum" "sha256 \"$sum\"" "$rel"
lacks "a release installs from no branch" "head " "$rel"
# One download, the archive, with its checksum: nothing else to hold.
if [ "$(grep -c 'sha256 "' <<<"$rel")" = 1 ] && [ "$(grep -c ' url "' <<<"$rel")" = 1 ]; then ok "every download of a release has a checksum"
else bad "a download of a release has no checksum"; fi

# refused DESC NEEDLE ARGS...: formula.sh ARGS fails, prints no formula,
# and its message holds NEEDLE.
refused() {
    local desc="$1" needle="$2" out err; shift 2
    if out="$("$F" "$@" 2>"$TMP/err")"; then bad "$desc: accepted"; return; fi
    err="$(cat "$TMP/err")"
    if [ -n "$out" ]; then bad "$desc: a formula is printed"; return; fi
    has "$desc: refused" "$needle" "$err"
}
lsum="$(printf '%032d' 0 | tr 0 b)$(printf '%032d' 0)"
locked="$("$F" 1.2.3 "$sum" "$lsum")" || bad "formula.sh 1.2.3 SUM LOCK_SUM failed"
has "a release with a lock names the release's images.lock" \
    'url "https://github.com/smartpointer-com/wealthdb/releases/download/v1.2.3/images.lock"' "$locked"
has "...with its checksum" "sha256 \"$lsum\"" "$locked"
has "...and puts it at the root before make install copies the tree" \
    'resource("images").stage { buildpath.install "images.lock" }' "$locked"
if [ "$(grep -c 'sha256 "' <<<"$locked")" = 2 ] && [ "$(grep -c ' url "' <<<"$locked")" = 2 ]; then
    ok "every download of a release with a lock has a checksum"
else bad "a download of a release with a lock has no checksum"; fi
lacks "a release without a lock names none" "images.lock" "$rel"
bsum="$(printf '%032d' 0 | tr 0 c)$(printf '%032d' 0)"
bottled="$("$F" 1.2.3 "$sum" "$lsum" arm64_tahoe "$bsum")" || bad "formula.sh with a bottle failed"
has "a release with a bottle names it by its macOS and its checksum" \
    "sha256 cellar: :any_skip_relocation, arm64_tahoe: \"$bsum\"" "$bottled"
has "...in the release's download folder" \
    'root_url "https://github.com/smartpointer-com/wealthdb/releases/download/v1.2.3"' "$bottled"
has "...and still builds from the archive where the bottle does not fit" 'depends_on "go" => :build' "$bottled"
# The bottle adds its block of five lines, a blank one among them, and
# takes no line away.
changes="$(diff <(printf '%s\n' "$locked") <(printf '%s\n' "$bottled") | grep '^[<>]')"
[ "$(grep -c '^>' <<<"$changes")" = 5 ] && ! grep -q '^<' <<<"$changes" &&
    ok "...and is the formula without one otherwise" || bad "the bottle changes more than its block: $changes"
lacks "a release without a bottle names none" "bottle do" "$locked"

refused "a version with no checksum" "usage: formula.sh" 1.2.3
refused "a version with an empty checksum" "not 64 hex digits" 1.2.3 ""
refused "a checksum that is too short" "not 64 hex digits" 1.2.3 abc123
refused "a checksum with another character" "not 64 hex digits" 1.2.3 "${sum%?}g"
refused "a checksum with no version" "is no version" "" "$sum"
refused "a version that is no number" "is no version" latest "$sum"
refused "a version of two parts" "'1.2' is no version such as 1.2.3" 1.2 "$sum"
refused "a version with its v" "the tag without its v" v1.2.3 "$sum"
refused "a lock checksum that is too short" "the lock's checksum is not 64 hex digits" 1.2.3 "$sum" abc123
refused "four arguments" "usage: formula.sh" 1.2.3 "$sum" "$lsum" arm64_tahoe
refused "six arguments" "usage: formula.sh" 1.2.3 "$sum" "$lsum" arm64_tahoe "$bsum" more
refused "a bottle tag that is none" "is no bottle tag" 1.2.3 "$sum" "$lsum" "arm64 tahoe" "$bsum"
refused "a bottle checksum that is too short" "the bottle's checksum is not 64 hex digits" 1.2.3 "$sum" "$lsum" arm64_tahoe abc

if command -v ruby >/dev/null 2>&1; then
    printf '%s\n' "$head" > "$TMP/head.rb"
    printf '%s\n' "$rel" > "$TMP/rel.rb"
    printf '%s\n' "$locked" > "$TMP/locked.rb"
    printf '%s\n' "$bottled" > "$TMP/bottled.rb"
    if ruby -c "$TMP/head.rb" >/dev/null 2>&1 && ruby -c "$TMP/rel.rb" >/dev/null 2>&1 &&
        ruby -c "$TMP/locked.rb" >/dev/null 2>&1 && ruby -c "$TMP/bottled.rb" >/dev/null 2>&1; then
        ok "all four forms parse as Ruby"
    else bad "the formula does not parse as Ruby"; fi
fi

echo "a release's formula, from its archive:"
# A repository of its own with the scripts and one tag. No user or
# system git config, and none of a calling hook's variables.
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.invalid
export GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.invalid
R="$TMP/repo"
mkdir -p "$R/shared/brew" "$R/shared/deb" "$R/shared/release" "$R/wealthdb"
cp "$ROOT/shared/brew/formula.sh" "$ROOT/shared/brew/release-formula.sh" \
    "$ROOT/shared/brew/same_tree.py" "$R/shared/brew/"
# The release check's sums, as ci-sums.py would read them from GitHub:
# its lock's sum is STUB_LOCK_SUM, the one of the lock made here.
cat > "$R/shared/deb/ci-sums.py" <<'PY'
import os
print("package " + "a" * 64)
print("engine " + "b" * 64)
print("lock " + os.environ["STUB_LOCK_SUM"])
PY
echo '"""The API helper ci-sums.py reads GitHub with."""' > "$R/shared/release/github.py"
printf '# wealthdb v1.2.3: the image of each collector that runs in a container\nalpha registry.example/o/wealthdb-alpha@sha256:%s\n' \
    "$(printf 'c%.0s' $(seq 64))" > "$TMP/images.lock"
printf 'another\n' > "$TMP/other.lock"
sha_of() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
    else shasum -a 256 "$1" | cut -d' ' -f1; fi
}
export STUB_LOCK_SUM="$(sha_of "$TMP/images.lock")"
echo "package main" > "$R/wealthdb/main.go"
# As the real tree has them: a link, and a file git fills in on export.
echo "rules" > "$R/AGENTS.md" && ln -s AGENTS.md "$R/CLAUDE.md"
# The placeholder is put together here, so that no export of this test
# file fills it in.
printf 'commit: $%s:%%H$\n' Format > "$R/wealthdb/.archive-version"
echo "wealthdb/.archive-version export-subst" > "$R/.gitattributes"
git -C "$R" init -q && git -C "$R" add -A && git -C "$R" commit -qm one && git -C "$R" tag v1.2.3
RF="$R/shared/brew/release-formula.sh"
git -C "$R" archive --format=tar.gz --prefix=wealthdb-1.2.3/ -o "$TMP/good.tar.gz" v1.2.3
if command -v sha256sum >/dev/null 2>&1; then good_sum="$(sha256sum "$TMP/good.tar.gz" | cut -d' ' -f1)"
else good_sum="$(shasum -a 256 "$TMP/good.tar.gz" | cut -d' ' -f1)"; fi
# Every run keeps its files in a folder of its own, which must end empty.
export TMPDIR="$TMP/t"
mkdir "$TMPDIR"
left_nothing() {
    if [ -z "$(ls -A "$TMPDIR")" ]; then ok "$1"; else bad "$1: $(ls -A "$TMPDIR")"; fi
}
out="$("$RF" 1.2.3 "$TMP/good.tar.gz" "$TMP/images.lock" 2>"$TMP/err")" || bad "an archive of the tag is refused: $(cat "$TMP/err")"
has "an archive that is the tag's tree gives the formula" 'archive/refs/tags/v1.2.3.tar.gz' "$out"
has "with that archive's checksum" "sha256 \"$good_sum\"" "$out"
has "...and the release check's lock, with its checksum" "sha256 \"$STUB_LOCK_SUM\"" "$out"
left_nothing "and the run leaves no file behind"

# Without ARCHIVE the archive is downloaded: a curl of this test's own
# hands over the good one and notes how it was called.
mkdir "$TMP/bin"
cat > "$TMP/bin/curl" <<EOF
#!/bin/sh
printf '%s\n' "\$*" >> "$TMP/curl-args"
case "\$*" in *images.lock*) src="$TMP/images.lock" ;; *) src="$TMP/good.tar.gz" ;; esac
while [ \$# -gt 0 ]; do
    [ "\$1" = -o ] && cp "\$src" "\$2"
    shift
done
EOF
chmod +x "$TMP/bin/curl"
out="$(PATH="$TMP/bin:$PATH" "$RF" 1.2.3 2>"$TMP/err")" || bad "the downloaded archive is refused: $(cat "$TMP/err")"
has "the downloaded archive gives the formula too" "sha256 \"$good_sum\"" "$out"
has "it is GitHub's archive of the tag" "https://github.com/smartpointer-com/wealthdb/archive/refs/tags/v1.2.3.tar.gz" "$(cat "$TMP/curl-args")"
has "asked for over https alone" "--proto =https --tlsv1.2" "$(cat "$TMP/curl-args")"
has "...as is the release's images.lock" \
    "https://github.com/smartpointer-com/wealthdb/releases/download/v1.2.3/images.lock" "$(cat "$TMP/curl-args")"
has "...whose checksum the formula names" "sha256 \"$STUB_LOCK_SUM\"" "$out"

# held_back DESC NEEDLE ARGS...: release-formula.sh ARGS fails, prints no
# formula, and its message holds NEEDLE.
held_back() {
    local desc="$1" needle="$2" out; shift 2
    if out="$("$RF" "$@" 2>"$TMP/err")"; then bad "$desc: a formula is printed"; return; fi
    if [ -n "$out" ]; then bad "$desc: output on a refusal"; return; fi
    has "$desc: refused" "$needle" "$(cat "$TMP/err")"
}
# The same tree with one file changed, one added, one left out.
for case in changed added missing; do
    rm -rf "$TMP/x" && mkdir "$TMP/x" && tar -xzf "$TMP/good.tar.gz" -C "$TMP/x"
    case "$case" in
        changed) echo "package evil" > "$TMP/x/wealthdb-1.2.3/wealthdb/main.go" ;;
        added)   echo "x" > "$TMP/x/wealthdb-1.2.3/wealthdb/extra.go" ;;
        missing) rm "$TMP/x/wealthdb-1.2.3/wealthdb/main.go" ;;
    esac
    tar -czf "$TMP/$case.tar.gz" -C "$TMP/x" wealthdb-1.2.3
    held_back "an archive with a file $case" "is not the tree of v1.2.3" 1.2.3 "$TMP/$case.tar.gz"
done
rm -rf "$TMP/x" && mkdir -p "$TMP/x/wealthdb-1.2.3" "$TMP/x/other" && echo x > "$TMP/x/other/f"
tar -czf "$TMP/outside.tar.gz" -C "$TMP/x" wealthdb-1.2.3 other
held_back "an archive with a member outside its top folder" "outside its top folder" 1.2.3 "$TMP/outside.tar.gz"

# What unpacking would hide: the good archive, written again member by
# member with one thing changed. Each has the tag's bytes wherever a
# comparison of two unpacked trees would look.
remade() {
    python3 -I - "$TMP/good.tar.gz" "$TMP/$1.tar.gz" "$1" <<'PY'
import copy, io, sys, tarfile

src, dst, case = sys.argv[1:4]
with tarfile.open(src) as old, tarfile.open(dst, "w:gz") as new:
    for m in old:
        data = old.extractfile(m).read() if m.isreg() else None
        is_main = m.name.endswith("/wealthdb/main.go")
        if case == "linked" and is_main:
            # A link out of the tree, to where the tag's own copy would lie.
            m.type, m.linkname, m.size, data = tarfile.SYMTYPE, "../../ours/wealthdb/main.go", 0, None
        if case == "linked-folder" and m.name.endswith("/wealthdb") and m.isdir():
            m.type, m.linkname = tarfile.SYMTYPE, "../elsewhere"
        if case == "retargeted" and m.issym():
            m.linkname = "wealthdb/main.go"
        if case == "hard-linked" and is_main:
            m.type, m.linkname, m.size, data = tarfile.LNKTYPE, m.name.replace("main.go", ".archive-version"), 0, None
        if case == "executable" and is_main:
            m.mode |= 0o111
        new.addfile(m, io.BytesIO(data) if data is not None else None)
        if is_main and case in ("doubled", "other-case", "dotted"):
            extra = copy.copy(m)
            if case == "other-case":
                extra.name = m.name.replace("main.go", "MAIN.go")
            if case == "dotted":
                extra.name = m.name.replace("wealthdb/main.go", "wealthdb/../../evil.go")
            new.addfile(extra, io.BytesIO(data))
PY
}
while IFS='|' read -r case needle desc; do
    remade "$case" || { bad "$desc: the archive could not be written"; continue; }
    held_back "an archive with $desc" "$needle" 1.2.3 "$TMP/$case.tar.gz"
done <<'CASES'
linked|wealthdb/main.go: a link in the archive, a file in the tag|a link in place of a file
linked-folder|wealthdb: a link in the archive, a dir in the tag|a link in place of a folder
retargeted|CLAUDE.md: the link names another target|a link to another target
hard-linked|wealthdb/main.go: neither a file, a folder nor a link|a hard link in place of a file
executable|wealthdb/main.go: another execute bit|a file made executable
doubled|wealthdb/main.go: in the archive twice|a member in it twice
other-case|wealthdb/MAIN.go: not in the tag|a second member whose name differs in case alone
dotted|not a plain path below the top folder|a member that climbs out with ..
CASES
left_nothing "a refused archive leaves no file behind either"

held_back "a version with no tag" "has no tag v9.9.9" 9.9.9 "$TMP/good.tar.gz"
held_back "an archive that is no file" "is no file" 1.2.3 "$TMP/none.tar.gz"
held_back "no version" "usage: release-formula.sh"
held_back "five arguments" "usage: release-formula.sh" 1.2.3 "$TMP/good.tar.gz" "$TMP/images.lock" "" more
held_back "a bottle that is no file" "is no file" 1.2.3 "$TMP/good.tar.gz" "$TMP/images.lock" "$TMP/none.bottle.tar.gz"
: > "$TMP/curl-args"
PATH="$TMP/bin:$PATH" held_back "a bottle that is no file, with the archive and the lock to download" "is no file" \
    1.2.3 "" "" "$TMP/none.bottle.tar.gz"
[ ! -s "$TMP/curl-args" ] && ok "...before any download" || bad "a download before the bottle's check: $(cat "$TMP/curl-args")"
printf 'a bottle' > "$TMP/wealthdb-9.9.9.arm64_tahoe.bottle.tar.gz"
held_back "a bottle of another version" "is not named wealthdb-1.2.3.TAG.bottle.tar.gz" \
    1.2.3 "$TMP/good.tar.gz" "$TMP/images.lock" "$TMP/wealthdb-9.9.9.arm64_tahoe.bottle.tar.gz"
printf 'a bottle' > "$TMP/wealthdb-1.2.3.arm64_tahoe.bottle.tar.gz"
out="$("$RF" 1.2.3 "$TMP/good.tar.gz" "$TMP/images.lock" "$TMP/wealthdb-1.2.3.arm64_tahoe.bottle.tar.gz" 2>"$TMP/err")" ||
    bad "a release's bottle is refused: $(cat "$TMP/err")"
has "a release's bottle is named by the tag in its file name and by its own checksum" \
    "sha256 cellar: :any_skip_relocation, arm64_tahoe: \"$(sha_of "$TMP/wealthdb-1.2.3.arm64_tahoe.bottle.tar.gz")\"" "$out"
out="$("$RF" 1.2.3 "$TMP/good.tar.gz" "$TMP/images.lock" "" 2>/dev/null)" || bad "an empty bottle is refused"
lacks "an empty bottle gives the formula without one" "bottle do" "$out"
held_back "a lock that is not the release check's" "is not the one the release check's package holds" \
    1.2.3 "$TMP/good.tar.gz" "$TMP/other.lock"
held_back "a lock that is no file" "is no file" 1.2.3 "$TMP/good.tar.gz" "$TMP/none.lock"
held_back "a version with its v" "the tag without its v" v1.2.3
held_back "a version that is no number" "is no version" latest
held_back "a version of two parts" "'1.2' is no version such as 1.2.3" 1.2

# The formula comes from shared/brew/, which must be as the tag has it.
echo "# edited" >> "$R/shared/brew/formula.sh"
held_back "a formula script that differs from the tag's" "differs from v1.2.3" 1.2.3 "$TMP/good.tar.gz" "$TMP/images.lock"
git -C "$R" checkout -q -- shared/brew/formula.sh
echo "# edited" >> "$R/shared/deb/ci-sums.py"
held_back "a ci-sums.py that differs from the tag's" "differs from v1.2.3" 1.2.3 "$TMP/good.tar.gz" "$TMP/images.lock"
git -C "$R" checkout -q -- shared/deb/ci-sums.py
echo "# edited" >> "$R/shared/release/github.py"
held_back "a github.py that differs from the tag's" "differs from v1.2.3" 1.2.3 "$TMP/good.tar.gz" "$TMP/images.lock"
git -C "$R" checkout -q -- shared/release/github.py

summary "brew formula tests"
