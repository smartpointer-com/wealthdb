#!/usr/bin/env bash
# Behaviour test of shared/release/images.sh against a stand-in docker,
# in a small git tree of its own:
#   - a release image is built from the files git tracks in the
#     collector's folder, as the working tree has them: an edit not yet
#     committed is in; a file git does not track, such as an env file
#     or a browser's session, never reaches the build;
#   - the build names release.Dockerfile, the collector's image, the
#     release image's tag and the commit;
#   - the tests run inside the image, but for a hybrid's;
#   - a tracked file the working tree lacks stops the build;
#   - the folder the context was copied to is gone afterwards.
# Nothing leaves the host.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE WEALTHDB_RELEASE_SOURCE
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid \
    GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid

T="$TMP/tree"
mkdir -p "$T/shared/release" "$T/collectors/alpha/tests" "$T/collectors/hybrid/tests" "$TMP/bin"
cp "$ROOT/shared/release/images.sh" "$ROOT/shared/release/release.Dockerfile" \
    "$ROOT/shared/release/release.Dockerfile.dockerignore" "$T/shared/release/"
printf 'FROM example\n' > "$T/collectors/alpha/Dockerfile"
printf 'print("committed")\n' > "$T/collectors/alpha/collect.py"
printf '#!/bin/sh\n' > "$T/collectors/alpha/entrypoint.sh" && chmod +x "$T/collectors/alpha/entrypoint.sh"
ln -s collect.py "$T/collectors/alpha/link.py"
printf 'def test_one():\n    pass\n' > "$T/collectors/alpha/tests/test_one.py"
printf 'FROM example\n' > "$T/collectors/hybrid/Dockerfile"
: > "$T/collectors/hybrid/.host-venv"
printf 'def test_one():\n    pass\n' > "$T/collectors/hybrid/tests/test_one.py"
git -C "$T" init -q && git -C "$T" add -A && git -C "$T" commit -q -m tree ||
    { bad "a git tree"; summary "release images tests"; exit 1; }
C="$(git -C "$T" rev-parse HEAD)"
# What a working checkout holds beside the tracked files.
printf 'print("edited")\n' > "$T/collectors/alpha/collect.py"
printf 'SECRET=s3cret-of-the-test\n' > "$T/collectors/alpha/.env"
printf '{"cookies": []}\n' > "$T/collectors/alpha/storageState.json"
mkdir -p "$T/collectors/alpha/data" && printf 'bronze\n' > "$T/collectors/alpha/data/drop.csv"

# The stand-in: `build` records its arguments and copies its context
# (the last argument) to STUB_CONTEXT/N, N counting the builds; `run`
# records its arguments.
cat > "$TMP/bin/docker" <<'STUB'
#!/bin/sh
echo "docker $*" >> "$STUB_LOG"
if [ "$1" = build ]; then
    for ctx in "$@"; do :; done
    n=$(( $(find "$STUB_CONTEXT" -mindepth 1 -maxdepth 1 | wc -l) + 1 ))
    cp -RP "$ctx" "$STUB_CONTEXT/$n"
fi
STUB
chmod +x "$TMP/bin/docker"
export STUB_LOG="$TMP/log" STUB_CONTEXT="$TMP/contexts"
images() {
    rm -rf "$STUB_CONTEXT" "$STUB_LOG" "$TMP/t" && mkdir -p "$STUB_CONTEXT" "$TMP/t"
    (cd "$TMP" && PATH="$TMP/bin:$PATH" TMPDIR="$TMP/t" sh "$T/shared/release/images.sh" "$@" 2>&1)
}

echo "the context:"
out="$(images rel alpha)"; rc=$?
[ "$rc" = 0 ] && ok "images.sh runs" || bad "exit $rc: $out"
ctx="$STUB_CONTEXT/1"
[ "$(cat "$ctx/collect.py" 2>/dev/null)" = 'print("edited")' ] &&
    ok "a tracked file goes in as the working tree has it" || bad "collect.py: $(cat "$ctx/collect.py" 2>&1)"
[ -f "$ctx/tests/test_one.py" ] && [ -f "$ctx/Dockerfile" ] && ok "...every tracked file" ||
    bad "the context: $(cd "$ctx" 2>/dev/null && find . | sort | tr '\n' ' ')"
[ -x "$ctx/entrypoint.sh" ] && ok "...with its execute bit" || bad "entrypoint.sh lost its execute bit"
[ "$(readlink "$ctx/link.py" 2>/dev/null)" = collect.py ] && ok "...and a link as a link" || bad "link.py is no link"
[ ! -e "$ctx/.env" ] && ok "an env file git does not track never reaches the build" || bad ".env is in the context"
[ ! -e "$ctx/storageState.json" ] && ok "...nor a browser's session" || bad "storageState.json is in the context"
[ ! -e "$ctx/data" ] && ok "...nor downloaded data" || bad "data/ is in the context"
[ -z "$(find "$TMP/t" -mindepth 1 2>/dev/null)" ] && ok "the copy is removed afterwards" ||
    bad "left behind: $(find "$TMP/t" -mindepth 1)"

echo "the build:"
build="$(grep '^docker build ' "$STUB_LOG")"
has "it builds release.Dockerfile" "-f $T/shared/release/release.Dockerfile" "$build"
has "...from the collector's image" "--build-arg IMAGE=wealthdb/alpha:rel" "$build"
has "...as its release image" "-t wealthdb/alpha:rel-release" "$build"
has "...labeled with the commit" "--label org.opencontainers.image.revision=$C" "$build"
has "its tests run inside it" "docker run --rm --pull=never --network none" "$(cat "$STUB_LOG")"
out="$(images rel hybrid)"; rc=$?
[ "$rc" = 0 ] && ok "a hybrid's release image is built" || bad "exit $rc: $out"
lacks "...and its tests run on its host venv, not here" "docker run" "$(cat "$STUB_LOG")"

echo "refusals:"
rm "$T/collectors/alpha/tests/test_one.py"
out="$(images rel alpha)"; rc=$?
[ "$rc" = 1 ] && has "a tracked file the working tree lacks stops it" "collectors/alpha/tests/test_one.py" "$out" ||
    bad "exit $rc: $out"
lacks "...before any build" "docker build" "$(cat "$STUB_LOG" 2>/dev/null)"
git -C "$T" checkout -q -- collectors/alpha/tests/test_one.py
mkdir -p "$T/collectors/beta" && printf 'FROM example\n' > "$T/collectors/beta/Dockerfile"
out="$(images rel beta)"; rc=$?
[ "$rc" = 1 ] && has "a folder git does not track stops it" "git tracks no file in collectors/beta" "$out" ||
    bad "exit $rc: $out"

echo
summary "release images tests"
