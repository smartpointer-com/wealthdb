#!/usr/bin/env bash
# Behaviour test of shared/release/release.sh and github.py, in a tree of
# its own with a bare origin, a tap with a bare origin, a stand-in for
# ssh-keygen's signer, a loopback stand-in for GitHub's API and stand-ins
# for the scripts that build (release-deb.sh, release-formula.sh,
# lock.py, ci-sums.py):
#   - each run goes on from the first step not done, and stops at a step
#     that needs a person with what to do: start the release check, run
#     it again with the version, make an image public, publish the
#     release; with --wait it waits for a release check that runs;
#   - a failed job, a release that differs from the files, a checkout
#     with changes or off main, a version not past the last tag, no
#     notes and no config each fail the run;
#   - the tag and the tap's commit are signed, and each push waits for
#     a yes;
#   - a run over a release that is out changes nothing.
# Nothing leaves the host.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
srv=
trap '[ -n "$srv" ] && kill "$srv" 2>/dev/null; rm -rf "$TMP"' EXIT
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE
# git signs with ssh-keygen -Y sign -f KEY FILE, which writes FILE.sig;
# the stand-in writes a signature block there, so a signed tag or commit
# is seen as signed without a key (ssh-keygen also needs the user in
# /etc/passwd, which a container's user may not be).
cat > "$TMP/sign" <<'STUB'
#!/bin/sh
for f in "$@"; do :; done
printf -- '-----BEGIN SSH SIGNATURE-----\nc3RhbmQtaW4=\n-----END SSH SIGNATURE-----\n' > "$f.sig"
STUB
chmod +x "$TMP/sign"
: > "$TMP/key"
cat > "$TMP/gitconfig" <<EOF
[user]
    name = test
    email = test@example.invalid
    signingkey = $TMP/key
[gpg]
    format = ssh
[gpg "ssh"]
    program = $TMP/sign
[init]
    defaultBranch = main
EOF
export GIT_CONFIG_GLOBAL="$TMP/gitconfig" GIT_CONFIG_NOSYSTEM=1

# The tree: the walk and its helpers as they are, stand-ins for the rest.
T="$TMP/tree"
mkdir -p "$T/shared/release" "$T/shared/deb" "$T/shared/brew" "$T/shared/wrappers" \
    "$T/collectors/alpha" "$T/collectors/beta"
cp "$ROOT/shared/release/release.sh" "$ROOT/shared/release/github.py" "$T/shared/release/"
cp "$ROOT/shared/wrappers/envfile-lib.sh" "$T/shared/wrappers/"
: > "$T/collectors/alpha/Dockerfile"
: > "$T/collectors/beta/Dockerfile"
cat > "$T/shared/release/lock.py" <<'STUB'
import os, sys
sys.exit(1 if sys.argv[3] in os.environ.get("STUB_PRIVATE", "").split() else 0)
STUB
cat > "$T/shared/deb/ci-sums.py" <<'STUB'
import os, sys
if os.environ.get("STUB_CI_FAIL"):
    sys.exit(1)
print("package " + os.environ["STUB_PACKAGE"])
print("engine " + "b" * 64)
print("lock " + os.environ["STUB_LOCK"])
STUB
cat > "$T/shared/deb/release-deb.sh" <<'STUB'
#!/bin/sh
echo "release-deb $*" >> "$STUB_CALLS"
mkdir -p "$2"
printf 'a package' > "$2/wealthdb_$1_amd64.deb"
printf 'a lock' > "$2/images.lock"
STUB
cat > "$T/shared/brew/release-formula.sh" <<'STUB'
#!/bin/sh
echo "release-formula $*" >> "$STUB_CALLS"
echo "formula of $1"
STUB
chmod +x "$T/shared/deb/release-deb.sh" "$T/shared/brew/release-formula.sh"
git init -q --bare "$TMP/origin.git"
git -C "$T" init -q && git -C "$T" add -A && git -C "$T" commit -q -m one &&
    git -C "$T" tag -a -m v1.2.2 v1.2.2 && echo two > "$T/two" && git -C "$T" add two &&
    git -C "$T" commit -q -m two && git -C "$T" remote add origin "$TMP/origin.git" &&
    git -C "$T" push -q origin main v1.2.2 || { bad "a git tree"; summary "release walk tests"; exit 1; }
