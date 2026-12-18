#!/usr/bin/env bash
# Behavior test of shared/deb/release-deb.sh and ci-sums.py, in a small
# git tree with a tag, a stand-in build.sh and a loopback stand-in for
# GitHub's API:
#   - the release check's sums come from the newest passed deb job that
#     shows the three notices of the version; a failed job, and notices
#     of another version, do not count; they are read with the token
#     when one is named; no passed job is status 1, an API that cannot
#     be read or an answer cut off status 4, a version of another shape
#     status 2;
#   - the release's images.lock is written into OUT (a stand-in
#     lock.py), read without the GHCR_TOKEN of the environment; one
#     that is not the release check's is refused before anything is
#     built;
#   - a package equal to the release check's prints the lines for the
#     release notes; the build is of the tag, with the lock;
#   - a package that differs is refused, saying whether the engine
#     differs too, and how to drop a stale build image;
#   - with no passed job of the version, nothing is built;
#   - no tag, scripts that differ from the tag, a version of another
#     shape and a failed build are refused, each with its own message
#     alone.
# Nothing leaves the host.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
srv=
trap '[ -n "$srv" ] && kill "$srv" 2>/dev/null; rm -rf "$TMP"' EXIT
T="$TMP/tree" API="$TMP/api"
mkdir -p "$T/shared/deb" "$T/shared/images" "$T/shared/release" "$T/shared/wrappers" "$T/wealthdb" "$API"
# The stand-in lock.py prints STUB_LOCK_TEXT, or fails with STUB_LOCK_RC.
# A GHCR_TOKEN it is given is noted in STUB_TOKEN_SEEN.
cat > "$T/shared/release/lock.py" <<'STUB'
import os, sys
if os.environ.get("GHCR_TOKEN"):
    open(os.environ["STUB_TOKEN_SEEN"], "w").write("seen\n")
if os.environ.get("STUB_LOCK_RC"):
    sys.exit(int(os.environ["STUB_LOCK_RC"]))
sys.stdout.write(os.environ["STUB_LOCK_TEXT"])
STUB
cp "$ROOT/shared/deb/release-deb.sh" "$ROOT/shared/deb/ci-sums.py" "$T/shared/deb/"
cp "$ROOT/shared/release/github.py" "$T/shared/release/"
cp "$ROOT/shared/images/deb-build.Dockerfile" "$T/shared/images/"
cp "$ROOT/shared/wrappers/image-tag.sh" "$T/shared/wrappers/"
printf 'FROM golang:9.9-example\n' > "$T/wealthdb/Dockerfile"
# The stand-in build.sh records its arguments and prints the sums it is
# given, as build.sh prints them.
cat > "$T/shared/deb/build.sh" <<'STUB'
#!/bin/sh
printf '%s\n' "$@" > "$STUB_ARGS"
echo "build.sh: engine sha256 $STUB_ENGINE"
echo "build.sh: sha256 $STUB_PACKAGE  wealthdb_$1_amd64.deb"
exit "${STUB_RC:-0}"
STUB
chmod +x "$T/shared/deb/build.sh"
export GIT_CONFIG_GLOBAL=/dev/null GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid \
    GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid
git -C "$T" init -q && git -C "$T" add -A && git -C "$T" commit -q -m tree &&
    git -C "$T" tag -a -m v1.2.3 v1.2.3 || { bad "a git tree"; summary "deb release tests"; exit 1; }
C="$(git -C "$T" rev-parse HEAD)"

hex() { printf "$1%.0s" $(seq 64); }
P="$(hex a)" E="$(hex b)" X="$(hex c)" Y="$(hex d)"
export STUB_LOCK_TEXT="# wealthdb v1.2.3: the image of each collector that runs in a container
alpha registry.example/o/wealthdb-alpha@sha256:$(hex e)
"
L="$(printf '%s' "$STUB_LOCK_TEXT" | { sha256sum 2>/dev/null || shasum -a 256; } | cut -d' ' -f1)"
notes() {  # notes ID VERSION PACKAGE ENGINE LOCK: the annotations of one job
    printf '[{"title": "deb v%s package", "message": "%s"}, {"title": "deb v%s engine", "message": "%s"},
      {"title": "deb v%s lock", "message": "%s"}, {"title": "", "message": "a runner notice"}]\n' \
        "$2" "$3" "$2" "$4" "$2" "$5" > "$API/ann-$1.json"
}
# Job 3 is newest but shows another version, job 1 failed; job 2 counts.
printf '{"check_runs": [{"id": 1, "conclusion": "failure"}, {"id": 3, "conclusion": "success"},
  {"id": 2, "conclusion": "success"}]}\n' > "$API/runs.json"
