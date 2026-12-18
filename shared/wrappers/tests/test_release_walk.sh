#!/usr/bin/env bash
# Behavior test of shared/release/release.sh and github.py, in a tree of
# its own with a bare origin, a tap with a bare origin, a stand-in for
# ssh-keygen's signer, a loopback stand-in for GitHub's API and stand-ins
# for the scripts that build (release-deb.sh, bottle.sh,
# release-formula.sh, lock.py, ci-sums.py):
#   - each run goes on from the first step not done, and stops at a step
#     that needs a person with what to do: start the release check, run
#     it again with the version, make an image public, publish the
#     release; with --wait it waits for a release check that runs, and
#     for an API that cannot be read;
#   - a run that is not completed is running, whatever its jobs say so
#     far: one GitHub lists before its jobs, and one with a job failed
#     beside a job that runs;
#   - with a token it starts the check and runs failed jobs again, each
#     after a yes, and saves a failed job's log; the token reaches the
#     API alone, and no output; a token the environment names, not the
#     config, is not used; a token file of more than one line, or none,
#     is refused;
#   - an answer of GitHub's that is cut off reads as an API that could
#     not be read, in the check and in the release's files;
#   - GitHub's own words on a refusal print, and only a refusal of
#     access reads as the token's;
#   - an image that cannot be read without a sign-in is named with the
#     reason lock.py gives, read without the GHCR_TOKEN of the
#     environment;
#   - a failed job, a release that differs from the files or the notes,
#     an answer of GitHub's that is not as expected, a tag on GitHub
#     that is not this one, a tap without the formula, with changes or
#     behind its main, a checkout with changes or off main, a version
#     not past the last tag or of another shape, no notes and no config
#     each fail the run;
#   - a tap that has a newer release's formula keeps it;
#   - the bottle is built once the tag is pushed and before the
#     release is published, is a file of the release, and reaches the
#     formula; no guest to build it in stops the run with what to do,
#     two bottles of the release fail it, and RELEASE_BOTTLE=no builds
#     none;
#   - the tag and the tap's commit are signed, and each push waits for
#     a yes; a tap's commit that cannot be signed leaves the tap clean;
#   - the apt repository's index lists the package, signed with gpg by
#     the key of its wealthdb.asc (a throwaway key here), in a signed
#     commit whose push waits for a yes; the walk then waits for a
#     loopback stand-in of its site to serve the index; an index that
#     cannot be signed, and one that keeps only newer versions, leave the
#     checkout clean; an apt repository with changes, not at its main,
#     without the key, or with no secret key for it fails the run;
#   - a run over a release that is out changes nothing.
# The cases of the apt repository and of a release that is out need gpg
# and gpgv. Without them they are skipped, and under CI they fail.
# Nothing leaves the host.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
srv=
trap '[ -n "$srv" ] && kill "$srv" 2>/dev/null
    for h in gnupg nokey; do GNUPGHOME="$TMP/$h" gpgconf --kill gpg-agent 2>/dev/null; done
    rm -rf "$TMP"' EXIT
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE
# git signs with ssh-keygen -Y sign -f KEY FILE, which writes FILE.sig;
# the stand-in writes a signature block there, so a signed tag or commit
# is seen as signed without a key (ssh-keygen also needs the user in
# /etc/passwd, which a container's user may not be).
cat > "$TMP/sign" <<'STUB'
#!/bin/sh
[ -z "${STUB_SIGN_RC:-}" ] || exit "$STUB_SIGN_RC"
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
# No walk here reaches the account's own keys.
export GNUPGHOME="$TMP/gnupg"

# The tree: the walk and its helpers as they are, stand-ins for the rest.
T="$TMP/tree"
mkdir -p "$T/shared/release" "$T/shared/deb" "$T/shared/brew" "$T/shared/wrappers" "$T/shared/apt" \
    "$T/collectors/alpha" "$T/collectors/beta"
cp "$ROOT/shared/release/release.sh" "$ROOT/shared/release/github.py" "$T/shared/release/"
cp "$ROOT/shared/apt/apt.py" "$ROOT/shared/apt/pages.yml" "$T/shared/apt/"
cp "$ROOT/shared/wrappers/envfile-lib.sh" "$T/shared/wrappers/"
: > "$T/collectors/alpha/Dockerfile"
: > "$T/collectors/beta/Dockerfile"
# The stand-in lock.py fails for each image STUB_PRIVATE names, and
# notes a GHCR_TOKEN it is given.
cat > "$T/shared/release/lock.py" <<'STUB'
import os, sys
if os.environ.get("GHCR_TOKEN"):
    open(os.environ["STUB_CALLS"], "a").write("lock.py with GHCR_TOKEN\n")
if sys.argv[3] in os.environ.get("STUB_PRIVATE", "").split():
    sys.exit(f"lock.py: o/wealthdb-{sys.argv[3]}: the reason of the test")
STUB
# The stand-in ci-sums.py fails with STUB_CI_RC when it is set.
cat > "$T/shared/deb/ci-sums.py" <<'STUB'
import os, sys
if os.environ.get("STUB_CI_RC"):
    print("ci-sums.py: the reason of the test", file=sys.stderr)
    sys.exit(int(os.environ["STUB_CI_RC"]))
print("package " + os.environ["STUB_PACKAGE"])
print("engine " + "b" * 64)
print("lock " + os.environ["STUB_LOCK"])
STUB
cat > "$T/shared/deb/release-deb.sh" <<'STUB'
#!/bin/sh
echo "release-deb $*" >> "$STUB_CALLS"
mkdir -p "$2"
cp "$STUB_DEB" "$2/wealthdb_$1_amd64.deb"
printf 'a lock' > "$2/images.lock"
STUB
cat > "$T/shared/brew/release-formula.sh" <<'STUB'
#!/bin/sh
echo "release-formula $*" >> "$STUB_CALLS"
echo "formula of $1"
STUB
# The stand-in bottle.sh fails with STUB_BOTTLE_RC when it is set.
cat > "$T/shared/brew/bottle.sh" <<'STUB'
#!/bin/sh
if [ "$1" = --go ]; then
    echo "bottle --go $2" >> "$STUB_CALLS"
    [ -z "${STUB_GO_RC:-}" ] || { echo "bottle.sh: the Go of the test" >&2; exit "$STUB_GO_RC"; }
    echo "the guest's Homebrew builds with the tree's Go"
    exit 0
fi
echo "bottle $1 lock=$3 out=$4 formula=$(cat "$2")" >> "$STUB_CALLS"
[ -z "${STUB_BOTTLE_RC:-}" ] || { echo "bottle.sh: the reason of the test" >&2; exit "$STUB_BOTTLE_RC"; }
printf 'a bottle' > "$4/wealthdb-$1.arm64_test.bottle.tar.gz"
echo "bottle $4/wealthdb-$1.arm64_test.bottle.tar.gz"
echo "tag arm64_test"
STUB
chmod +x "$T/shared/deb/release-deb.sh" "$T/shared/brew/release-formula.sh" "$T/shared/brew/bottle.sh"
git init -q --bare --object-format=sha1 "$TMP/origin.git"
git -C "$T" init -q --object-format=sha1 && git -C "$T" add -A && git -C "$T" commit -q -m one &&
    git -C "$T" tag -a -m v1.2.2 v1.2.2 && echo two > "$T/two" && git -C "$T" add two &&
    git -C "$T" commit -q -m two && git -C "$T" remote add origin "$TMP/origin.git" &&
    git -C "$T" push -q origin main v1.2.2 || { bad "a git tree"; summary "release walk tests"; exit 1; }
C="$(git -C "$T" rev-parse HEAD)"