C="$(git -C "$T" rev-parse HEAD)"

# The tap, with a formula of the release before.
git init -q --bare "$TMP/tap.git"
TAP="$TMP/tap"
mkdir -p "$TAP/Formula" && echo "formula of 1.2.2" > "$TAP/Formula/wealthdb.rb"
git -C "$TAP" init -q && git -C "$TAP" add -A && git -C "$TAP" commit -q -m one &&
    git -C "$TAP" remote add origin "$TMP/tap.git" && git -C "$TAP" push -q origin main

mkdir -p "$TMP/notes" "$TMP/api"
printf 'The notes of v1.2.3.\n' > "$TMP/notes/v1.2.3.md"
printf 'RELEASE_NOTES=%s\nRELEASE_OUT=%s\nRELEASE_TAP=%s\n' "$TMP/notes" "$TMP/out" "$TAP" > "$TMP/release.cfg"
sum_of() { printf '%s' "$1" | { sha256sum 2>/dev/null || shasum -a 256; } | cut -d' ' -f1; }
export STUB_PACKAGE="$(sum_of 'a package')" STUB_LOCK="$(sum_of 'a lock')" STUB_CALLS="$TMP/calls"
export WEALTHDB_RELEASE_CFG="$TMP/release.cfg" WEALTHDB_RELEASE_POLL_S=0
: > "$STUB_CALLS"

# The API: release-check's runs from runs.json, a run's jobs from
# jobs-ID.json, a release from release-TAG.json, else 404.
python3 -I - "$TMP/api" > "$TMP/port" <<'PY' &
import http.server, os, re, socketserver, sys
api = sys.argv[1]
R = "/repos/smartpointer-com/wealthdb"
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):
        path = self.path.split("?")[0]
        name = ""
        if path == R + "/actions/workflows/release-check.yml/runs":
            name = "runs.json"
        elif m := re.fullmatch(R + r"/actions/runs/(\d+)/jobs", path):
            name = f"jobs-{m.group(1)}.json"
        elif m := re.fullmatch(R + r"/releases/tags/(v[0-9.]+)", path):
            name = f"release-{m.group(1)}.json"
        f = os.path.join(api, name)
        if not name or not os.path.exists(f):
            self.send_error(404)
            return
        body = open(f, "rb").read()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
# socketserver's server: http.server's looks up the host's name first,
# which takes seconds on some Macs.
srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
print(srv.server_address[1], flush=True)
srv.serve_forever()
PY
srv=$!
disown "$srv"
for _ in $(seq 300); do [ -s "$TMP/port" ] && break; sleep 0.1; done
[ -s "$TMP/port" ] || { echo "the fake API did not start" >&2; exit 1; }
export WEALTHDB_GITHUB_API="http://127.0.0.1:$(cat "$TMP/port")"

runs() {  # runs JOB=STATE...: one run of the release check with these jobs
    printf '{"workflow_runs": [{"id": 7, "html_url": "https://example.invalid/run/7"}]}\n' > "$TMP/api/runs.json"
    python3 -I - "$TMP/api/jobs-7.json" "$@" <<'PY'
import json, sys
jobs = []
for a in sys.argv[2:]:
    name, state = a.rsplit("=", 1)
    jobs.append({"name": name, "status": "in_progress" if state == "running" else "completed",
                 "conclusion": {"running": None}.get(state, state)})
json.dump({"jobs": jobs}, open(sys.argv[1], "w"))
PY
}
passed() { runs native=success native-macos=success "images (amd64, ubuntu-24.04)=success" \
    "images (arm64, ubuntu-24.04-arm)=success" images-index=success deb=success; }
