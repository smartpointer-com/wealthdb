#!/usr/bin/env bash
# Behavior test of the docker argv wrapper_main composes:
#   - a non-secrets cache dir is mounted for the browsers' relocated
#     startupCache, and WEALTHDB_STARTUPCACHE_DIR points the container at
#     it, so Firefox's regenerable compiled-bytecode cache lands there
#     instead of next to the session cookie under /secrets;
#   - the collector's own cache dir is mounted at /cache/collector, made
#     kept 0700, and WEALTHDB_CACHE_DIR names it in the container;
#   - every mount source is an absolute host path, since `docker run -v`
#     reads a bare relative source as a named volume;
#   - the VNC port is forwarded only for the VNC_SUBCOMMANDS, on the first
#     free host port;
#   - ENV_PREFIX is derived from NAME when the wrapper does not set it;
#   - the words a setup of its own prints its commands with reach the
#     container by name, and the default config's argv holds neither;
#   - a run never pulls, and a missing image stops the verb with the
#     command that builds it;
#   - a verb that cannot have its container stops with status 2 and one
#     message, before any folder is made: when Docker does not answer or
#     is not installed, and in an installed copy when its images.lock
#     names no image for the collector. A run that has its image asks
#     Docker once;
#   - an installed copy runs the image its images.lock pins by digest,
#     fetches it once by that digest when Docker lacks it, and mounts no
#     code over /app, as that image holds it; any other image gets the
#     code mounted; a checkout ignores a lock. The help lists the /app
#     mount only where there is one.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
# No ambient override may steer a mount out of the sandbox; a case sets
# the one it tests.
unset WEALTHDB_DATA_ROOT TESTCOL_SECRETS_DIR TESTCOL_DATA_DIR TESTCOL_DEBUG_DIR \
      TESTCOL_SILVER_DB VNC_SUBCOMMANDS

# A fake `docker` that prints its argv (one item per line) and exits, so
# wrapper_main's `exec docker run ...` is captured rather than really
# launching a container. With STUB_NO_IMAGE it holds no image, and with
# STUB_DOWN it is a Docker that does not answer, in two lines, the first
# one STUB_DOWN's own text unless that is 1. With
# STUB_PULLED naming a file, a `pull` makes that file, and the image is
# there once it exists; with STUB_PULL_FAILS a pull fails. When
# STUB_CALLS names a file, the first two words of each call are appended
# to it. A fake `lsof` reports host port 5900 as taken.
mkdir -p "$TMP/bin"
cat > "$TMP/bin/docker" <<'EOF'
#!/usr/bin/env bash
if [[ -n "${STUB_CALLS:-}" ]]; then echo "${1:-} ${2:-}" >> "$STUB_CALLS"; fi
if [[ -n "${STUB_DOWN:-}" ]]; then
    if [[ "$STUB_DOWN" == 1 ]]; then
        echo "failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct and if the daemon is running" >&2
    else
        echo "$STUB_DOWN" >&2
    fi
    echo "a second line of Docker's" >&2
    exit 1
fi
if [[ "${1:-}" == pull ]]; then
    if [[ -n "${STUB_PULL_FAILS:-}" ]]; then echo "pull access denied" >&2; exit 1; fi
    if [[ -n "${STUB_PULLED:-}" ]]; then : > "$STUB_PULLED"; fi
    echo "pulled ${2:-}"
    exit 0
fi
if [[ "${1:-} ${2:-}" == "image inspect" && -n "${STUB_NO_IMAGE:-}" &&
      ! ( -n "${STUB_PULLED:-}" && -e "${STUB_PULLED:-}" ) ]]; then
    echo "Error response from daemon: No such image: ${*: -1}" >&2
    exit 1