notes 1 1.2.3 "$X" "$Y" "$X"
notes 2 1.2.3 "$P" "$E" "$L"
notes 3 1.2.2 "$X" "$Y" "$X"

# The API: a commit's check runs from runs.json, a job's annotations
# from ann-ID.json, whatever the query. With a file FILE.cut beside
# FILE, the answer states a length longer than FILE, as one cut off
# does. Each request's token is noted in "requests".
python3 -I - "$API" "$C" > "$TMP/port" <<'PY' &
import http.server, os, re, socketserver, sys
api, commit = sys.argv[1], sys.argv[2]
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):
        path = self.path.split("?")[0]
        with open(os.path.join(api, "requests"), "a") as f:
            f.write(f"GET {path} auth={self.headers.get('Authorization', '-')}\n")
        m = re.fullmatch(r"/repos/smartpointer-com/wealthdb/check-runs/(\d+)/annotations", path)
        name = (f"ann-{m.group(1)}.json" if m else "runs.json"
                if path == f"/repos/smartpointer-com/wealthdb/commits/{commit}/check-runs" else "")
        f = os.path.join(api, name)
        if not name or not os.path.exists(f):
            self.send_error(404)
            return
        body = open(f, "rb").read()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body) + (10 if os.path.exists(f + ".cut") else 0)))
        self.end_headers()
        self.wfile.write(body)
# socketserver's server: http.server's looks up the host's name first,
# which takes seconds on some Macs.
srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
print(srv.server_address[1], flush=True)
srv.serve_forever()
PY
srv=$!
disown "$srv"  # its end at exit is no news
for _ in $(seq 300); do [ -s "$TMP/port" ] && break; sleep 0.1; done
[ -s "$TMP/port" ] || { echo "the fake API did not start" >&2; exit 1; }
export WEALTHDB_GITHUB_API="http://127.0.0.1:$(cat "$TMP/port")" STUB_ARGS="$TMP/args" \
    STUB_TOKEN_SEEN="$TMP/token-seen"
release() { (cd "$TMP" && rm -f "$STUB_ARGS" && "$T/shared/deb/release-deb.sh" "$@" 2>&1); }

echo "the release check's sums:"
out="$(python3 -I "$T/shared/deb/ci-sums.py" "$C" 1.2.3 2>&1)"
has "the newest passed job of the version counts" "package $P" "$out"
has "...with its engine" "engine $E" "$out"
has "...and its lock" "lock $L" "$out"
lacks "...read without a token when none is named" "Bearer" "$(cat "$API/requests")"
printf 't0ken-of-the-test\n' > "$TMP/token" && chmod 600 "$TMP/token"
: > "$API/requests"
out="$(WEALTHDB_GITHUB_TOKEN_FILE="$TMP/token" python3 -I "$T/shared/deb/ci-sums.py" "$C" 1.2.3 2>&1)"; rc=$?
[ "$rc" = 0 ] && ok "a token named: the sums are read" || bad "exit $rc: $out"
[ -z "$(grep -v 'auth=Bearer t0ken-of-the-test' "$API/requests")" ] && [ -s "$API/requests" ] &&
    ok "...with the token, on every request" || bad "the requests: $(cat "$API/requests")"
out="$(python3 -I "$T/shared/deb/ci-sums.py" "$C" 1.2.4 2>&1)"; rc=$?
[ "$rc" = 1 ] && has "no passed job of the version: status 1" "with the version 1.2.4" "$out" || bad "exit $rc: $out"
out="$(WEALTHDB_GITHUB_API="http://127.0.0.1:1" python3 -I "$T/shared/deb/ci-sums.py" "$C" 1.2.3 2>&1)"; rc=$?
[ "$rc" = 4 ] && has "an API that cannot be read: status 4" "GitHub's API could not be read" "$out" ||
    bad "exit $rc: $out"
touch "$API/runs.json.cut"
out="$(python3 -I "$T/shared/deb/ci-sums.py" "$C" 1.2.3 2>&1)"; rc=$?
[ "$rc" = 4 ] && has "an answer cut off: status 4" "GitHub's API could not be read" "$out" || bad "exit $rc: $out"
lacks "...with no traceback" "Traceback" "$out"
rm "$API/runs.json.cut"
out="$(python3 -I "$T/shared/deb/ci-sums.py" "$C" 1.2 2>&1)"; rc=$?
[ "$rc" = 2 ] && has "a version of two parts: status 2" "'1.2' is no version such as 1.2.3" "$out" || bad "exit $rc: $out"