published() {  # published DEB_SUM: the release, its .deb of that sum
    python3 -I - "$TMP/api/release-v1.2.3.json" "$1" "$STUB_LOCK" <<'PY'
import json, sys
json.dump({"draft": False, "body": "The notes of v1.2.3.\r\n", "assets": [
    {"name": "wealthdb_1.2.3_amd64.deb", "digest": "sha256:" + sys.argv[2]},
    {"name": "images.lock", "digest": "sha256:" + sys.argv[3]}]}, open(sys.argv[1], "w"))
PY
}
walk() { (cd "$TMP" && "$T/shared/release/release.sh" "$@" 2>&1); }

echo "the release check:"
printf '{"workflow_runs": []}\n' > "$TMP/api/runs.json"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && ok "no run yet: the walk stops, status 0" || bad "exit $rc: $out"
has "...after the commit" "done: v1.2.3 is $(git -C "$T" rev-parse --short "$C")" "$out"
has "...saying where to start it" "https://github.com/smartpointer-com/wealthdb/actions/workflows/release-check.yml" "$out"
has "...with the version" "with the version 1.2.3" "$out"
runs native=success deb=failure images-index=skipped
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && ok "a failed job fails the walk" || bad "exit $rc: $out"
has "...naming it and the run" "failed (deb): https://example.invalid/run/7" "$out"
runs native=success "images (amd64, ubuntu-24.04)=running"
out="$(walk 1.2.3 </dev/null)"
has "a run that goes on stops the walk without --wait" "It is running: https://example.invalid/run/7" "$out"
# With --wait the walk asks again until the run ends; it then goes on.
(sleep 1; passed) &
out="$(WEALTHDB_RELEASE_POLL_S=0.2 STUB_PRIVATE=alpha walk 1.2.3 --wait </dev/null)"
wait
has "--wait asks again while the run goes on" "running; asking again in 0.2 s" "$out"
has "...and goes on once it passed" "done: passed: https://example.invalid/run/7" "$out"
# An API that cannot be read fails a walk, but a --wait asks again.
mv "$TMP/api/runs.json" "$TMP/api/runs.later"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "an API that cannot be read fails the walk" "GitHub's API could not be read" "$out" ||
    bad "an unread API exits $rc: $out"
(sleep 1; mv "$TMP/api/runs.later" "$TMP/api/runs.json") &
out="$(WEALTHDB_RELEASE_POLL_S=0.2 STUB_PRIVATE=alpha walk 1.2.3 --wait </dev/null)"
wait
has "...and a --wait asks again" "GitHub's API could not be read; asking again in 0.2 s" "$out"
has "...going on once it answers" "done: passed: https://example.invalid/run/7" "$out"
runs native=success "images (amd64, ubuntu-24.04)=skipped" deb=success
out="$(walk 1.2.3 </dev/null)"
has "a run without the version is started again" "It ran without the version 1.2.3" "$out"
passed
out="$(STUB_CI_FAIL=1 walk 1.2.3 </dev/null)"
has "...and so is one whose package is of another version" "It ran without the version 1.2.3" "$out"

echo "the images:"
out="$(STUB_PRIVATE=beta walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && ok "an image not public stops the walk" || bad "exit $rc: $out"
has "...with the settings of each such image" \
    "https://github.com/orgs/smartpointer-com/packages/container/wealthdb-beta/settings" "$out"
lacks "...and of no other" "wealthdb-alpha/settings" "$out"
lacks "...before any tag" "Signing v1.2.3" "$out"

echo "the tag, the package and the push:"
out="$(walk 1.2.3 <<<"n")"; rc=$?
[ "$rc" = 0 ] && ok "a push declined stops the walk" || bad "exit $rc: $out"
git -C "$T" cat-file tag v1.2.3 2>/dev/null | grep -q 'BEGIN SSH SIGNATURE' &&
    ok "the tag is signed" || bad "no signed tag v1.2.3"
