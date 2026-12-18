#!/usr/bin/env bash
# Behavior test of the Makefile's install, uninstall and update in a
# tree that config.mk gives a prefix:
#   - in a git checkout, install copies the files git tracks, config.mk,
#     .image-tag, a release's images.lock and a native tree's engine:
#     no test, no Metabase (the dashboards download theirs), and
#     nothing git does not track;
#   - in a tree with no .git, every file but the tests, a core file, a
#     log and web/lib;
#   - a second install drops what the tree dropped, and a copy that
#     comes out short replaces nothing: a file git lists and the tree
#     lacks, as one that rm removed, stops it, and tar names the file;
#   - uninstall removes the copy in LIBEXECDIR and both links, and in a
#     native tree first stops both servers, when the command in BINDIR
#     is this tree's;
#   - DESTDIR stages an install to a prefix only, and uninstall refuses
#     it;
#   - PREFIX and ENGINE in the environment set nothing;
#   - in a checkout whose path holds a space, every target stops at once
#     and says so;
#   - update refuses in a native tree before it touches a venv.
# The tree is a small one in the checkout's layout, under this
# checkout's Makefile. Its launcher, its Python and docker are stubs
# that record how they were called.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
# A hook's git variables would point the tree's git at another repository.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE ENGINE PREFIX BINDIR WEALTHDB_IMAGE_TAG WEALTHDB_DEMO_ROOT
export HOME="$TMP/home"
sandbox_env "$TMP"
mkdir -p "$HOME" "$TMP/bin"
stub_docker "$TMP/bin"
export STUB_LOG="$TMP/log"
export PATH="$TMP/bin:$PATH"

# logger PATH: a program that appends its arguments, on one line, to
# $STUB_LOG, and fails.
logger() {
    mkdir -p "$(dirname "$1")"
    printf '#!/bin/sh\necho "$(basename "$0") $*" >> "$STUB_LOG"\nexit 1\n' > "$1"
    chmod +x "$1"
}

TREE="$TMP/tree"
P="$TMP/prefix"
COPY="$P/libexec/wealthdb"
mkdir -p "$TREE/shared/wrappers" "$TREE/shared/collectorkit" "$TREE/collectors/testcol/tests" \
    "$TREE/bin" "$TREE/mcp" "$TREE/web" "$TREE/demo" "$TREE/skills/s"