fi
printf '%s\n' "$@"
EOF
cat > "$TMP/bin/lsof" <<'EOF'
#!/usr/bin/env bash
[[ " $* " == *" -iTCP:5900 "* ]]
EOF
chmod +x "$TMP/bin/docker" "$TMP/bin/lsof"
# The system is a Mac wherever the test runs; a case names another.
stub_uname "$TMP/bin"

# docker_argv [args...]: drive wrapper_main for a representative browser
# collector with args (default: login), from a working dir under $TMP,
# capturing the docker argv. Everything is kept inside $TMP so the test
# writes nowhere else; the secrets dir must exist (wrapper_check_mounts
# errors otherwise).
docker_argv() {
    (
        PATH="$TMP/bin:$PATH"
        export XDG_CACHE_HOME="$TMP/xdgcache"
        export XDG_DATA_HOME="$TMP/xdgdata"
        export WEALTHDB_SECRETS_DIR="$TMP/secrets"
        mkdir -p "$TMP/secrets" "$TMP/work"
        cd "$TMP/work" || exit 1
        NAME="${TEST_NAME:-testcol}"; ENV_PREFIX="${TEST_PREFIX-TESTCOL}"; ENV_VARS=()
        # TEST_LIB names the wrappers' folder of another tree, and
        # STUB_NO_CLIENT is a computer with no docker program on PATH.
        # shellcheck disable=SC1091
        source "${TEST_LIB:-$HERE/..}/wrapper-lib.sh"
        if [[ -n "${STUB_NO_CLIENT:-}" ]]; then
            command() {
                if [[ "$1" == -v && "$2" == docker ]]; then return 1; fi
                builtin command "$@"
            }
        fi
        wrapper_init
        wrapper_main "${@:-login}"
    )
}

# mounts_help: the mount lines of the help, in docker_argv's sandbox.
mounts_help() {
    (
        export XDG_CACHE_HOME="$TMP/xdgcache" XDG_DATA_HOME="$TMP/xdgdata" \
            WEALTHDB_SECRETS_DIR="$TMP/secrets"
        NAME=testcol; ENV_PREFIX=TESTCOL; ENV_VARS=()
        # shellcheck disable=SC1091
        source "${TEST_LIB:-$HERE/..}/wrapper-lib.sh"
        wrapper_init
        wrapper_mounts_help
    )
}

echo "wrapper-lib startupCache mount:"
out="$(docker_argv)"
cache="$TMP/xdgcache/wealthdb/startupcache"
has_item "mounts the XDG cache dir at /cache/startupcache" "$cache:/cache/startupcache" "$out"
has_item "container env points at the mount" "WEALTHDB_STARTUPCACHE_DIR=/cache/startupcache" "$out"

# The cache must not be co-located under the /secrets mount.
if grep -q "/secrets/[^ ]*startupcache" <<<"$out"; then
    bad "cache must not live under /secrets"
else
    ok "cache is not under /secrets"
fi

# The host cache dir is created up front (docker would otherwise make it
# root-owned).
if [[ -d "$cache" ]]; then
    ok "host cache dir created"
else
    bad "host cache dir not created"
fi

echo "wrapper-lib collector cache mount:"
own="$TMP/xdgcache/wealthdb/testcol"
has_item "mounts the collector's XDG cache dir at /cache/collector" "$own:/cache/collector" "$out"
has_item "container env names the collector's cache root" "WEALTHDB_CACHE_DIR=/cache/collector" "$out"
if [[ -d "$own" && "$(ls -ld "$own" | cut -c1-10)" == "drwx------" ]]; then
    ok "collector cache dir created 0700"
else
    bad "collector cache dir not created 0700"
fi
chmod 750 "$own"
docker_argv >/dev/null
if [[ "$(ls -ld "$own" | cut -c1-10)" == "drwx------" ]]; then
    ok "an existing collector cache dir is made 0700"
else
    bad "an existing collector cache dir was not made 0700"
fi