echo "the same package:"
out="$(GHCR_TOKEN=s3cret-of-the-test STUB_PACKAGE="$P" STUB_ENGINE="$E" release 1.2.3 "$TMP/out")"
rc=$?
[ "$rc" = 0 ] && ok "it passes" || bad "exit $rc: $out"
[ ! -e "$STUB_TOKEN_SEEN" ] && ok "...the lock read without the GHCR_TOKEN of the environment" ||
    bad "lock.py was given GHCR_TOKEN"
has "...and prints the lines for the release notes" "    wealthdb_1.2.3_amd64.deb  sha256 $P" "$out"
has "...the lock's among them" "    images.lock  sha256 $L" "$out"
has_item "the build is of the tag" "v1.2.3" "$(cat "$STUB_ARGS" 2>/dev/null)"
has_item "...with the lock it wrote into OUT" "$TMP/out/images.lock" "$(cat "$STUB_ARGS" 2>/dev/null)"
[ "$(cat "$TMP/out/images.lock")" = "${STUB_LOCK_TEXT%$'\n'}" ] && ok "...which is what GHCR holds" ||
    bad "the lock in OUT: $(cat "$TMP/out/images.lock")"

echo "another package:"
out="$(STUB_PACKAGE="$X" STUB_ENGINE="$E" release 1.2.3 "$TMP/out")"
rc=$?
[ "$rc" = 1 ] && ok "a package that differs is refused" || bad "exit $rc: $out"
has "...saying the engine is the same" "though the engine is" "$out"
lacks "...and printing no line for the notes" "sha256 $X" "$(printf '%s\n' "$out" | grep '^    ')"
out="$(STUB_PACKAGE="$X" STUB_ENGINE="$Y" release 1.2.3 "$TMP/out")"
has "an engine that differs is named" "the engine differs too (here $Y, there $E)" "$out"
has "...with how to drop a stale build image" "make cleanall-native drops the build image here" "$out"

echo "refusals:"
rm -f "$STUB_ARGS"
out="$(STUB_LOCK_TEXT="another lock
" STUB_PACKAGE="$P" STUB_ENGINE="$E" release 1.2.3 "$TMP/out")"; rc=$?
[ "$rc" = 1 ] && ok "a lock that is not the release check's is refused" || bad "exit $rc: $out"
has "...saying so" "are not the ones the release check's package locks" "$out"
[ ! -e "$STUB_ARGS" ] && ok "...and nothing is built" || bad "it built: $(cat "$STUB_ARGS")"
out="$(STUB_LOCK_RC=1 STUB_PACKAGE="$P" STUB_ENGINE="$E" release 1.2.3 "$TMP/out")"
has "no lock from GHCR" "no images.lock of v1.2.3" "$out"
[ ! -e "$STUB_ARGS" ] && ok "...and nothing is built" || bad "it built: $(cat "$STUB_ARGS")"
out="$(STUB_PACKAGE="$P" STUB_ENGINE="$E" release 1.2.2 "$TMP/out")"
has "no tag of the version" "this checkout has no tag v1.2.2" "$out"
git -C "$T" tag -a -m v1.2.4 v1.2.4
out="$(STUB_PACKAGE="$P" STUB_ENGINE="$E" release 1.2.4 "$TMP/out")"
has "no passed job of the version" "with the version 1.2.4" "$out"
[ ! -e "$STUB_ARGS" ] && ok "...and nothing is built" || bad "it built: $(cat "$STUB_ARGS")"
echo "# changed" >> "$T/shared/deb/build.sh"
out="$(STUB_PACKAGE="$P" STUB_ENGINE="$E" release 1.2.3 "$TMP/out")"
has "scripts that differ from the tag" "check the tag out first" "$out"
git -C "$T" checkout -q -- shared/deb/build.sh
out="$(release v1.2.3 "$TMP/out")"
has "a version with its v" "without its v" "$out"
for v in 1.2.3-rc1 1.2 1.2.3.4; do
    out="$(release "$v" "$TMP/out")"
    has "a version of another shape: $v" "'$v' is no version such as 1.2.3" "$out"
done
out="$(STUB_PACKAGE="$P" STUB_ENGINE="$E" STUB_RC=1 release 1.2.3 "$TMP/out")"
has "a failed build" "release-deb.sh: the build failed" "$out"
lacks "...with no line on a status file that is missing" "No such file" "$out"

echo
summary "deb release tests"