cp "$ROOT/Makefile" "$TREE/"
cp "$ROOT"/shared/wrappers/*.sh "$TREE/shared/wrappers/"
logger "$TREE/wealthdb/wealthdb"
for f in LICENSE README.md INSTALL.md bin/wealthdb-collect bin/wealthdb-refresh mcp/mcp web/web shared/collectorkit/kit.py \
    collectors/testcol/testcol collectors/testcol/load.py collectors/testcol/tests/test_a.py \
    collectors/testcol/test_b.py demo/generate.py skills/s/SKILL.md; do
    echo "$f" > "$TREE/$f"
done
git -C "$TREE" init -q
git -C "$TREE" add .
# What git does not track: the build's files, and what a run leaves.
echo t > "$TREE/.image-tag"
mkdir -p "$TREE/web/lib" "$TREE/collectors/testcol/.venv/bin" "$TREE/shared/collectorkit/__pycache__"
for f in web/lib/metabase.jar web/lib/duckdb.metabase-driver.jar web/lib/notes.txt \
    collectors/testcol/core collectors/testcol/run.log collectors/testcol/session.json \
    collectors/testcol/.venv/bin/python shared/collectorkit/__pycache__/kit.pyc; do
    echo "$f" > "$TREE/$f"
done

# mk ARGS...: make in TREE, apart from the make that runs this test.
mk() {
    (cd "$TREE" && env -u MAKEFLAGS -u MFLAGS -u MAKELEVEL make --no-print-directory "$@") > "$TMP/out" 2> "$TMP/err"
}
# record KIND: the config.mk ./configure writes for a prefix.
record() {
    printf 'ENGINE=%s\nPREFIX=%s\nBINDIR=%s/bin\nPYTHON=%s\n' "$1" "$P" "$P" "$TMP/bin/python-stub" > "$TREE/config.mk"
}
logger "$TMP/bin/python-stub"
holds() { if [ -e "$COPY/$2" ]; then ok "$1"; else bad "$1 (no $2 in the copy)"; fi; }
omits() { if [ -e "$COPY/$2" ]; then bad "$1 ($2 is in the copy)"; else ok "$1"; fi; }

echo "install, in a git checkout:"
record container
mk install || bad "make install failed: $(cat "$TMP/err")"
for f in LICENSE README.md INSTALL.md bin/wealthdb-collect bin/wealthdb-refresh wealthdb/wealthdb mcp/mcp web/web \
    shared/wrappers/image-tag.sh shared/collectorkit/kit.py collectors/testcol/testcol \
    collectors/testcol/load.py demo/generate.py skills/s/SKILL.md; do
    holds "the copy holds the tracked $f" "$f"
done
holds "and the configure record" config.mk
holds "and the image tag" .image-tag
omits "and no images.lock, as the tree has none" images.lock
echo "testcol registry.example/o/wealthdb-testcol@sha256:$(printf 'e%.0s' $(seq 64))" > "$TREE/images.lock"
mk install || bad "make install with a lock failed: $(cat "$TMP/err")"
holds "a release's images.lock at the root is copied too, untracked as it is" images.lock
rm -f "$TREE/images.lock"
mk install || bad "make install failed: $(cat "$TMP/err")"
# The dashboards download their Metabase on first start, so the copy
# holds none, even where the tree has one.
omits "and no Metabase" web/lib/metabase.jar
omits "(nor its driver)" web/lib/duckdb.metabase-driver.jar
omits "nor any other file of web/lib" web/lib/notes.txt
omits "no core file" collectors/testcol/core
omits "no log" collectors/testcol/run.log
omits "no other untracked file" collectors/testcol/session.json
omits "no tests folder" collectors/testcol/tests
omits "no test file" collectors/testcol/test_b.py
omits "no venv" collectors/testcol/.venv
omits "no cache" shared/collectorkit/__pycache__
omits "no Makefile: the copy builds nothing" Makefile
[ "$P/bin/wealthdb" -ef "$COPY/wealthdb/wealthdb" ] && ok "the launcher is linked from the bin directory" ||
    bad "bin/wealthdb is not the copy's launcher"
[ "$P/bin/wealthdb-collect" -ef "$COPY/bin/wealthdb-collect" ] && ok "and the dispatcher" ||
    bad "bin/wealthdb-collect is not the copy's dispatcher"

echo "a staged install, for a package:"
S="$TMP/stage"
mk install DESTDIR="$S" LIBEXECDIR="$P/lib" || bad "make install DESTDIR failed: $(cat "$TMP/err")"
[ -e "$S$P/lib/wealthdb/wealthdb/wealthdb" ] && ok "the copy is staged under DESTDIR, in LIBEXECDIR" ||
    bad "no staged copy in $S$P/lib/wealthdb"
[ "$(readlink "$S$P/bin/wealthdb")" = "$P/lib/wealthdb/wealthdb/wealthdb" ] &&
    ok "the staged link names where the package puts the copy, without DESTDIR" ||
    bad "the staged link reads $(readlink "$S$P/bin/wealthdb" 2>/dev/null)"
[ "$(readlink "$S$P/bin/wealthdb-collect")" = "$P/lib/wealthdb/bin/wealthdb-collect" ] && ok "and the dispatcher's" ||
    bad "the staged dispatcher link reads $(readlink "$S$P/bin/wealthdb-collect" 2>/dev/null)"
[ ! -e "$P/lib" ] && ok "nothing is written outside DESTDIR" || bad "$P/lib was written to"
[ -z "$(find "$S" -name '*.new' -o -name '*.old')" ] && ok "and nothing is left beside the staged copy" ||
    bad "a folder is left beside the staged copy"
if mk uninstall DESTDIR="$S" LIBEXECDIR="$P/lib"; then bad "uninstall runs with a DESTDIR"
else ok "uninstall refuses a DESTDIR"; fi
has "it says how a stage is removed" "a staged install is removed with its DESTDIR folder" "$(cat "$TMP/err")"
[ -e "$S$P/lib/wealthdb" ] && [ -e "$COPY" ] && [ -L "$P/bin/wealthdb" ] &&
    ok "and removes neither the stage nor the installed copy and its links" || bad "the refused uninstall removed files"

echo "an install to another LIBEXECDIR:"
mk install LIBEXECDIR="$P/lib" || bad "make install LIBEXECDIR failed: $(cat "$TMP/err")"
[ -e "$P/lib/wealthdb/wealthdb/wealthdb" ] && ok "the copy is in LIBEXECDIR" || bad "no copy in $P/lib/wealthdb"
mk uninstall LIBEXECDIR="$P/lib" || bad "make uninstall LIBEXECDIR failed: $(cat "$TMP/err")"
[ ! -e "$P/lib/wealthdb" ] && ok "uninstall removes the copy there" || bad "$P/lib/wealthdb is still there"
has "and says so" "removed $P/lib/wealthdb," "$(cat "$TMP/out")"
[ -e "$COPY" ] && ok "and leaves the copy in the default place" || bad "uninstall removed $COPY"
# The folder ./configure --libexecdir records, as a Debian package's tree has it.
record container
echo "LIBEXECDIR=$P/rec" >> "$TREE/config.mk"
mk install || bad "make install with a recorded LIBEXECDIR failed: $(cat "$TMP/err")"
[ -e "$P/rec/wealthdb/wealthdb/wealthdb" ] && ok "the copy goes to the LIBEXECDIR config.mk records" ||
    bad "no copy in $P/rec/wealthdb"
mk uninstall || bad "make uninstall with a recorded LIBEXECDIR failed: $(cat "$TMP/err")"
[ ! -e "$P/rec/wealthdb" ] && ok "and uninstall removes it there" || bad "$P/rec/wealthdb is still there"
record container
mk install || bad "make install failed: $(cat "$TMP/err")"

echo "a second install:"
echo stale > "$COPY/stale"
git -C "$TREE" rm -q -f collectors/testcol/load.py
mk install || bad "the second install failed: $(cat "$TMP/err")"
omits "a file the tree dropped is gone from the copy" collectors/testcol/load.py
omits "and a file that was only in the copy" stale
holds "the rest is there" collectors/testcol/testcol
[ ! -e "$COPY.new" ] && [ ! -e "$COPY.old" ] && ok "nothing is left beside the copy" || bad "a folder is left beside the copy"

echo stays > "$COPY/stays"
git -C "$TREE" rm -q --cached LICENSE
if mk install; then bad "a copy that lacks a file is installed"; else ok "a copy that comes out short fails the install"; fi
has "it names the file" "the copy lacks LICENSE" "$(cat "$TMP/err")"
holds "and the copy that was there stands" stays
holds "whole" LICENSE
git -C "$TREE" add LICENSE
# A tracked file that a plain rm removed: git still lists it, and tar
# cannot read it. Its folder holds another file, so the copy has the
# folder.
echo more > "$TREE/shared/collectorkit/more.py"
git -C "$TREE" add shared/collectorkit/more.py
mk install || bad "make install failed: $(cat "$TMP/err")"
echo stays > "$COPY/stays"
rm "$TREE/shared/collectorkit/kit.py"
if mk install; then bad "a copy that lacks a tracked file is installed"; else ok "a tracked file that is missing fails the install"; fi
has "tar names the file" "shared/collectorkit/kit.py" "$(cat "$TMP/err")"
has "...and the install says the copy stands" "the tree could not be copied whole; $COPY is left as it was" "$(cat "$TMP/err")"
holds "the copy that was there still holds it" shared/collectorkit/kit.py
holds "...and the rest" stays
[ ! -e "$P/libexec/wealthdb.tar" ] && ok "no archive is left beside the copy" || bad "the archive is left"
git -C "$TREE" checkout -q -- shared/collectorkit/kit.py
git -C "$TREE" rm -q -f shared/collectorkit/more.py

echo "uninstall:"
: > "$STUB_LOG"
: > "$COPY.tar"
mk uninstall || bad "make uninstall failed: $(cat "$TMP/err")"
[ ! -e "$COPY" ] && ok "the copy is removed" || bad "the copy is still there"
[ ! -e "$COPY.new" ] && [ ! -e "$COPY.tar" ] && ok "and what a failed install left beside it" ||
    bad "$COPY.new or $COPY.tar is still there"
[ ! -L "$P/bin/wealthdb" ] && [ ! -L "$P/bin/wealthdb-collect" ] && ok "and both links" || bad "a link is still there"
lacks "a tree of the container engine stops no server" "stop" "$(cat "$STUB_LOG")"

echo "a native tree:"
record native
if mk install; then bad "a native tree with no engine is installed"; else ok "no engine built: the install fails"; fi
has "and names the build" "wealthdb/wealthdb-engine is missing; run make all first" "$(cat "$TMP/err")"
echo engine > "$TREE/wealthdb/wealthdb-engine"
mk install || bad "make install failed: $(cat "$TMP/err")"
holds "the copy holds the engine" wealthdb/wealthdb-engine
: > "$STUB_LOG"
mk uninstall || bad "make uninstall failed, though a stop that fails must not fail it: $(cat "$TMP/err")"
[ "$(cat "$STUB_LOG")" = "wealthdb mcp stop
wealthdb web stop" ] && ok "uninstall stops both servers first, by the installed command" || bad "uninstall ran: $(cat "$STUB_LOG")"
[ ! -e "$COPY" ] && [ ! -L "$P/bin/wealthdb" ] && ok "then removes the copy and the links" || bad "the copy or a link is still there"

mk install || bad "make install failed: $(cat "$TMP/err")"
logger "$TMP/other/wealthdb"
ln -sf "$TMP/other/wealthdb" "$P/bin/wealthdb"
: > "$STUB_LOG"
mk uninstall || bad "make uninstall failed: $(cat "$TMP/err")"
lacks "a command in the bin directory that is another tree's is not run" "stop" "$(cat "$STUB_LOG")"
[ ! -e "$COPY" ] && ok "and the copy is removed all the same" || bad "the copy is still there"

echo "update, in a native tree:"
logger "$TREE/shared/lint/.venv/bin/python"
: > "$STUB_LOG"
if mk update; then bad "make update runs in a native tree"; else ok "make update refuses"; fi
has "it says why" "this tree runs the native engine" "$(cat "$TMP/err")"
[ ! -s "$STUB_LOG" ] && ok "before any venv, image or module is touched" || bad "make update ran: $(cat "$STUB_LOG")"

echo "a tree with no .git:"
mv "$TREE/.git" "$TMP/git-aside"
record container
mk install || bad "make install failed: $(cat "$TMP/err")"
holds "the copy holds the tree's files" collectors/testcol/testcol
holds "also one git would not track" collectors/testcol/session.json
omits "but no core file" collectors/testcol/core
omits "no log" collectors/testcol/run.log
omits "no tests folder" collectors/testcol/tests
omits "no test file" collectors/testcol/test_b.py
omits "no venv" collectors/testcol/.venv
omits "no web/lib, where an older tree kept Metabase" web/lib
mk uninstall || bad "make uninstall failed: $(cat "$TMP/err")"

echo "the environment:"
rm -f "$TREE/config.mk"
PREFIX="$P" ENGINE=native mk -n install uninstall || bad "make -n install uninstall failed: $(cat "$TMP/err")"
out="$(cat "$TMP/out")"
has "PREFIX in the environment sets no prefix: install links the tree" 'tree/wealthdb/wealthdb" ' "$out"
lacks "and copies nothing" "libexec" "$out"
lacks "ENGINE in the environment sets no kind: uninstall stops no server" "stop" "$out"
ENGINE=podman mk -n install || bad "an ENGINE in the environment that is no kind stops make: $(cat "$TMP/err")"
if mk install DESTDIR="$TMP/stage2"; then bad "an install with no prefix takes a DESTDIR"
else ok "with no prefix, install refuses a DESTDIR"; fi
has "it names ./configure --prefix" "DESTDIR stages a copy; run ./configure --prefix first" "$(cat "$TMP/err")"
[ ! -e "$TMP/stage2" ] && [ ! -e "$HOME/.local/bin" ] && ok "before it writes or links anything" ||
    bad "a refused install wrote files"
if mk install PREFIX="$P" BINDIR="$P/bin"; then bad "a prefix on the command line installs with no config.mk"
else ok "a prefix on the command line is read, and needs a config.mk"; fi
has "it names ./configure" "config.mk is missing; run ./configure and make all first" "$(cat "$TMP/err")"
[ ! -e "$COPY" ] && ok "and nothing is copied" || bad "a copy was made"

echo "a path with a space:"
mkdir -p "$TMP/my tree"
cp "$ROOT/Makefile" "$TMP/my tree/"
out="$(cd "$TMP/my tree" && env -u MAKEFLAGS -u MFLAGS -u MAKELEVEL make --no-print-directory -n install 2>&1)"; rc=$?
[ "$rc" != 0 ] && has "make stops, naming the space" "the path of this checkout holds a space, which make cannot work with" "$out" ||
    bad "exit $rc: $out"
has "...and the folder" "my tree" "$out"
lacks "...not an image tag" "image tag" "$out"

summary "make install tests"