echo "wrapper-lib relative mount sources:"
out="$(docker_argv load --data-dir mydata --silver-db silver/x.db)"
has_item "a relative --data-dir mounts as an absolute host path" "$TMP/work/mydata:/data" "$out"
has_item "a relative --silver-db parent mounts as an absolute host path" "$TMP/work/silver:/silver" "$out"
has_item "--silver-db is rewritten to the /silver path" "/silver/x.db" "$out"
mkdir -p "$TMP/work/mysecrets"
out="$(docker_argv login --secrets-dir=mysecrets)"
has_item "a relative --secrets-dir mounts as an absolute host path" "$TMP/work/mysecrets:/secrets" "$out"
out="$(TESTCOL_DATA_DIR=envdata docker_argv login)"
has_item "a relative TESTCOL_DATA_DIR mounts as an absolute host path" "$TMP/work/envdata:/data" "$out"

echo "wrapper-lib VNC port:"
out="$(VNC_SUBCOMMANDS=(vnc-login); docker_argv vnc-login 2>/dev/null)"
has_item "vnc-login gets the first free host port" "127.0.0.1:5901:5900" "$out"
has_item "the container learns the host port" "VNC_HOST_PORT=5901" "$out"
out="$(VNC_SUBCOMMANDS=(vnc-login); docker_argv login)"
lacks_item "a verb not named gets no VNC port" "VNC_HOST_PORT=5901" "$out"
out="$(VNC_SUBCOMMANDS=(explore login); docker_argv login 2>/dev/null)"
has_item "VNC_SUBCOMMANDS names the verbs that get one" "VNC_HOST_PORT=5901" "$out"
out="$(docker_argv vnc-login)"
lacks_item "no VNC_SUBCOMMANDS, no VNC port" "VNC_HOST_PORT=5901" "$out"
out="$(VNC_SUBCOMMANDS=(); docker_argv vnc-login)"
lacks_item "an empty VNC_SUBCOMMANDS, no VNC port" "VNC_HOST_PORT=5901" "$out"
# Without lsof, a port is taken when something answers on it.
"${PYTHON:-python3}" -c '
import socket, time
s = socket.socket()
s.bind(("127.0.0.1", 0))
s.listen(1)
print(s.getsockname()[1], flush=True)
time.sleep(30)' > "$TMP/port" &
listener=$!
for _ in $(seq 50); do [[ -s "$TMP/port" ]] && break; sleep 0.1; done
# port_taken PORT: yes or no, as _wrapper_port_taken answers on a
# computer with no lsof.
port_taken() {
    (
        NAME=testcol; ENV_PREFIX=TESTCOL; ENV_VARS=()
        # shellcheck disable=SC1091
        source "$HERE/../wrapper-lib.sh"
        command() {
            if [[ "$1" == -v && "$2" == lsof ]]; then return 1; fi
            builtin command "$@"
        }
        if _wrapper_port_taken "$1"; then echo yes; else echo no; fi
    )
}
port="$(cat "$TMP/port")"
[[ "$(port_taken "$port")" == yes ]] && ok "without lsof: a port something listens on is taken" \
    || bad "without lsof: the port $port in use reads as free"
kill "$listener" 2>/dev/null
wait "$listener" 2>/dev/null
[[ "$(port_taken "$port")" == no ]] && ok "...and free once nothing does" \
    || bad "without lsof: the closed port $port reads as taken"

echo "a secrets folder that is not there:"
out="$(docker_argv login --secrets-dir "$TMP/no secrets" 2>&1)"; rc=$?
[[ "$rc" == 1 ]] && ok "exit 1" || bad "exit $rc: $out"
has "the command that makes it takes the path as one word" \
    "Create it with: mkdir -p \"$TMP/no secrets\" && chmod 700 \"$TMP/no secrets\"" "$out"

echo "wrapper-lib ENV_PREFIX:"
out="$(TEST_NAME=test-col TEST_PREFIX='' TEST_COL_DATA_DIR=derived docker_argv login)"
has_item "an unset ENV_PREFIX is NAME in upper snake case" "$TMP/work/derived:/data" "$out"

