#!/usr/bin/env bash
# Behaviour test of what the release check's steps run from
# shared/release: check-version.sh, which lets a run with a version
# start, and ghcr-lib.sh, which signs Docker in to GHCR and runs a
# command again while the registry fails. Docker is a stand-in, and the
# repository a bare one in a temp folder. Nothing leaves the host.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid \
    GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid

echo "the version of a run:"
git init -q -b main "$TMP/work" && git -C "$TMP/work" commit -q --allow-empty -m one &&
    git -C "$TMP/work" tag -a -m v1.2.3 v1.2.3 && git -C "$TMP/work" tag v1.2.30 &&
    git clone -q --bare "$TMP/work" "$TMP/repo.git" || { bad "a repository"; summary "release check tests"; exit 1; }
version() { "$ROOT/shared/release/check-version.sh" "$@" 2>&1; }
out="$(version "" "$TMP/repo.git")"; rc=$?
[ "$rc" = 0 ] && [ -z "$out" ] && ok "a run without a version may start" || bad "exit $rc: $out"
out="$(version 1.2.4 "$TMP/repo.git")"; rc=$?
[ "$rc" = 0 ] && [ -z "$out" ] && ok "so may one with a version not yet tagged" || bad "exit $rc: $out"
out="$(version 1.2 "$TMP/repo.git")"; rc=$?
[ "$rc" = 0 ] && ok "...though a tag starts with it" || bad "exit $rc: $out"
out="$(version 1.2.3 "$TMP/repo.git")"; rc=$?
[ "$rc" = 1 ] && ok "a version that is released may not" || bad "exit $rc: $out"
has "...as its images do not change" "::error::v1.2.3 is released: the images of a release do not change" "$out"
for v in v1.2.4 1.2.4-rc1 1..2 .1 1. "1 2"; do
    out="$(version "$v" "$TMP/repo.git")"; rc=$?
    [ "$rc" = 1 ] && has "'$v' is no version" "::error::'$v' is no version such as 1.2.3" "$out" || bad "'$v': exit $rc: $out"
done
out="$(version 1.2.4 "$TMP/no-such-repo.git")"; rc=$?
[ "$rc" = 1 ] && has "a repository that cannot be read stops the run" "could not be read" "$out" || bad "exit $rc: $out"
out="$(version 1.2.4)"; rc=$?
[ "$rc" = 2 ] && has "one argument is a usage error" "usage: check-version.sh" "$out" || bad "exit $rc: $out"

echo "GHCR:"
# The stand-in fails its first STUB_FAILS calls, counted in a file, and
# notes each call's arguments and what it read on stdin.
mkdir -p "$TMP/bin"
cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
n="$(cat "$STUB_COUNT" 2>/dev/null || echo 0)"
echo $((n + 1)) > "$STUB_COUNT"
echo "docker $* stdin=$(cat)" >> "$STUB_LOG"
[ "$n" -ge "${STUB_FAILS:-0}" ]
STUB
chmod +x "$TMP/bin/docker"
export STUB_COUNT="$TMP/count" STUB_LOG="$TMP/log"
ghcr() {  # ghcr FAILS CMD...: CMD under the library, the stand-in failing FAILS times first
    local fails="$1"
    shift
    rm -f "$STUB_COUNT" "$STUB_LOG"
    (PATH="$TMP/bin:$PATH" STUB_FAILS="$fails" GHCR_RETRY_S=0 ACTOR=someone GHCR_TOKEN=s3cret-of-the-test \
        bash -c '. "$0"; "$@"' "$ROOT/shared/release/ghcr-lib.sh" "$@" 2>&1 </dev/null)
}
out="$(ghcr 0 ghcr_login)"; rc=$?
[ "$rc" = 0 ] && ok "a sign-in that works runs once" || bad "exit $rc: $out"
[ "$(cat "$STUB_LOG")" = "docker login ghcr.io -u someone --password-stdin stdin=s3cret-of-the-test" ] &&
    ok "...as the actor, the token on stdin and in no argument" || bad "the call: $(cat "$STUB_LOG")"
[ -z "$out" ] && ok "...and says nothing" || bad "it said: $out"
out="$(ghcr 2 ghcr_login)"; rc=$?
[ "$rc" = 0 ] && [ "$(cat "$STUB_COUNT")" = 3 ] && ok "a sign-in that fails twice is run a third time" ||
    bad "exit $rc after $(cat "$STUB_COUNT") calls: $out"
has "...saying so each time" "ghcr: ghcr_login_once failed (try 2 of 5); again in 0 s" "$out"
lacks "...and never the token" "s3cret" "$out"
out="$(ghcr 9 ghcr_login)"; rc=$?
[ "$rc" = 1 ] && [ "$(cat "$STUB_COUNT")" = 5 ] && ok "one that keeps failing fails after five runs" ||
    bad "exit $rc after $(cat "$STUB_COUNT") calls: $out"
out="$(ghcr 1 ghcr_retry docker push --quiet "an image")"; rc=$?
[ "$rc" = 0 ] && [ "$(grep -c '^docker push --quiet an image ' "$STUB_LOG")" = 2 ] &&
    ok "any command runs again the same way, its arguments whole" || bad "exit $rc: $(cat "$STUB_LOG")"
has "...and a failed try names it whole" "ghcr: docker push --quiet an image failed (try 1 of 5)" "$out"
out="$(ghcr 0 ghcr_retry sh -c 'exit 7')"; rc=$?
[ "$rc" = 7 ] && ok "the status is the command's last" || bad "exit $rc: $out"

echo
summary "release check tests"