has "the package is built from the tag" "release-deb 1.2.3 $TMP/out/v1.2.3" "$(cat "$STUB_CALLS")"
has "...and asks before the push" "Push v1.2.3 to GitHub? [y/N]" "$out"
[ -z "$(git -C "$T" ls-remote origin refs/tags/v1.2.3)" ] && ok "...and pushes nothing on a no" || bad "the tag was pushed"
: > "$STUB_CALLS"
out="$(walk 1.2.3 <<<"y")"; rc=$?
[ -n "$(git -C "$T" ls-remote origin refs/tags/v1.2.3)" ] && ok "on a yes the tag is pushed" || bad "no tag on origin: $out"
lacks "the package of the release check is not built again" "release-deb" "$(cat "$STUB_CALLS")"
[ "$rc" = 0 ] && ok "no release yet: the walk stops" || bad "exit $rc: $out"
has "...saying where to publish it" "https://github.com/smartpointer-com/wealthdb/releases/new?tag=v1.2.3" "$out"
has "...with the files to attach" "attach $TMP/out/v1.2.3/images.lock" "$out"

echo "the release:"
published "$(sum_of 'another package')"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && ok "a release with another file fails the walk" || bad "exit $rc: $out"
has "...naming the file" "wealthdb_1.2.3_amd64.deb on the release is not the file" "$out"
published "$STUB_PACKAGE"
out="$(walk 1.2.3 <<<"y")"; rc=$?
[ "$rc" = 0 ] && ok "a release with the notes and both files: the walk goes on" || bad "exit $rc: $out"
[ "$(cat "$TAP/Formula/wealthdb.rb")" = "formula of 1.2.3" ] && ok "the tap gets the release's formula" ||
    bad "the tap's formula: $(cat "$TAP/Formula/wealthdb.rb")"
git -C "$TAP" cat-file commit HEAD | grep -q 'BEGIN SSH SIGNATURE' && ok "...in a signed commit" || bad "the tap's commit is not signed"
[ "$(git -C "$TAP" log -1 --format=%s)" = "wealthdb 1.2.3: the formula of the release" ] &&
    ok "...named as the tap's commits are" || bad "the tap's commit: $(git -C "$TAP" log -1 --format=%s)"
[ "$(git -C "$TAP" rev-parse HEAD)" = "$(git --git-dir="$TMP/tap.git" rev-parse main)" ] &&
    ok "...pushed on a yes" || bad "the tap's commit is not pushed"
has "...and the release is out" "v1.2.3 is out." "$out"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && ok "a walk over a release that is out passes" || bad "exit $rc: $out"
lacks "...asking nothing" "[y/N]" "$out"

echo "refusals:"
refused() {  # refused DESC NEEDLE STATUS ARGS...
    local desc="$1" needle="$2" want="$3" out rc
    shift 3
    out="$(walk "$@" </dev/null)"; rc=$?
    [ "$rc" = "$want" ] && ok "$desc: exit $want" || bad "$desc: exit $rc: $out"
    has "$desc: says why" "$needle" "$out"
}
refused "a version not past the last tag" "is not past the last tag, v1.2.3" 1 1.2.1
refused "a version with its v" "without its v" 2 v1.2.4
refused "no version" "usage: release.sh" 2
out="$(walk --help </dev/null)"; rc=$?
[ "$rc" = 0 ] && has "--help says what it does" "walk the release of vVERSION" "$out" || bad "--help exits $rc"
echo changed > "$T/two"
refused "a checkout with changes" "this checkout has changes" 1 1.2.4
git -C "$T" checkout -q -- two
echo three > "$T/three" && git -C "$T" add three && git -C "$T" commit -q -m three
refused "a checkout off main as GitHub has it" "not at main as GitHub has it" 1 1.2.4
git -C "$T" push -q origin main
refused "no notes" "no notes at $TMP/notes/v1.2.4.md" 1 1.2.4
out="$(WEALTHDB_RELEASE_CFG="$TMP/none.cfg" walk 1.2.4 </dev/null)"
has "no config" "it names RELEASE_NOTES, RELEASE_OUT and RELEASE_TAP" "$out"
printf 'RELEASE_NOTES=%s\n' "$TMP/notes" > "$TMP/half.cfg"
out="$(WEALTHDB_RELEASE_CFG="$TMP/half.cfg" walk 1.2.4 </dev/null)"
has "a config without a folder" "sets no RELEASE_OUT" "$out"

echo
summary "release walk tests"