echo "wrapper-lib command words:"
out="$(docker_argv login)"
lacks "the default config passes no WEALTHDB_COLLECT" "WEALTHDB_COLLECT" "$out"
lacks "...and no WEALTHDB_PROGRAM" "WEALTHDB_PROGRAM" "$out"
out="$(WEALTHDB_COLLECT= WEALTHDB_PROGRAM= docker_argv login)"
lacks "empty ones are not passed either" "WEALTHDB_" "$(grep -e COLLECT -e PROGRAM <<<"$out")"
out="$(WEALTHDB_COLLECT='wealthdb -c /x/w.cfg collect' WEALTHDB_PROGRAM='wealthdb -c /x/w.cfg' docker_argv login)"
for v in WEALTHDB_COLLECT WEALTHDB_PROGRAM; do
    [[ "$(grep -B1 -x "$v" <<<"$out")" == $'-e\n'"$v" ]] && ok "a setup of its own passes $v by name" ||
        bad "no -e $v in: $(printf '%s ' $out)"
done
lacks "...never their value in the argv" "/x/w.cfg" "$out"

echo "wrapper-lib image:"
has_item "a run never pulls" "--pull=never" "$(docker_argv login)"
out="$(STUB_NO_IMAGE=1 WEALTHDB_IMAGE_TAG=t docker_argv login 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && ok "a missing image exits 2" || bad "a missing image exits $rc"
has "...naming the make target that builds it and its bases" \
    "testcol: the image wealthdb/testcol:t is not built yet. In a checkout, run: make build-testcol" "$out"
lacks "...and not the wrapper's own build, which builds no base" "testcol build" "$out"
lacks_item "...and nothing runs" "run" "$out"
STUB_CALLS="$TMP/calls" docker_argv login >/dev/null
[[ "$(tr '\n' '|' < "$TMP/calls")" == "image inspect|run --rm|" ]] &&
    ok "a run that has its image asks Docker once, then runs" || bad "the docker calls of a run: $(tr '\n' '|' < "$TMP/calls")"

echo "wrapper-lib, a checkout where Docker does not answer:"
# stopped DESC WANT ENV...: a `download` of the collector `nocol` in the
# environment ENV exits 2, prints WANT and nothing else, starts nothing
# and makes no data folder.
stopped() {
    local desc="$1" want="$2" out rc
    shift 2
    : > "$TMP/calls"
    out="$(export TEST_NAME=nocol TEST_PREFIX=NOCOL STUB_CALLS="$TMP/calls" "$@"; docker_argv download 2>&1)"; rc=$?
    [[ "$rc" == 2 ]] && ok "$desc: exit 2" || bad "$desc: exit $rc"
    if grep -q -e '^run' -e '^build' "$TMP/calls"; then bad "$desc: docker ran: $(tr '\n' '|' < "$TMP/calls")"
    else ok "$desc: nothing runs"; fi
    case " $* " in
        *" STUB_NO_CLIENT=1 "*)
            [[ ! -s "$TMP/calls" ]] && ok "$desc: Docker is not asked" || bad "$desc: docker was called" ;;
    esac
    [[ "$out" == "$want" ]] && ok "$desc: the message, and nothing else" || bad "$desc: says: $out"
    [[ ! -e "$TMP/xdgdata/wealthdb/nocol" ]] && ok "$desc: no data folder is made" || bad "$desc: the data folder was made"
}
stopped "Docker down" "nocol: Docker does not answer. Start it, then run this again. With Colima: colima start
    failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct and if the daemon is running" \
    STUB_DOWN=1
stopped "no docker program" "nocol: this collector runs in a container, and Docker is not installed." STUB_NO_CLIENT=1
stopped "no docker program, whatever a Docker would say" \
    "nocol: this collector runs in a container, and Docker is not installed." STUB_NO_CLIENT=1 STUB_DOWN=1