# The tap, with a formula of the release before. It and the apt
# repository (below) are SHA-256 git repositories here, and the tree
# above is SHA-1: the walk works with a repository of either format.
git init -q --bare --object-format=sha256 "$TMP/tap.git"
TAP="$TMP/tap"
mkdir -p "$TAP/Formula" && echo "formula of 1.2.2" > "$TAP/Formula/wealthdb.rb"
git -C "$TAP" init -q --object-format=sha256 && git -C "$TAP" add -A && git -C "$TAP" commit -q -m one &&
    git -C "$TAP" remote add origin "$TMP/tap.git" && git -C "$TAP" push -q origin main

# The package the stand-in release-deb.sh builds: a Debian package of
# wealthdb 1.2.3, small, that apt.py reads as a release's.
python3 -I - "$TMP/package.deb" <<'PY'
import gzip, io, sys, tarfile
def tar(files):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return gzip.compress(b.getvalue(), mtime=0)
def member(name, data):
    head = f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}`\n".encode()
    return head + data + (b"\n" if len(data) % 2 else b"")
control = (b"Package: wealthdb\nVersion: 1.2.3\nArchitecture: amd64\n"
           b"Maintainer: Example <hello@example.invalid>\nDescription: the package of the test\n")
open(sys.argv[1], "wb").write(b"!<arch>\n" + member("debian-binary", b"2.0\n")
                              + member("control.tar.gz", tar({"./control": control})) + member("data.tar.gz", tar({})))
PY

mkdir -p "$TMP/notes" "$TMP/api"
printf 'The notes of v1.2.3.\n' > "$TMP/notes/v1.2.3.md"
APT="$TMP/apt"
# Most of the walk is tested with no bottle; "the bottle:" below has one.
printf 'RELEASE_NOTES=%s\nRELEASE_OUT=%s\nRELEASE_TAP=%s\nRELEASE_APT=%s\nRELEASE_BOTTLE=no\n' \
    "$TMP/notes" "$TMP/out" "$TAP" "$APT" > "$TMP/release.cfg"
grep -v RELEASE_BOTTLE "$TMP/release.cfg" > "$TMP/bottle.cfg"
sum_of() { printf '%s' "$1" | { sha256sum 2>/dev/null || shasum -a 256; } | cut -d' ' -f1; }
export STUB_DEB="$TMP/package.deb" STUB_LOCK="$(sum_of 'a lock')" STUB_CALLS="$TMP/calls"
STUB_PACKAGE="$({ sha256sum "$STUB_DEB" 2>/dev/null || shasum -a 256 "$STUB_DEB"; } | cut -d' ' -f1)"
export STUB_PACKAGE
export WEALTHDB_RELEASE_CFG="$TMP/release.cfg" WEALTHDB_RELEASE_POLL_S=0
: > "$STUB_CALLS"

# The API: release-check's runs from runs.json, a run's jobs from
# jobs-ID.json, a release from release-TAG.json, main from main.json, a
# job's log by a redirect to /blob/ID, which is log-ID.txt, an asset's
# download /download/NAME from download-NAME, and the apt site's
# /apt/PATH from apt/PATH; else 404. A request to start the check or to
# run failed jobs again does what the test wrote as FILE.next: each
# becomes FILE. With a file "refuse" it is refused with HTTP 403 and that
# file's words as GitHub's message. With a file FILE.cut beside FILE, the
# answer states a length longer than FILE, as one cut off does. Every
# request is noted in "requests", with its token.
python3 -I - "$TMP/api" > "$TMP/port" <<'PY' &
import http.server, json, os, re, socketserver, sys
api = sys.argv[1]
R = "/repos/smartpointer-com/wealthdb"
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def note(self, body=b""):
        with open(os.path.join(api, "requests"), "a") as f:
            f.write(f"{self.command} {self.path.split('?')[0]} auth={self.headers.get('Authorization', '-')} {body.decode()}\n")
    def do_GET(self):
        path = self.path.split("?")[0]
        self.note()
        name = ""
        if path == R + "/actions/workflows/release-check.yml/runs":
            name = "runs.json"
        elif path == R + "/branches/main":
            name = "main.json"
        elif m := re.fullmatch(R + r"/actions/runs/(\d+)/jobs", path):
            name = f"jobs-{m.group(1)}.json"
        elif m := re.fullmatch(R + r"/releases/tags/(v[0-9.]+)", path):
            name = f"release-{m.group(1)}.json"
        elif m := re.fullmatch(R + r"/actions/jobs/(\d+)/logs", path):
            self.send_response(302)
            self.send_header("Location", f"/blob/{m.group(1)}")
            self.end_headers()
            return
        elif m := re.fullmatch(r"/blob/(\d+)", path):
            name = f"log-{m.group(1)}.txt"
        elif m := re.fullmatch(r"/download/([A-Za-z0-9._-]+)", path):
            name = f"download-{m.group(1)}"
        elif path.startswith("/apt/dists/"):
            name = path[1:]
        f = os.path.join(api, name)
        if not name or not os.path.exists(f):
            self.send_error(404)
            return
        body = open(f, "rb").read()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body) + (10 if os.path.exists(f + ".cut") else 0)))
        self.end_headers()
        self.wfile.write(body)
    def do_POST(self):
        self.note(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        if not re.fullmatch(R + r"/actions/(workflows/release-check.yml/dispatches|runs/\d+/rerun-failed-jobs)", self.path):
            self.send_error(404)
        elif os.path.exists(os.path.join(api, "refuse")):
            body = json.dumps({"message": open(os.path.join(api, "refuse")).read().strip()}).encode()
            self.send_response(403)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            for name in os.listdir(api):
                if name.endswith(".next"):
                    os.replace(os.path.join(api, name), os.path.join(api, name[:-5]))
            self.send_response(204)
            self.end_headers()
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
export WEALTHDB_APT_URL="$WEALTHDB_GITHUB_API/apt"

# The API lists every run of the check, newest first, whatever the
# query: run 7 on this commit, and a newer run 9 on another commit. Run
# 7 is completed unless a job runs.
runs() {  # runs JOB=STATE[:STEP]...: one run of the release check with these
    # jobs, of attempt $ATTEMPT (1); a failed job's STEP is the step that failed
    local status=completed
    case " $* " in *=running\ *) status=in_progress ;; esac
    printf '{"workflow_runs": [{"id": 9, "status": "completed", "head_sha": "%s", "html_url": "https://example.invalid/run/9"},
        {"id": 7, "run_attempt": %s, "status": "%s", "head_sha": "%s", "html_url": "https://example.invalid/run/7"}]}\n' \
        "$(printf '9%.0s' $(seq 40))" "${ATTEMPT:-1}" "$status" "$C" > "$TMP/api/runs.json"
    python3 -I - "$TMP/api/jobs-7.json" "$@" <<'PY'
import json, sys
jobs = []
for n, a in enumerate(sys.argv[2:], 1):
    name, state = a.rsplit("=", 1)
    state, _, step = state.partition(":")
    steps = [{"name": "Set up job", "conclusion": "success"}]
    if step:
        steps.append({"name": step, "conclusion": "failure"})
    jobs.append({"id": n, "name": name, "status": "in_progress" if state == "running" else "completed",
                 "conclusion": {"running": None}.get(state, state), "steps": steps})
json.dump({"jobs": jobs}, open(sys.argv[1], "w"))
PY
}
passed() { runs version=success native=success native-macos=success "images (amd64, ubuntu-24.04)=success" \
    "images (arm64, ubuntu-24.04-arm)=success" images-index=success deb=success; }
published() {  # published DEB_SUM [NOTES [DEB_ASSET_JSON]]: the release, its .deb of that sum
    python3 -I - "$TMP/api/release-v1.2.3.json" "$1" "$STUB_LOCK" "${2:-The notes of v1.2.3.}" "${3:-}" <<'PY'
import json, sys
deb = json.loads(sys.argv[5]) if sys.argv[5] else {"name": "wealthdb_1.2.3_amd64.deb", "digest": "sha256:" + sys.argv[2]}
json.dump({"draft": False, "body": sys.argv[4] + "\r\n", "assets": [
    deb, {"name": "images.lock", "digest": "sha256:" + sys.argv[3]}]}, open(sys.argv[1], "w"))
PY
}
walk() { (cd "$TMP" && "$T/shared/release/release.sh" "$@" 2>&1); }
# waiting NEEDLE CHANGE ARG...: a walk with ARGs under --wait, its output
# in $out and its status in $rc. CHANGE runs once the walk has printed
# NEEDLE, or has ended, so no check depends on a clock.
waiting() {
    local needle="$1" change="$2" log="$TMP/waiting.out" pid; shift 2
    rm -f "$log.end"; : > "$log"
    (until grep -qF -- "$needle" "$log" || [ -e "$log.end" ]; do sleep 0.05; done; eval "$change") &
    pid=$!
    WEALTHDB_RELEASE_POLL_S=0.2 walk "$@" --wait </dev/null > "$log"; rc=$?
    touch "$log.end"; wait "$pid"
    out="$(cat "$log")"
}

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
lacks "...which is the newest run of this commit, not of another" "run/9" "$out"
runs native=success "images (amd64, ubuntu-24.04)=running"
out="$(walk 1.2.3 </dev/null)"
has "a run that goes on stops the walk without --wait" "It is running: https://example.invalid/run/7" "$out"
# A run GitHub lists before its jobs is running, not one without the
# version.
printf '{"workflow_runs": [{"id": 7, "status": "queued", "head_sha": "%s", "html_url": "https://example.invalid/run/7"}]}\n' \
    "$C" > "$TMP/api/runs.json"
printf '{"jobs": []}\n' > "$TMP/api/jobs-7.json"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && has "a run queued, no job listed yet: it is running" "It is running: https://example.invalid/run/7" "$out" ||
    bad "exit $rc: $out"
lacks "...not one without the version" "without the version" "$out"
runs native=failure "images (amd64, ubuntu-24.04)=running"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && has "a job failed beside one that runs: the run is running" \
    "It is running (failed so far: native): https://example.invalid/run/7" "$out" || bad "exit $rc: $out"
# With --wait the walk asks again until the run ends; it then goes on.
runs native=success "images (amd64, ubuntu-24.04)=running"
STUB_PRIVATE=alpha waiting "running; asking again" passed 1.2.3
has "--wait asks again while the run goes on" "running; asking again in 0.2 s" "$out"
has "...and goes on once it passed" "done: passed: https://example.invalid/run/7" "$out"
# An API that cannot be read fails a walk, but a --wait asks again.
mv "$TMP/api/runs.json" "$TMP/api/runs.later"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "an API that cannot be read fails the walk" "GitHub's API could not be read" "$out" ||
    bad "an unread API exits $rc: $out"
STUB_PRIVATE=alpha waiting "GitHub's API could not be read; asking again" \
    'mv "$TMP/api/runs.later" "$TMP/api/runs.json"' 1.2.3
has "...and a --wait asks again" "GitHub's API could not be read; asking again in 0.2 s" "$out"
has "...going on once it answers" "done: passed: https://example.invalid/run/7" "$out"
# An answer cut off is an API that could not be read, status 4.
touch "$TMP/api/runs.json.cut"
out="$(python3 -I "$T/shared/release/github.py" check "$C" 2>&1)"; rc=$?
[ "$rc" = 4 ] && ok "an answer cut off: github.py check exits 4" || bad "exit $rc: $out"
lacks "...with no traceback" "Traceback" "$out"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "...which the walk takes for an API that could not be read" "GitHub's API could not be read" "$out" ||
    bad "exit $rc: $out"
rm "$TMP/api/runs.json.cut"
runs native=success "images (amd64, ubuntu-24.04)=skipped" deb=success
out="$(walk 1.2.3 </dev/null)"
has "a run without the version is started again" "It ran without the version 1.2.3" "$out"
passed
out="$(STUB_CI_RC=1 walk 1.2.3 </dev/null)"
has "...and so is one whose package is of another version" "It ran without the version 1.2.3" "$out"
has "...saying what ci-sums.py found" "ci-sums.py: the reason of the test" "$out"
out="$(STUB_CI_RC=4 walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "sums that cannot be read fail the walk" "GitHub's API could not be read" "$out" ||
    bad "exit $rc: $out"
lacks "...and start no check" "without the version" "$out"
# A token the environment names, and the config does not, is not used.
printf 't0ken-of-the-test\n' > "$TMP/token" && chmod 600 "$TMP/token"
: > "$TMP/api/requests"
out="$(STUB_PRIVATE=alpha WEALTHDB_GITHUB_TOKEN_FILE="$TMP/token" walk 1.2.3 </dev/null)"
[ -s "$TMP/api/requests" ] && [ -z "$(grep -v 'auth=- ' "$TMP/api/requests")" ] &&
    ok "a token file of the environment is not sent" || bad "the requests: $(cat "$TMP/api/requests")"

echo "with a token:"
{ cat "$TMP/release.cfg"; printf 'RELEASE_TOKEN=%s\n' "$TMP/token"; } > "$TMP/token.cfg"
twalk() { WEALTHDB_RELEASE_CFG="$TMP/token.cfg" WEALTHDB_GITHUB_LISTED_S=0 walk "$@"; }
requests() { grep -E "^$1 " "$TMP/api/requests" 2>/dev/null; }
next_run8() {  # what a start brings: run 8, queued, its jobs not listed yet
    printf '{"workflow_runs": [{"id": 8, "status": "queued", "head_sha": "%s", "html_url": "https://example.invalid/run/8"}]}\n' "$C" > "$TMP/api/runs.json.next"
    printf '{"jobs": []}\n' > "$TMP/api/jobs-8.json"
}
printf '{"workflow_runs": []}\n' > "$TMP/api/runs.json"
printf '{"commit": {"sha": "%s"}}\n' "$C" > "$TMP/api/main.json"
: > "$TMP/api/requests"
out="$(twalk 1.2.3 <<<"n")"; rc=$?
[ "$rc" = 0 ] && ok "no run yet: the walk offers to start it, and a no stops it" || bad "exit $rc: $out"
has "...asking first" "Start the release check of v1.2.3 on GitHub? [y/N]" "$out"
has "...and saying so" "The release check is not started." "$out"
[ -z "$(requests POST)" ] && ok "...with nothing started" || bad "a no started: $(requests POST)"
next_run8
out="$(twalk 1.2.3 <<<"y")"; rc=$?
[ "$rc" = 0 ] && ok "a yes starts it" || bad "exit $rc: $out"
has "...on main, with the version" \
    'POST /repos/smartpointer-com/wealthdb/actions/workflows/release-check.yml/dispatches auth=Bearer t0ken-of-the-test {"ref": "main", "inputs": {"version": "1.2.3"}}' \
    "$(requests POST)"
has "...naming the run GitHub lists for it" "started: https://example.invalid/run/8" "$out"
has "...which the walk then finds running" "It is running: https://example.invalid/run/8" "$out"
lacks "...and the token is in no output" "t0ken" "$out"
[ -z "$(grep -v 'auth=Bearer t0ken-of-the-test' "$TMP/api/requests")" ] &&
    ok "every read is sent with the token too" || bad "a request without it: $(cat "$TMP/api/requests")"
# The check runs on main as GitHub has it: a main that moved on starts none.
printf '{"workflow_runs": []}\n' > "$TMP/api/runs.json"
printf '{"commit": {"sha": "%s"}}\n' "$(printf '0%.0s' $(seq 40))" > "$TMP/api/main.json"
: > "$TMP/api/requests"
out="$(twalk 1.2.3 <<<"y")"; rc=$?
[ "$rc" = 1 ] && has "a main that moved on starts none" "main on GitHub is 00000000" "$out" || bad "exit $rc: $out"
[ -z "$(requests POST)" ] && ok "...and nothing is asked of GitHub" || bad "started: $(requests POST)"
printf '{"commit": {"sha": "%s"}}\n' "$C" > "$TMP/api/main.json"
echo "Resource not accessible by personal access token" > "$TMP/api/refuse"
out="$(twalk 1.2.3 <<<"y")"; rc=$?
[ "$rc" = 1 ] && has "a token GitHub refuses fails the walk" \
    "GitHub refuses the token (HTTP 403: Resource not accessible by personal access token)" "$out" ||
    bad "exit $rc: $out"
has "...saying what it needs" '"Actions: read and write"' "$out"
echo "API rate limit exceeded for the test." > "$TMP/api/refuse"
out="$(twalk 1.2.3 <<<"y")"; rc=$?
[ "$rc" = 1 ] && has "another 403 fails the walk with GitHub's words" \
    "HTTP Error 403: Forbidden: API rate limit exceeded for the test." "$out" || bad "exit $rc: $out"
lacks "...not as the token's" "refuses the token" "$out"
rm "$TMP/api/refuse"
# The token goes to GitHub's API, or a loopback one, alone.
: > "$TMP/api/requests"
out="$(WEALTHDB_GITHUB_TOKEN_FILE="$TMP/token" WEALTHDB_GITHUB_API=https://api.example.invalid \
    python3 -I "$T/shared/release/github.py" check "$C" 2>&1)"; rc=$?
[ "$rc" = 5 ] && has "github.py sends the token to no other API" "the token goes to https://api.github.com alone" "$out" ||
    bad "exit $rc: $out"
# A job that failed while others run: no log, and no offer to run it
# again, which GitHub refuses before the run is completed.
runs native=failure "images (amd64, ubuntu-24.04)=running"
out="$(twalk 1.2.3 <<<"y")"; rc=$?
[ "$rc" = 0 ] && has "a job failed beside one that runs: the walk stops" \
    "It is running (failed so far: native): https://example.invalid/run/7" "$out" || bad "exit $rc: $out"
lacks "...offering no run again" "Run the failed jobs again?" "$out"
[ -z "$(requests POST)" ] && ok "...and asking none of GitHub" || bad "it asked: $(requests POST)"
# A failed job: its log is saved, and what it says went wrong prints:
# each line with FAIL, and the lines that end at its first error. The
# log lies in storage, where the token does not go.
runs native=success deb=failure images-index=skipped
{
    printf '2026-01-02T03:04:05.0000001Z %s\n' '  ok   a case that passed' '  FAIL a case that did not'
    for n in $(seq 12); do printf '2026-01-02T03:04:06.0000001Z a line of the build, %s\n' "$n"; done
    printf '2026-01-02T03:04:07.0000001Z %s\n' 'Error response from daemon: EOF' \
        '##[error]Process completed with exit code 1.' 'Post job cleanup.'
} > "$TMP/api/log-2.txt"
: > "$TMP/api/requests"
out="$(twalk 1.2.3 <<<"n")"; rc=$?
[ "$rc" = 1 ] && ok "a failed job still fails the walk on a no" || bad "exit $rc: $out"
has "...naming it and the run" "failed (deb): https://example.invalid/run/7" "$out"
has "...and where its log is" "deb: $TMP/out/v1.2.3/release-check/deb.log" "$out"
has "...with the case that failed" "  FAIL a case that did not" "$out"
lacks "...not one that passed" "a case that passed" "$out"
has "...the lines before its first error" "Error response from daemon: EOF" "$out"
has "...ten with it, at most" "a line of the build, 5" "$out"
lacks "...so none further up" "a line of the build, 4" "$out"
has "...and the error" "##[error]Process completed with exit code 1." "$out"
lacks "...and none after it" "Post job cleanup" "$out"
lacks "...nor a time stamp" "2026-01-02T" "$out"
cmp -s "$TMP/api/log-2.txt" "$TMP/out/v1.2.3/release-check/deb.log" && ok "the whole log is saved" || bad "the saved log differs"
has "the API is asked for the log with the token" \
    "GET /repos/smartpointer-com/wealthdb/actions/jobs/2/logs auth=Bearer t0ken-of-the-test" "$(requests GET)"
has "...and the storage it redirects to without" "GET /blob/2 auth=- " "$(requests GET)"
has "the walk offers to run the failed jobs again" "Run the failed jobs again? [y/N]" "$out"
[ -z "$(requests POST)" ] && ok "...and a no runs none" || bad "a no ran: $(requests POST)"
printf '{"workflow_runs": [{"id": 7, "run_attempt": 2, "status": "queued", "head_sha": "%s", "html_url": "https://example.invalid/run/7"}]}\n' "$C" > "$TMP/api/runs.json.next"
printf '{"jobs": [{"id": 5, "name": "deb", "status": "in_progress", "conclusion": null}]}\n' > "$TMP/api/jobs-7.json.next"
out="$(twalk 1.2.3 <<<"y")"; rc=$?
[ "$rc" = 0 ] && ok "a yes runs them again" || bad "exit $rc: $out"
has "...of that run" \
    "POST /repos/smartpointer-com/wealthdb/actions/runs/7/rerun-failed-jobs auth=Bearer t0ken-of-the-test" "$(requests POST)"
has "...and the walk finds the new attempt running" "It is running: https://example.invalid/run/7" "$out"
# Under --wait, failed jobs of a first attempt that each failed outside
# their tests run again by themselves, once; one that failed in a test
# is asked about.
: > "$TMP/api/log-2.txt"
waitwalk() { WEALTHDB_RELEASE_CFG="$TMP/token.cfg" WEALTHDB_GITHUB_LISTED_S=0 walk 1.2.3 --wait </dev/null; }
again() {  # again JOB=STATE[:STEP]...: what a re-run of run 7 brings, attempt 2
    printf '{"workflow_runs": [{"id": 7, "run_attempt": 2, "status": "completed", "head_sha": "%s", "html_url": "https://example.invalid/run/7"}]}\n' "$C" > "$TMP/api/runs.json.next"
    python3 -I - "$TMP/api/jobs-7.json.next" "$@" <<'PY'
import json, sys
jobs = [{"id": n, "name": a.split("=")[0], "status": "completed", "conclusion": "failure",
         "steps": [{"name": a.split(":")[1], "conclusion": "failure"}]} for n, a in enumerate(sys.argv[2:], 1)]
json.dump({"jobs": jobs}, open(sys.argv[1], "w"))
PY
}
runs native=success "deb=failure:Build" "images (arm64, ubuntu-24.04-arm)=failure"
again "deb=failure:Test"
: > "$TMP/api/requests"
out="$(waitwalk)"; rc=$?
has "--wait runs jobs that failed outside their tests again by itself" \
    "each failed outside its tests: running them again, once" "$out"
[ "$(requests POST | grep -c rerun-failed-jobs)" = 1 ] && ok "...once" || bad "re-runs: $(requests POST)"
[ "$rc" = 1 ] && has "...and asks about a job that then fails in a test" "Run the failed jobs again? [y/N]" "$out" ||
    bad "exit $rc: $out"
runs native=success "deb=failure:Install on each Ubuntu release"
: > "$TMP/api/requests"
out="$(waitwalk)"; rc=$?
[ "$rc" = 1 ] && has "a job that failed in a test is asked about under --wait too" "Run the failed jobs again? [y/N]" "$out" ||
    bad "exit $rc: $out"
lacks "...and not run again by itself" "running them again, once" "$out"
ATTEMPT=2 runs native=success "deb=failure:Build"
out="$(waitwalk)"; rc=$?
[ "$rc" = 1 ] && lacks "a second attempt is not run again by itself" "running them again, once" "$out" ||
    bad "exit $rc: $out"
runs native=success "deb=failure:Build" "images (arm64, ubuntu-24.04-arm)=failure:Test"
: > "$TMP/api/requests"
out="$(waitwalk)"; rc=$?
[ "$rc" = 1 ] && has "one job failed outside its tests, one in them: the walk asks about both" \
    "Run the failed jobs again? [y/N]" "$out" || bad "exit $rc: $out"
lacks "...and runs none again by itself" "running them again, once" "$out"
[ -z "$(requests POST)" ] && ok "...nor asks GitHub to" || bad "it asked: $(requests POST)"
runs native=success "deb=failure:Build"
out="$(twalk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && lacks "without --wait nothing runs again by itself" "running them again, once" "$out" ||
    bad "exit $rc: $out"
rm -f "$TMP/api/runs.json.next" "$TMP/api/jobs-7.json.next"
echo "outside_tests:"
outside_cases() {
python3 -I - "$ROOT/shared/release/github.py" "$ROOT/.github/workflows/release-check.yml" <<'PY'
import importlib.util, re, sys
spec = importlib.util.spec_from_file_location("gh", sys.argv[1])
gh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gh)
def job(*steps, conclusion="failure"):
    return {"conclusion": conclusion, "steps": [{"name": n, "conclusion": c} for n, c in steps]}
cases = [
    ("a job no runner took", job(), True),
    ("a failed checkout", job(("Set up job", "success"), ("Run actions/checkout@v7", "failure")), True),
    ("a build that failed", job(("Set up job", "success"), ("Build", "failure")), True),
    ("a failed test", job(("Build", "success"), ("Test", "failure")), False),
    ("a test that ran out of time", job(("Build", "success"), ("Go tests", "cancelled")), False),
    ("a job a person canceled", job(("Build", "cancelled"), conclusion="cancelled"), False),
]
for what, j, want in cases:
    print("OK" if gh.outside_tests(j) == want else "BAD", what, "is" if want else "is not", "outside the tests")
names = set(re.findall(r"^\s+- name: (.+)$", open(sys.argv[2]).read(), re.M))
gone = sorted(gh.SETUP_STEPS - names)
print("OK" if not gone else "BAD", "every setup step names a step of release-check.yml" + (f": not {gone}" if gone else ""))
PY
}
while read -r word rest; do
    case "$word" in OK) ok "$rest" ;; *) bad "$word $rest" ;; esac
done < <(outside_cases 2>&1)
# A run without the version: the walk offers to start one with it.
runs native=success "images (amd64, ubuntu-24.04)=skipped" deb=success
next_run8
out="$(twalk 1.2.3 <<<"y")"
has "a run without the version: the walk says so" "It ran without the version 1.2.3: https://example.invalid/run/7" "$out"
has "...and starts one with it on a yes" "started: https://example.invalid/run/8" "$out"
# A token file that others can read is not used.
chmod 644 "$TMP/token"
out="$(twalk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a token file that others can read is refused" "can be read by others: chmod 600 it" "$out" ||
    bad "exit $rc: $out"
chmod 600 "$TMP/token"
# A token file of more than one line, or an empty one, is refused, and
# the token is in no output: GitHub's client would quote it.
printf 't0ken-of-the-test\nanother line\n' > "$TMP/token-lines"
: > "$TMP/token-empty"
chmod 600 "$TMP/token-lines" "$TMP/token-empty"
for f in token-lines token-empty; do
    sed "s|^RELEASE_TOKEN=.*|RELEASE_TOKEN=$TMP/$f|" "$TMP/token.cfg" > "$TMP/$f.cfg"
    : > "$TMP/api/requests"
    out="$(WEALTHDB_RELEASE_CFG="$TMP/$f.cfg" WEALTHDB_GITHUB_LISTED_S=0 walk 1.2.3 </dev/null)"; rc=$?
    [ "$rc" = 1 ] && has "the token file $f is refused" "$TMP/$f must hold the token alone, on one line" "$out" ||
        bad "exit $rc: $out"
    lacks "...and the token is in no output" "t0ken" "$out"
    [ ! -s "$TMP/api/requests" ] && ok "...and nothing is sent" || bad "sent: $(cat "$TMP/api/requests")"
done
out="$(cd "$TMP" && python3 -I "$T/shared/release/github.py" start "$C" 1.2.3 2>&1)"; rc=$?
[ "$rc" = 5 ] && has "without a token github.py starts nothing" "this needs a token" "$out" || bad "exit $rc: $out"
out="$(cd "$TMP" && python3 -I "$T/shared/release/github.py" start "$C" 1.2 2>&1)"; rc=$?
[ "$rc" = 2 ] && has "...nor with a version of two parts, a usage error" "'1.2' is no version such as 1.2.3" "$out" ||
    bad "exit $rc: $out"
rm -f "$TMP/api/jobs-8.json"
passed

echo "the images:"
: > "$STUB_CALLS"
out="$(GHCR_TOKEN=s3cret-of-the-test STUB_PRIVATE=beta walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && ok "an image not public stops the walk" || bad "exit $rc: $out"
has "...with the settings of each such image" \
    "https://github.com/orgs/smartpointer-com/packages/container/wealthdb-beta/settings" "$out"
has "...and the reason lock.py gives" "lock.py: o/wealthdb-beta: the reason of the test" "$out"
lacks "...and of no other" "wealthdb-alpha/settings" "$out"
lacks "...before any tag" "Signing v1.2.3" "$out"
lacks "each image is read without the GHCR_TOKEN of the environment" "GHCR_TOKEN" "$(cat "$STUB_CALLS")"

echo "the Go, before the tag:"
bwalk() { WEALTHDB_RELEASE_CFG="$TMP/bottle.cfg" walk "$@"; }
: > "$STUB_CALLS"
out="$(STUB_GO_RC=1 bwalk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a Go that Homebrew does not build with fails the walk" "no bottle could be built of v1.2.3" "$out" ||
    bad "exit $rc: $out"
has "...with bottle.sh's own words" "bottle.sh: the Go of the test" "$out"
has "...asked for the commit to be tagged" "bottle --go $C" "$(cat "$STUB_CALLS")"
lacks "...before any tag" "Signing v1.2.3" "$out"
git -C "$T" rev-parse -q --verify refs/tags/v1.2.3 >/dev/null && bad "a tag was made" || ok "...and none is made"
out="$(STUB_GO_RC=3 bwalk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && has "no guest stops the walk before the tag too" "The bottle is built in a macOS guest, and none is there" "$out" ||
    bad "exit $rc: $out"

echo "the tag, the package and the push:"
: > "$STUB_CALLS"
out="$(walk 1.2.3 <<<"n")"; rc=$?
lacks "with RELEASE_BOTTLE=no no Go is asked for" "bottle --go" "$(cat "$STUB_CALLS")"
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
has "...with the files to upload" "upload each file on the same page" "$out"
has "...each named" "      $TMP/out/v1.2.3/images.lock" "$out"
has "...and the files before the publish" "wait until the page lists each of the 2 files with its size" "$out"
has "with RELEASE_BOTTLE=no there is no bottle" "none (RELEASE_BOTTLE=no): Homebrew builds v1.2.3 from source" "$out"
lacks "...and none is built" "bottle 1.2.3" "$(cat "$STUB_CALLS")"

echo "the bottle:"
B="$TMP/out/v1.2.3/wealthdb-1.2.3.arm64_test.bottle.tar.gz"
: > "$STUB_CALLS"
out="$(STUB_BOTTLE_RC=3 bwalk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && has "no guest to build in stops the walk" "The bottle is built in a macOS guest, and none is there" "$out" ||
    bad "exit $rc: $out"
has "...with bottle.sh's own words" "bottle.sh: the reason of the test" "$out"
has "...and the way to release without one" "Or set RELEASE_BOTTLE=no in $TMP/bottle.cfg" "$out"
lacks "...before the release" "Publish it" "$out"
out="$(STUB_BOTTLE_RC=1 bwalk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a bottle that fails fails the walk" "the bottle failed" "$out" || bad "exit $rc: $out"
: > "$STUB_CALLS"
out="$(bwalk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && [ -f "$B" ] && ok "the bottle is built once the tag is pushed" || bad "exit $rc: $out"
has "...from the release's formula without a bottle, and its lock" \
    "bottle 1.2.3 lock=$TMP/out/v1.2.3/images.lock out=$TMP/out/v1.2.3 formula=formula of 1.2.3" "$(cat "$STUB_CALLS")"
has "...which takes the lock that was built, and downloads the archive" \
    "release-formula 1.2.3  $TMP/out/v1.2.3/images.lock" "$(cat "$STUB_CALLS")"
has "the release then takes three files" "      $B" "$out"
has "...each to be listed before the publish" "wait until the page lists each of the 3 files with its size" "$out"
cp "$B" "$TMP/out/v1.2.3/wealthdb-1.2.3.arm64_other.bottle.tar.gz"
: > "$STUB_CALLS"
out="$(bwalk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "two bottles of the release fail the walk" "holds 2 bottles of v1.2.3" "$out" || bad "exit $rc: $out"
lacks "...which builds none again" "bottle 1.2.3" "$(cat "$STUB_CALLS")"
rm "$TMP/out/v1.2.3/wealthdb-1.2.3.arm64_other.bottle.tar.gz"
: > "$STUB_CALLS"
published "$STUB_PACKAGE"
out="$(bwalk 1.2.3 </dev/null)"; rc=$?
lacks "a bottle that is there is not built again" "bottle 1.2.3" "$(cat "$STUB_CALLS")"
[ "$rc" = 1 ] && has "a release without the bottle fails the walk" \
    "wealthdb-1.2.3.arm64_test.bottle.tar.gz is not on the release" "$out" || bad "exit $rc: $out"
python3 -I - "$TMP/api/release-v1.2.3.json" "$STUB_PACKAGE" "$STUB_LOCK" "$(sum_of 'a bottle')" <<'PY'
import json, sys
names = ("wealthdb_1.2.3_amd64.deb", "images.lock", "wealthdb-1.2.3.arm64_test.bottle.tar.gz")
json.dump({"draft": False, "body": "The notes of v1.2.3.", "assets": [
    {"name": n, "digest": "sha256:" + d} for n, d in zip(names, sys.argv[2:])]}, open(sys.argv[1], "w"))
PY
: > "$STUB_CALLS"
out="$(bwalk 1.2.3 <<<"n")"; rc=$?
[ "$rc" = 0 ] && has "a release with the bottle: the walk goes on" "published with the notes and its 3 files" "$out" ||
    bad "exit $rc: $out"
has "the formula names the bottle, and downloads the archive and the lock" "release-formula 1.2.3   $B" "$(cat "$STUB_CALLS")"
# The tap as it was, and no release, for the walk without a bottle below.
git -C "$TAP" reset -q --hard origin/main
rm -f "$TMP/api/release-v1.2.3.json"

echo "the release:"
published "$(sum_of 'another package')"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && ok "a release with another file fails the walk" || bad "exit $rc: $out"
has "...naming the file" "wealthdb_1.2.3_amd64.deb on the release is not the file" "$out"
has "...and what replaces it" "the next version replaces the release" "$out"
python3 -I - "$TMP/api/release-v1.2.3.json" <<'PY'
import json, sys
json.dump({"draft": False, "body": "The notes of v1.2.3.", "assets": []}, open(sys.argv[1], "w"))
PY
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && ok "a release with no files fails the walk" || bad "exit $rc: $out"
has "...naming the package" "wealthdb_1.2.3_amd64.deb is not on the release" "$out"
has "...and the lock" "images.lock is not on the release" "$out"
published "$STUB_PACKAGE" "Other notes."
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a release with other notes fails the walk" "the notes are not those of $TMP/notes/v1.2.3.md" "$out" ||
    bad "exit $rc: $out"
# A release older than GitHub's digests: each file is downloaded, without
# the token, and its own sum compared.
printf 'another package' > "$TMP/api/download-wealthdb_1.2.3_amd64.deb"
published "$STUB_PACKAGE" "" \
    "{\"name\": \"wealthdb_1.2.3_amd64.deb\", \"browser_download_url\": \"$WEALTHDB_GITHUB_API/download/wealthdb_1.2.3_amd64.deb\"}"
: > "$TMP/api/requests"
out="$(twalk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "an asset with no digest is downloaded and held to the file" \
    "wealthdb_1.2.3_amd64.deb on the release is not the file" "$out" || bad "exit $rc: $out"
has "...the download without the token" "GET /download/wealthdb_1.2.3_amd64.deb auth=- " "$(requests GET)"
# A download cut off is an API that could not be read, not a file that
# differs, which no next run can mend.
head -c 100 "$STUB_DEB" > "$TMP/api/download-wealthdb_1.2.3_amd64.deb"
touch "$TMP/api/download-wealthdb_1.2.3_amd64.deb.cut"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a download cut off reads as an API that could not be read" "GitHub's API could not be read" "$out" ||
    bad "exit $rc: $out"
lacks "...not as a file that differs" "is not the file" "$out"
rm "$TMP/api/download-wealthdb_1.2.3_amd64.deb.cut"
published "$STUB_PACKAGE" "" '{"browser_download_url": "https://example.invalid/no-name"}'
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "an asset with no name fails the walk" "GitHub's API could not be read" "$out" ||
    bad "exit $rc: $out"
lacks "...not as a release to publish" "Publish it" "$out"
published "$STUB_PACKAGE"
out="$(STUB_SIGN_RC=1 walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a tap's commit that cannot be signed fails the walk" \
    "the tap's commit could not be signed" "$out" || bad "exit $rc: $out"
[ -z "$(git -C "$TAP" status --porcelain)" ] && ok "...and leaves the tap as it was" ||
    bad "the tap holds: $(git -C "$TAP" status --porcelain)"
out="$(walk 1.2.3 <<<"y")"
has "a release with the notes and both files: the walk goes on" "published with the notes and its 2 files" "$out"
has "...with no bottle for the formula" "release-formula 1.2.3" "$(tail -n 1 "$STUB_CALLS")"
lacks "...so none is named" "bottle.tar.gz" "$(tail -n 1 "$STUB_CALLS")"
[ "$(cat "$TAP/Formula/wealthdb.rb")" = "formula of 1.2.3" ] && ok "the tap gets the release's formula" ||
    bad "the tap's formula: $(cat "$TAP/Formula/wealthdb.rb")"
git -C "$TAP" cat-file commit HEAD | grep -q 'BEGIN SSH SIGNATURE' && ok "...in a signed commit" || bad "the tap's commit is not signed"
[ "$(git -C "$TAP" log -1 --format=%s)" = "wealthdb 1.2.3: the formula of the release" ] &&
    ok "...named as the tap's commits are" || bad "the tap's commit: $(git -C "$TAP" log -1 --format=%s)"
[ "$(git -C "$TAP" rev-parse HEAD)" = "$(git --git-dir="$TMP/tap.git" rev-parse main)" ] &&
    ok "...pushed on a yes" || bad "the tap's commit is not pushed"

echo "the tap:"
mkdir -p "$TMP/notap"
sed "s|^RELEASE_TAP=.*|RELEASE_TAP=$TMP/notap|" "$TMP/release.cfg" > "$TMP/notap.cfg"
out="$(WEALTHDB_RELEASE_CFG="$TMP/notap.cfg" walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a tap without the formula fails the walk" "holds no Formula/wealthdb.rb" "$out" ||
    bad "exit $rc: $out"
echo "an edit" >> "$TAP/Formula/wealthdb.rb"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a tap with changes fails the walk" "the tap has changes" "$out" || bad "exit $rc: $out"
git -C "$TAP" checkout -q -- Formula/wealthdb.rb
git -C "$TAP" reset -q --hard HEAD~1
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a tap behind its main fails the walk" "the tap is not at main as GitHub has it" "$out" ||
    bad "exit $rc: $out"
git -C "$TAP" reset -q --hard origin/main
# The tap holds the formula of a newer release: the walk of an older
# one keeps it.
printf '  url "https://github.com/smartpointer-com/wealthdb/archive/refs/tags/v1.2.40.tar.gz"\n' > "$TAP/Formula/wealthdb.rb"
git -C "$TAP" commit -q -a -m "wealthdb 1.2.40: the formula of the release" && git -C "$TAP" push -q origin main
newer="$(git -C "$TAP" rev-parse HEAD)"
: > "$STUB_CALLS"
out="$(walk 1.2.3 <<<"y")"
has "a tap with a newer release's formula keeps it" "the tap has a newer formula, v1.2.40" "$out"
[ "$(git -C "$TAP" rev-parse HEAD)" = "$newer" ] && [ "$(git --git-dir="$TMP/tap.git" rev-parse main)" = "$newer" ] &&
    ok "...with no commit, and no push" || bad "the tap moved: $(git -C "$TAP" log -2 --format=%s)"
lacks "...and no formula of this one" "release-formula" "$(cat "$STUB_CALLS")"
git -C "$TAP" reset -q --hard HEAD~1 && git -C "$TAP" push -q -f origin main

echo "the tag on GitHub:"
pushed="$(git -C "$T" rev-parse refs/tags/v1.2.3)"
git -C "$T" tag -d v1.2.3 >/dev/null && git -C "$T" tag -a -m "another v1.2.3" v1.2.3 "$C"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a tag on GitHub that is not this one fails the walk" \
    "GitHub's v1.2.3 is another tag object than this checkout's" "$out" || bad "exit $rc: $out"
git -C "$T" update-ref refs/tags/v1.2.3 "$pushed"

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
refused "a version of two parts" "'1.3' is no version such as 1.2.3" 2 1.3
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
has "no config" "it names RELEASE_NOTES, RELEASE_OUT, RELEASE_TAP and RELEASE_APT" "$out"
printf 'RELEASE_NOTES=%s\n' "$TMP/notes" > "$TMP/half.cfg"
out="$(WEALTHDB_RELEASE_CFG="$TMP/half.cfg" walk 1.2.4 </dev/null)"
has "a config without a folder" "sets no RELEASE_OUT" "$out"

echo "the apt repository:"
if ! command -v gpg >/dev/null || ! command -v gpgv >/dev/null; then
    if [ -n "${CI:-}" ]; then
        bad "the cases of the apt repository need gpg and gpgv, which are missing here"
    else
        echo "  skipped: gpg or gpgv is missing here"
    fi
    echo
    summary "release walk tests"
    exit
fi
# The apt repository, with the public half of a throwaway key that gpg
# holds without a passphrase, as the forwarded agent holds the real one.
mkdir -m 700 "$GNUPGHOME"
gpg --batch -q --passphrase '' --quick-gen-key 'test <test@example.invalid>' ed25519 sign never ||
    { bad "a gpg key"; summary "release walk tests"; exit 1; }
git init -q --bare --object-format=sha256 "$TMP/apt.git"
mkdir -p "$APT" && gpg --batch --armor --export > "$APT/wealthdb.asc"
git -C "$APT" init -q --object-format=sha256 && git -C "$APT" add -A && git -C "$APT" commit -q -m one &&
    git -C "$APT" remote add origin "$TMP/apt.git" && git -C "$APT" push -q origin main
# The site serves what the apt repository holds, as Pages does once it
# has published a push.
site_serves_apt() { rm -rf "$TMP/api/apt"; ln -s "$APT" "$TMP/api/apt"; }
site_serves_apt
# tidy DESC: the apt checkout holds no change.
tidy() {
    local left
    left="$(git -C "$APT" status --porcelain)"
    [ -z "$left" ] && ok "$1" || bad "$1 (the checkout holds: $left)"
}
before="$(git -C "$APT" rev-parse HEAD)"
# A gpg whose signing fails, as it does after a canceled passphrase.
mkdir "$TMP/badgpg"
cat > "$TMP/badgpg/gpg" <<STUB
#!/bin/sh
case " \$* " in *" --clearsign "*) echo "gpg: signing failed: the reason of the test" >&2; exit 2 ;; esac
exec "$(command -v gpg)" "\$@"
STUB
chmod +x "$TMP/badgpg/gpg"
out="$(PATH="$TMP/badgpg:$PATH" walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "an index that cannot be signed fails the walk" "the apt index could not be signed" "$out" ||
    bad "exit $rc: $out"
tidy "...and leaves the checkout as it was"
[ "$(git -C "$APT" rev-parse HEAD)" = "$before" ] && ok "...with no commit" || bad "a commit was made"
out="$(walk 1.2.3 <<<"y")"; rc=$?
[ "$rc" = 0 ] && ok "the next walk signs it, and goes on to the end" || bad "exit $rc: $out"
grep -qx "SHA256: $STUB_PACKAGE" "$APT/dists/stable/main/binary-amd64/Packages" &&
    ok "the apt index lists the release's package" || bad "the apt index: $(ls -R "$APT")"
python3 -I "$T/shared/apt/apt.py" verify "$APT" "$APT/dists/stable/InRelease" &&
    ok "...signed with the key of wealthdb.asc" || bad "the apt index's signature"
has "...which the walk says it signs" "Signing the apt index with" "$out"
[ "$(git -C "$APT" show --name-only --format= HEAD | sort | tr '\n' ' ')" = \
    ".github/workflows/pages.yml apt.py dists/stable/InRelease dists/stable/main/binary-amd64/Packages " ] &&
    ok "...in a commit of the index, the workflow and the apt.py it runs" ||
    bad "the apt commit holds: $(git -C "$APT" show --name-only --format= HEAD)"
git -C "$APT" cat-file commit HEAD | grep -q 'BEGIN SSH SIGNATURE' && ok "...signed" || bad "the apt commit is not signed"
[ "$(git -C "$APT" log -1 --format=%s)" = "wealthdb 1.2.3: the index of the release" ] &&
    ok "...named as the tap's commits are" || bad "the apt commit: $(git -C "$APT" log -1 --format=%s)"
has "...and asks before the push" "Push the apt index of v1.2.3 to GitHub? [y/N]" "$out"
[ "$(git -C "$APT" rev-parse HEAD)" = "$(git --git-dir="$TMP/apt.git" rev-parse main)" ] &&
    ok "...pushed on a yes" || bad "the apt commit is not pushed"
has "...then the site serves it" "done: the apt site serves the index" "$out"
has "...and the release is out" "v1.2.3 is out." "$out"
has "...saying how apt gets it" "apt offers it after: sudo apt update" "$out"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && ok "a walk over a release that is out passes" || bad "exit $rc: $out"
lacks "...asking nothing" "[y/N]" "$out"
# The site holds an older index.
rm "$TMP/api/apt" && mkdir -p "$TMP/api/apt/dists/stable" && echo "an older index" > "$TMP/api/apt/dists/stable/InRelease"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && has "a site that does not serve the index yet stops the walk" \
    "GitHub Pages publishes the index: https://github.com/smartpointer-com/apt/actions" "$out" || bad "exit $rc: $out"
lacks "...which is not out yet" "is out." "$out"
waiting "$WEALTHDB_APT_URL does not serve this index yet" site_serves_apt 1.2.3
has "--wait asks again until the site serves it" "$WEALTHDB_APT_URL does not serve this index yet; asking again in 0.2 s" "$out"
[ "$(grep -c "https://github.com/smartpointer-com/apt/actions" <<<"$out")" = 1 ] &&
    ok "...naming once where Pages publishes it" || bad "the page of the publish: $out"
[ "$rc" = 0 ] && has "...then the release is out" "v1.2.3 is out." "$out" || bad "exit $rc: $out"
out="$(WEALTHDB_APT_URL=http://127.0.0.1:9 walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a site that cannot be read fails the walk, with the reason" \
    "the apt site could not be read: http://127.0.0.1:9/dists/stable/InRelease: " "$out" || bad "exit $rc: $out"
# A checkout that is not at main holds another index than the one the
# site is to serve.
git -C "$APT" reset -q --hard HEAD~1
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a listed release with a checkout behind main fails the walk" \
    "the apt repository is not at main as GitHub has it" "$out" || bad "exit $rc: $out"
git -C "$APT" reset -q --hard origin/main && git -C "$APT" commit -q --allow-empty -m "a commit GitHub has not"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "...and so does one with a checkout ahead of it" \
    "the apt repository is not at main as GitHub has it" "$out" || bad "exit $rc: $out"
git -C "$APT" reset -q --hard origin/main
# The apt repository as it was before the release.
listed="$(git -C "$APT" rev-parse HEAD)"
git -C "$APT" reset -q --hard HEAD~1 && git -C "$APT" push -q -f origin main
out="$(printf 'n\n' | walk 1.2.3)"; rc=$?
[ "$rc" = 0 ] && has "an apt push declined stops the walk" "The apt repository's commit is not pushed." "$out" ||
    bad "exit $rc: $out"
[ "$(git --git-dir="$TMP/apt.git" rev-parse main)" != "$(git -C "$APT" rev-parse HEAD)" ] &&
    ok "...and pushes nothing" || bad "the apt commit was pushed on a no"
commit="$(git -C "$APT" rev-parse HEAD)"
out="$(printf 'y\n' | walk 1.2.3)"; rc=$?
[ "$rc" = 0 ] && [ "$(git --git-dir="$TMP/apt.git" rev-parse main)" = "$commit" ] &&
    ok "the next walk pushes that commit on a yes" || bad "exit $rc: $out"
lacks "...signing nothing again" "Signing the apt index" "$out"
git -C "$APT" reset -q --hard HEAD~1 && git -C "$APT" push -q -f origin main
# A commit that cannot be signed keeps the signed index, and the next
# walk commits it.
out="$(STUB_SIGN_RC=1 walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "a commit that cannot be signed fails the walk" \
    "the apt repository's commit could not be signed. The signed index is kept" "$out" || bad "exit $rc: $out"
echo "an edit" >> "$APT/wealthdb.asc"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "...and a change beside the kept index fails the next walk" \
    "the apt repository has changes" "$out" || bad "exit $rc: $out"
git -C "$APT" checkout -q -- wealthdb.asc
out="$(printf 'n\n' | walk 1.2.3)"; rc=$?
[ "$rc" = 0 ] && has "the next walk commits the index it kept" "The apt repository's commit is not pushed." "$out" ||
    bad "exit $rc: $out"
lacks "...signing the index once only" "Signing the apt index" "$out"
[ "$(git -C "$APT" log -1 --format=%s)" = "wealthdb 1.2.3: the index of the release" ] &&
    [ -z "$(git -C "$APT" status --porcelain)" ] && ok "...as the release's commit, the checkout clean" ||
    bad "the kept index was not committed: $(git -C "$APT" status --porcelain)"
git -C "$APT" reset -q --hard HEAD~1
echo "an edit" >> "$APT/wealthdb.asc"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "an apt repository with changes fails the walk" "the apt repository has changes" "$out" ||
    bad "exit $rc: $out"
git -C "$APT" checkout -q -- wealthdb.asc
echo "a note" > "$APT/untracked"
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "...and so does one with a file git does not track" "the apt repository has changes" "$out" ||
    bad "exit $rc: $out"
rm "$APT/untracked"
git -C "$APT" commit -q --allow-empty -m "a commit GitHub has, not this checkout"
git -C "$APT" push -q origin main && git -C "$APT" reset -q --hard HEAD~1
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "an apt repository behind its main fails the walk" \
    "the apt repository is not at main as GitHub has it" "$out" || bad "exit $rc: $out"
git -C "$APT" reset -q --hard origin/main
mkdir -m 700 "$TMP/nokey"
out="$(GNUPGHOME="$TMP/nokey" walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "no secret key for wealthdb.asc fails the walk" "gpg here has no secret key of" "$out" ||
    bad "exit $rc: $out"
has "...saying what to import and forward" "forward the gpg-agent that holds the secret key" "$out"
git -C "$APT" rm -q wealthdb.asc && git -C "$APT" commit -q -m "no key" && git -C "$APT" push -q origin main
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 1 ] && has "an apt repository without the key fails the walk" "no key in $APT/wealthdb.asc" "$out" ||
    bad "exit $rc: $out"
lacks "...signing nothing" "Signing the apt index" "$out"
# An index of three newer versions, with no apt.py beside it: the write
# adds files, and the index stays as it is.
git -C "$APT" reset -q --hard "$before" && mkdir -p "$APT/dists/stable/main/binary-amd64"
for v in 2.2.0 2.1.0 2.0.0; do
    git -C "$APT" show "$listed:dists/stable/main/binary-amd64/Packages" |
        sed -e "s/1\.2\.3/$v/g" -e "s/^SHA256: .*/SHA256: $(sum_of "$v")/"
    echo
done | sed '$d' > "$APT/dists/stable/main/binary-amd64/Packages"
echo "the index of newer versions" > "$APT/dists/stable/InRelease"
git -C "$APT" add dists && git -C "$APT" commit -q -m "newer versions" && git -C "$APT" push -q -f origin main
out="$(walk 1.2.3 </dev/null)"; rc=$?
[ "$rc" = 0 ] && has "a version older than those the index keeps is not added" \
    "v1.2.3 is older than every version the apt index keeps" "$out" || bad "exit $rc: $out"
has "...and the walk ends" "v1.2.3 is out." "$out"
lacks "...signing nothing" "Signing the apt" "$out"
tidy "...and leaves the checkout as it was"

echo
summary "release walk tests"