# On Linux the message names the commands that mend it, and runs none.
stopped "Linux, Docker down" "nocol: Docker does not answer. Start it, then run this again: sudo systemctl start docker
    failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct and if the daemon is running" \
    STUB_OS=Linux STUB_DOWN=1
stopped "Linux, a user outside the docker group" 'nocol: this user may not use Docker. Add it to the docker group:
    sudo usermod -aG docker "$USER"
Then log out and in again, and run this again.
    permission denied while trying to connect to the docker API at unix:///var/run/docker.sock' \
    STUB_OS=Linux STUB_DOWN="permission denied while trying to connect to the docker API at unix:///var/run/docker.sock"
stopped "Linux, no docker program" 'nocol: this collector runs in a container, and Docker is not installed.
Install it, and let this user run it:
    sudo apt install docker.io
    sudo usermod -aG docker "$USER"
Then log out and in again, and run this again.' STUB_OS=Linux STUB_NO_CLIENT=1

echo "wrapper-lib, an installed copy:"
# An installed copy has the wrappers and no Makefile.
INST="$TMP/installed"
mkdir -p "$INST/shared/wrappers"
cp "$HERE"/../*.sh "$INST/shared/wrappers/"
INSTALLED="nocol: this collector runs in a container, and an installed copy has no image for it yet. Run it from a checkout of wealthdb."
stopped "Docker down" "nocol: Docker does not answer. Start it, then run this again. With Colima: colima start
    failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct and if the daemon is running" \
    TEST_LIB="$INST/shared/wrappers" STUB_DOWN=1
stopped "Docker up, no image, no lock" "$INSTALLED" TEST_LIB="$INST/shared/wrappers" STUB_NO_IMAGE=1
stopped "no docker program" "nocol: this collector runs in a container, and Docker is not installed." \
    TEST_LIB="$INST/shared/wrappers" STUB_NO_CLIENT=1
out="$(TEST_LIB="$INST/shared/wrappers" docker_argv login 2>&1)"; rc=$?
[[ "$rc" == 0 ]] && ok "an image that is there: the verb goes on" || bad "an installed copy with its image exits $rc"
has_item "...to the run" "run" "$out"
has "...with the copy's code mounted, as no lock names a release's image" ":/app" "$out"
: > "$TMP/calls"
out="$(STUB_CALLS="$TMP/calls" TEST_LIB="$INST/shared/wrappers" docker_argv build 2>&1)"; rc=$?
[[ "$rc" == 2 && "$out" == "testcol: this collector runs in a container, and an installed copy has no image for it yet. Run it from a checkout of wealthdb." ]] &&
    ok "build: an installed copy builds none" || bad "an installed copy's build: rc=$rc $out"
[[ ! -s "$TMP/calls" ]] && ok "...and Docker is not asked" || bad "an installed copy's build called docker"

echo "wrapper-lib, an installed copy's images.lock:"
DIGEST="$(printf 'a%.0s' {1..64})"
REF="registry.example/someone/wealthdb-testcol@sha256:$DIGEST"
printf '# images of a release\n\notherc registry.example/someone/wealthdb-otherc@sha256:%s\ntestcol %s\n' \
    "$DIGEST" "$REF" > "$INST/images.lock"
: > "$TMP/calls"
out="$(STUB_CALLS="$TMP/calls" TEST_LIB="$INST/shared/wrappers" docker_argv login 2>/dev/null)"; rc=$?
[[ "$rc" == 0 ]] && ok "an image the lock pins and Docker holds: the verb goes on" || bad "exit $rc"
[[ "$(tr '\n' '|' < "$TMP/calls")" == "image inspect|run --rm|" ]] &&
    ok "...asks Docker once, then runs, and fetches nothing" || bad "the docker calls: $(tr '\n' '|' < "$TMP/calls")"
[[ "$(tail -n 2 <<<"$out" | head -n 1)" == "$REF" ]] && ok "...runs the image by its digest" ||
    bad "the image run: $(tail -n 2 <<<"$out" | head -n 1)"
lacks "...and mounts no code over /app" ":/app" "$out"
lacks "...nor lists one in the help" "->  /app" "$(TEST_LIB="$INST/shared/wrappers" mounts_help)"
has "a checkout's help lists it" "$HERE  ->  /app" "$(mounts_help)"
rm -f "$TMP/pulled"; : > "$TMP/calls"
out="$(STUB_CALLS="$TMP/calls" STUB_NO_IMAGE=1 STUB_PULLED="$TMP/pulled" TEST_LIB="$INST/shared/wrappers" docker_argv login 2>"$TMP/err")"; rc=$?
[[ "$rc" == 0 ]] && ok "an image Docker lacks: fetched, then the verb goes on" || bad "exit $rc: $(cat "$TMP/err")"
[[ "$(tr '\n' '|' < "$TMP/calls")" == "image inspect|pull $REF|image inspect|run --rm|" ]] &&
    ok "...pulled by its digest, once, then run" || bad "the docker calls: $(tr '\n' '|' < "$TMP/calls")"
has "...saying so first" "testcol: fetching this collector's image once (registry.example/someone/wealthdb-testcol)." "$(cat "$TMP/err")"
has "...with Docker's progress on stderr, not the verb's output" "pulled $REF" "$(cat "$TMP/err")"
lacks "...whose output holds none of it" "pulled" "$out"
: > "$TMP/calls"
out="$(STUB_CALLS="$TMP/calls" STUB_NO_IMAGE=1 STUB_PULL_FAILS=1 TEST_LIB="$INST/shared/wrappers" docker_argv login 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && ok "a fetch that fails exits 2" || bad "a failed fetch exits $rc"
has "...and says what to check" "testcol: the image could not be fetched. Check the network, then run this again." "$out"
grep -q '^run' "$TMP/calls" && bad "...but docker ran" || ok "...and nothing runs"
out="$(TEST_NAME=nocol TEST_PREFIX=NOCOL STUB_NO_IMAGE=1 TEST_LIB="$INST/shared/wrappers" docker_argv login 2>&1)"; rc=$?
[[ "$rc" == 2 && "$out" == "$INSTALLED" ]] && ok "a collector the lock does not name stops as before" || bad "rc=$rc: $out"
out="$(TESTCOL_IMAGE=mine/testcol:dev TEST_LIB="$INST/shared/wrappers" docker_argv login 2>&1)"
has_item "TESTCOL_IMAGE still names another image" "mine/testcol:dev" "$out"
has "...with the copy's code mounted" ":/app" "$out"
printf 'testcol registry.example/someone/wealthdb-testcol:1.0\n' > "$INST/images.lock"
out="$(TEST_LIB="$INST/shared/wrappers" docker_argv login 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && ok "a lock line that pins no digest exits 2" || bad "an unpinned lock line exits $rc"
has "...naming the line" "names no image pinned by digest for it: testcol registry.example/someone/wealthdb-testcol:1.0" "$out"

echo "wrapper-lib, a checkout with an images.lock:"
CO="$TMP/checkout"
mkdir -p "$CO/shared/wrappers"
cp "$HERE"/../*.sh "$CO/shared/wrappers/"
: > "$CO/Makefile"
printf 'testcol %s\n' "$REF" > "$CO/images.lock"
out="$(TEST_LIB="$CO/shared/wrappers" WEALTHDB_IMAGE_TAG=t docker_argv login 2>&1)"
has_item "...runs the image it builds" "wealthdb/testcol:t" "$out"
lacks "...not the lock's" "$REF" "$out"
has "...and mounts its code over /app" ":/app" "$out"

echo
summary "wrapper_main docker argv tests"
