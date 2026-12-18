#!/usr/bin/env bash
# Behavior test of shared/wrappers/engine-lib.sh, the container engine
# an installed copy on a Mac keeps for itself, through wrapper_main, with
# stand-ins for Colima, Docker, Homebrew, uname and the engine launcher:
#   - who gets an engine of its own: an installed copy on a Mac that runs
#     the image its images.lock pins, unless wealthdb.cfg or the
#     environment says `existing`; never a checkout, never Linux, never
#     another image; a config the engine refuses is named, and the
#     defaults hold;
#   - a folder the container mounts that is outside the home folder,
#     which the engine does not see, stops the verb before anything
#     starts;
#   - an engine that runs is used as it is, every Docker call goes to its
#     socket, and each verb leaves its mark first;
#   - one that does not run is started without a question, with its size
#     the first time only, and never as the active Docker context or with
#     a change to the ssh config; the idle timer goes in with the minutes
#     of the config;
#   - a start that fails, tools that are missing, a no to installing
#     them, and an engine that does not answer each stop the verb with
#     status 2 and what to do;
#   - the check of a source with no data yet makes no engine and fetches
#     no image: without them no one signed in there (78);
#   - an image fetch keeps the mark fresh, and a second wrapper waits for
#     the first one's start, and says so; a start's lock whose maker is
#     gone is broken at once, and a wrapper stopped during its start lets
#     its lock go.
# The PATH holds the stand-ins and the system's own tools, less any
# Docker, Colima or Homebrew there (a CI runner has Docker in /usr/bin),
# so no real one can run.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"
unset WEALTHDB_CONTAINER_ENGINE WEALTHDB_ENGINE_IDLE_MINUTES WEALTHDB_ENGINE_PROFILE DOCKER_HOST COLIMA_HOME \
    TESTCOL_IMAGE TESTCOL_DATA_DIR TESTCOL_SECRETS_DIR TESTCOL_DEBUG_DIR TESTCOL_SILVER_DB TESTCOL_ENV_FILE

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
# Every folder a wrapper mounts is under the home folder H, as the own
# engine needs; $TMP/outside is not.
BIN="$TMP/bin" STOCK="$TMP/stock" STATE="$TMP/state" SYS="$TMP/sys" H="$TMP/home"
mkdir -p "$BIN" "$STOCK" "$STATE" "$SYS" "$H/.secrets" "$H/work"
for tool in /usr/bin/* /bin/*; do
    case "${tool##*/}" in
        docker* | colima | lima* | brew | podman*) continue ;;
    esac
    [[ -e "$SYS/${tool##*/}" ]] || ln -s "$tool" "$SYS/${tool##*/}"
done
export STATE STUB_LOG="$TMP/log" STOCK BIN

# Colima: the profile runs when $STATE/running exists and is made when
# $STATE/made does. `start` takes STUB_START_S seconds, then makes and
# runs it, or fails under STUB_START_FAILS. `ssh` keeps what it reads in
# $STATE/timer, or fails under STUB_SSH_FAILS.
cat > "$STOCK/colima" <<'STUB'
#!/usr/bin/env bash
echo "colima $*" >> "$STUB_LOG"
case "${1:-}" in
    status)
        [ -e "$STATE/running" ] || { echo "colima is not running" >&2; exit 1; }
        echo "{\"display_name\":\"colima [profile=wealthdb]\",\"docker_socket\":\"unix://$STATE/docker.sock\",\"cpu\":2}" ;;
    list)
        echo "PROFILE    STATUS     ARCH"
        echo "default    Running    aarch64"
        if [ -e "$STATE/made" ]; then echo "wealthdb    Stopped    aarch64"; fi ;;
    start)
        echo "a first line of Colima's"
        sleep "${STUB_START_S:-0}"
        if [ -n "${STUB_START_FAILS:-}" ]; then echo "the last line of Colima's" >&2; exit 1; fi
        : > "$STATE/made"; : > "$STATE/running" ;;
    ssh)
        [ -z "${STUB_SSH_FAILS:-}" ] || exit 1
        cat > "$STATE/timer" ;;
esac
STUB
# Docker: holds the image unless STUB_NO_IMAGE (a pull then brings it),
# and prints a run's argv. Under STUB_DOWN it answers nothing. Each call
# is noted with the socket it went to.
cat > "$STOCK/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker ${1:-} ${2:-} ${3:-} @${DOCKER_HOST:-default}" >> "$STUB_LOG"
if [ -n "${STUB_DOWN:-}" ]; then
    echo "Cannot connect to the Docker daemon at ${DOCKER_HOST:-unix:///var/run/docker.sock}. Is the docker daemon running?" >&2
    exit 1
fi
case "${1:-} ${2:-}" in
    "image inspect")
        if [ -n "${STUB_NO_IMAGE:-}" ] && [ ! -e "$STATE/pulled" ]; then
            echo "Error response from daemon: No such image: ${*: -1}" >&2
            exit 1
        fi
        echo sha256:stub ;;
    "pull "*) sleep "${STUB_PULL_S:-0}"; : > "$STATE/pulled"; echo "pulled $2" ;;
    "run "*) printf '%s\n' "$@" ;;
esac
STUB
# Homebrew: `install` brings the stand-ins of what it is asked for.
cat > "$BIN/brew" <<'STUB'
#!/usr/bin/env bash
echo "brew $*" >> "$STUB_LOG"
[ -z "${STUB_BREW_FAILS:-}" ] || { echo "brew: no such formula" >&2; exit 1; }
shift
for tool in "$@"; do cp "$STOCK/$tool" "$BIN/$tool"; done
STUB
printf '#!/bin/sh\nexit 1\n' > "$BIN/lsof"
chmod +x "$STOCK/colima" "$STOCK/docker" "$BIN/brew" "$BIN/lsof"
stub_uname "$BIN"

# An installed copy: the wrappers, no Makefile, a lock that names the
# collector's image, and a launcher that answers config-env from
# STUB_CFG_ENGINE and STUB_CFG_IDLE. It fails under STUB_CFG_FAILS as it
# does with no config (2), and under STUB_CFG_REFUSED as it does with a
# config it refuses (1). A checkout is the same tree with a Makefile.
tree() {  # tree DIR
    mkdir -p "$1/shared/wrappers" "$1/wealthdb"
    cp "$HERE"/../*.sh "$1/shared/wrappers/"
    echo "testcol registry.example/owner/wealthdb-testcol@sha256:$(printf '0%.0s' $(seq 64))" > "$1/images.lock"
    cat > "$1/wealthdb/wealthdb" <<'STUB'
#!/usr/bin/env bash
echo "launcher $*" >> "$STUB_LOG"
[ -z "${STUB_CFG_FAILS:-}" ] || { echo "no config" >&2; exit 2; }
[ -z "${STUB_CFG_REFUSED:-}" ] || { echo "a config it refuses" >&2; exit 1; }
[ -z "${STUB_CFG_ENGINE:-}" ] || echo "WEALTHDB_CONTAINERS_ENGINE=$STUB_CFG_ENGINE"
[ -z "${STUB_CFG_IDLE:-}" ] || echo "WEALTHDB_CONTAINERS_IDLE_MINUTES=$STUB_CFG_IDLE"
STUB
    chmod +x "$1/wealthdb/wealthdb"
}
INST="$TMP/installed" CHK="$TMP/checkout" NOLOCK="$TMP/nolock"
tree "$INST"
tree "$CHK" && : > "$CHK/Makefile"
tree "$NOLOCK" && rm "$NOLOCK/images.lock"

# The wrapper of the collector testcol in the tree TEST_TREE, with a
# wrapper's shell options. It runs as a process of its own, as a real
# one does.
cat > "$TMP/wrapper" <<'WRAP'
set -euo pipefail
cd "$H/work"
HERE="$TEST_TREE/collectors/testcol" NAME=testcol ENV_PREFIX=TESTCOL ENV_VARS=()
# shellcheck disable=SC1091
source "$TEST_TREE/shared/wrappers/wrapper-lib.sh"
wrapper_init
wrapper_main "$@"
WRAP

# verb [ENV...] -- ARGS...: wrapper_main ARGS for the collector testcol in
# the tree TEST_TREE (the installed copy), with ENV. No one is there to
# ask unless ENV says so.
verb() {
    local -a env=()
    while [[ "$1" != -- ]]; do env+=("$1"); shift; done
    shift
    env PATH="$BIN:$SYS" HOME="$H" H="$H" XDG_CACHE_HOME="$H/.cache" \
        XDG_DATA_HOME="$H/.local/share" XDG_CONFIG_HOME="$H/.config" \
        WEALTHDB_SECRETS_DIR="$H/.secrets" WEALTHDB_SETUP_ASK=0 TEST_TREE="$INST" \
        ${env[@]+"${env[@]}"} "$BASH" "$TMP/wrapper" "$@"
}
# reset WORD...: what is installed (tools: Colima and Docker; docker:
# Docker alone) and the profile's state (running, made), from nothing.
reset() {
    rm -f "${BIN:?}/colima" "${BIN:?}/docker" "${STATE:?}"/*
    : > "$STUB_LOG"
    local w
    for w in "$@"; do
        case "$w" in
            tools) cp "$STOCK/colima" "$STOCK/docker" "$BIN/" ;;
            docker) cp "$STOCK/docker" "$BIN/" ;;
            *) : > "$STATE/$w" ;;
        esac
    done
}
calls() { grep -E "^$1" "$STUB_LOG" || true; }
SOCK="unix://$STATE/docker.sock"
LOCK="$H/.cache/wealthdb/engine-start.lock"

echo "who gets an engine of its own:"
reset tools running made
out="$(verb -- login 2>&1)"; rc=$?
[[ "$rc" == 0 ]] && ok "an installed copy on a Mac: the verb runs" || bad "exit $rc: $out"
has "...in its own engine, not the Docker that is there" "docker run --rm --pull=never @$SOCK" "$(calls docker)"
has "...asked of Colima by its profile" "colima status --profile wealthdb --json" "$(calls colima)"
reset tools running made
out="$(verb TEST_TREE="$CHK" -- login 2>&1)"; rc=$?
[[ "$rc" == 0 && -z "$(calls colima)" ]] && ok "a checkout uses the Docker that answers" || bad "exit $rc, colima: $(calls colima)"
has "...at its usual socket" "docker run --rm --pull=never @default" "$(calls docker)"
[[ -z "$(calls launcher)" ]] && ok "...and reads no setting" || bad "the launcher was asked: $(calls launcher)"
reset tools running made
out="$(verb STUB_OS=Linux -- login 2>&1)"; rc=$?
[[ "$rc" == 0 && -z "$(calls colima)" ]] && ok "so does an installed copy on Linux" || bad "exit $rc, colima: $(calls colima)"
reset tools running made
out="$(verb STUB_CFG_ENGINE=existing -- login 2>&1)"; rc=$?
[[ "$rc" == 0 && -z "$(calls colima)" ]] && ok "and a copy whose config says existing" || bad "exit $rc, colima: $(calls colima)"
has "...read through the engine's launcher" "launcher config-env containers" "$(calls launcher)"
reset tools running made
out="$(verb WEALTHDB_CONFIG="$TMP/other.cfg" STUB_CFG_ENGINE=existing -- login 2>&1)"
has "a config of its own is the one read" "launcher -c $TMP/other.cfg config-env containers" "$(calls launcher)"
reset tools running made
out="$(verb STUB_CFG_ENGINE=own WEALTHDB_CONTAINER_ENGINE=existing -- login 2>&1)"; rc=$?
[[ "$rc" == 0 && -z "$(calls colima)" ]] && ok "the environment goes before the config" || bad "exit $rc, colima: $(calls colima)"
[[ -z "$(calls launcher)" ]] && ok "...which is then not read" || bad "the launcher was asked: $(calls launcher)"
reset tools running made
out="$(verb STUB_CFG_FAILS=1 -- login 2>&1)"; rc=$?
[[ "$rc" == 0 ]] && has "a copy with no config yet gets its own engine" "@$SOCK" "$(calls 'docker run')" || bad "exit $rc: $out"
lacks "...and nothing is said about the config" "wealthdb.cfg" "$out"
reset tools running made
out="$(verb STUB_CFG_REFUSED=1 -- login 2>&1)"; rc=$?
[[ "$rc" == 0 ]] && has "a config the engine refuses: the verb goes on in its own engine" "@$SOCK" "$(calls 'docker run')" ||
    bad "exit $rc: $out"
has "...saying so, and how to check it" \
    'testcol: wealthdb.cfg is not valid, so its "containers" block is not read. Check it with: wealthdb config validate' "$out"
out="$(verb STUB_CFG_REFUSED=1 WEALTHDB_PROGRAM="wealthdb -c /x/w.cfg" -- login 2>&1)"
has "...with the words of a setup of its own" "Check it with: wealthdb -c /x/w.cfg config validate" "$out"
reset tools running made
out="$(verb WEALTHDB_CONTAINER_ENGINE=mine -- login 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && has "a setting that is neither word stops the verb" \
    'testcol: the container engine is "own" or "existing", not "mine".' "$out" || bad "exit $rc: $out"
out="$(verb WEALTHDB_ENGINE_IDLE_MINUTES=soon -- login 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && has "so do minutes that are no number" \
    "testcol: the engine's idle minutes are a whole number, not \"soon\"." "$out" || bad "exit $rc: $out"
reset tools running made
out="$(verb WEALTHDB_CONTAINER_ENGINE=mine -- prune 2>&1)"
lacks "a verb that runs no container reads no setting" "the container engine is" "$out"
[[ -z "$(calls launcher)" ]] && ok "...nor asks the launcher" || bad "the launcher was asked: $(calls launcher)"
reset tools running made
out="$(verb TEST_TREE="$NOLOCK" -- login 2>&1)"; rc=$?
[[ "$rc" == 0 && -z "$(calls colima)" ]] && ok "an installed copy with no images.lock uses the Docker that answers" ||
    bad "exit $rc, colima: $(calls colima)"
has "...where the image it runs is" "docker run --rm --pull=never @default" "$(calls docker)"
[[ -z "$(calls launcher)" ]] && ok "...and reads no setting" || bad "the launcher was asked: $(calls launcher)"
reset tools running made
out="$(verb TESTCOL_IMAGE=mine/testcol:dev -- login 2>&1)"; rc=$?
[[ "$rc" == 0 && -z "$(calls colima)" ]] && ok "so does an image TESTCOL_IMAGE names" || bad "exit $rc, colima: $(calls colima)"
has "...run as it is named" "docker run --rm --pull=never @default" "$(calls docker)"

echo "a folder outside the home folder:"
reset tools running made
out="$(verb -- download --data-dir "$TMP/outside" 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && ok "it stops the verb" || bad "exit $rc: $out"
has "...saying what the engine sees" \
    "testcol: the container engine of this copy sees only the home folder, $H. These folders are outside it:" "$out"
has "...naming the folder" "$(printf '    %-16s %s' "data folder" "$TMP/outside")" "$out"
has "...and what to do" \
    'Move them under the home folder. Or run the collectors in the Docker of this computer: set "containers": {"engine": "existing"} in wealthdb.cfg.' "$out"
[[ -z "$(calls colima)" && -z "$(calls docker)" ]] && ok "...before anything starts" || bad "it started: $(cat "$STUB_LOG")"
[[ ! -e "$TMP/outside" ]] && ok "...or any folder is made" || bad "the folder was made"
reset tools running made
out="$(verb XDG_CACHE_HOME="$TMP/outside/cache" -- load --silver-db "$TMP/outside/db/x.db" 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && has "every such folder is named: the caches" "$(printf '    %-16s %s' "browser cache" "$TMP/outside/cache/wealthdb/startupcache")" "$out" ||
    bad "exit $rc: $out"
has "...and the database's" "$(printf '    %-16s %s' "database folder" "$TMP/outside/db")" "$out"
lacks "...and no folder under the home folder" "data folder" "$out"
reset tools running made
out="$(verb WEALTHDB_CONTAINER_ENGINE=existing -- download --data-dir "$TMP/outside" 2>&1)"; rc=$?
[[ "$rc" == 0 ]] && has "the Docker that is there mounts it as it is" "docker run --rm --pull=never @default" "$(calls docker)" ||
    bad "exit $rc: $out"
rm -rf "$TMP/outside"

echo "an engine that runs:"
reset tools running made
out="$(verb -- download --x 2>&1)"; rc=$?
[[ -z "$(calls 'colima start')" && -z "$(calls 'colima ssh')" ]] && ok "it is not started again" || bad "colima: $(calls colima)"
lacks "...and nothing is said about it" "container engine" "$out"
[[ -z "$(grep '^docker' "$STUB_LOG" | grep -v "@$SOCK")" ]] && ok "every Docker call goes to its socket" ||
    bad "a call elsewhere: $(grep '^docker' "$STUB_LOG" | grep -v "@$SOCK")"
[[ "$(grep '^docker' "$STUB_LOG" | head -n 3 | cut -d' ' -f2-4 | tr '\n' '|')" == "volume rm -f|volume create wealthdb-active|image inspect --format|" ]] &&
    ok "the verb leaves its mark first: the volume wealthdb-active, made anew" ||
    bad "the first calls: $(grep '^docker' "$STUB_LOG" | head -n 3 | tr '\n' '|')"
reset tools running made
out="$(verb -- prune 2>&1)"
[[ -z "$(calls colima)" && -z "$(calls docker)" ]] && ok "a verb that runs no container asks for no engine" ||
    bad "prune asked: $(cat "$STUB_LOG")"

echo "an engine that does not run:"
reset tools
out="$(verb -- login 2>&1)"; rc=$?
[[ "$rc" == 0 ]] && ok "it is started, and the verb runs" || bad "exit $rc: $out"
has "...with one line, and no question" \
    "testcol: starting the container engine that runs this collector. The first start takes about a minute, a later one seconds." "$out"
lacks "...asking nothing" "[y/N]" "$out"
has "...the first time with its size, and never as the active context or in the ssh config" \
    "colima start --profile wealthdb --cpu 2 --memory 4 --disk 60 --activate=false --ssh-config=false" "$(calls colima)"
lacks "Colima's own lines stay out of a start that works" "line of Colima's" "$out"
has "the idle timer goes into the machine" "colima ssh --profile wealthdb -- sudo sh -s" "$(calls colima)"
timer="$(cat "$STATE/timer" 2>/dev/null)"
has "...waiting ten minutes" "echo 600 > /etc/wealthdb-idle-seconds" "$timer"
has "...then powering the machine off" "systemctl poweroff" "$timer"
has "...unless a container runs" 'docker ps -q' "$timer"
has "...or a verb left its mark since" "docker volume inspect -f '{{.CreatedAt}}' wealthdb-active" "$timer"
has "...as a timer that survives a restart" "systemctl enable --now wealthdb-idle.timer" "$timer"
lacks "nothing of this shell is left in it unexpanded" "ENGINE_" "$timer"
bash -n "$STATE/timer" 2>/dev/null && ok "what goes in is a script that parses" || bad "the timer's script does not parse"
has "the verb then runs in the engine" "docker run --rm --pull=never @$SOCK" "$(calls docker)"
[[ ! -e "$LOCK" ]] && ok "...and the start's lock is gone" || bad "the lock stays"
reset tools made
out="$(verb STUB_CFG_IDLE=3 -- login 2>&1)"
has "a profile that is made already starts as it is, without a size" \
    "colima start --profile wealthdb --activate=false --ssh-config=false" "$(calls colima)"
has "the config's idle minutes go into the timer" "echo 180 > /etc/wealthdb-idle-seconds" "$(cat "$STATE/timer")"
reset tools made
out="$(verb WEALTHDB_ENGINE_IDLE_MINUTES=0 WEALTHDB_ENGINE_PROFILE=other -- login 2>&1)"
has "0 minutes: a timer that never powers off" "echo 0 > /etc/wealthdb-idle-seconds" "$(cat "$STATE/timer")"
has "another profile's name is the one started" "colima start --profile other --cpu 2" "$(calls colima)"
reset tools
out="$(verb STUB_SSH_FAILS=1 -- login 2>&1)"; rc=$?
[[ "$rc" == 0 ]] && has "a machine that takes no timer still runs the verb" "docker run" "$(calls docker)" || bad "exit $rc: $out"
has "...saying that it stays up, and how to stop it" \
    "testcol: the container engine took no idle timer, so it stays up. Stop it with: colima stop --profile wealthdb" "$out"
reset tools made
out="$(verb WEALTHDB_ENGINE_IDLE_MINUTES=08 -- login 2>&1)"
has "minutes with a leading zero are read in base 10" "echo 480 > /etc/wealthdb-idle-seconds" "$(cat "$STATE/timer")"
reset tools
out="$(verb STUB_START_FAILS=1 -- login 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && ok "a start that fails stops the verb" || bad "exit $rc: $out"
has "...with Colima's last lines" "    the last line of Colima's" "$out"
has "...and how to make the engine anew" "    colima delete --profile wealthdb" "$out"
has "...which costs no data" "That removes the engine and the images it fetched, and no data." "$out"
[[ -z "$(calls docker)" ]] && ok "...and nothing is asked of Docker" || bad "docker: $(calls docker)"
[[ ! -e "$LOCK" ]] && ok "...and the lock is gone" || bad "the lock stays"
reset tools running made
out="$(verb STUB_DOWN=1 -- login 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && has "an engine that runs but does not answer stops the verb, naming its own remedy" \
    "testcol: the container engine does not answer. Run this again. If it fails again, remove the engine, and the next run makes it anew: colima delete --profile wealthdb" "$out" ||
    bad "exit $rc: $out"
lacks "...not the start of Colima's default profile" "colima start" "$out"

echo "the check of a source with no data yet (WEALTHDB_SETUP_PROBE=1):"
# probe ENV... : login --check so, and what the copy did for it.
probe() { out="$(verb WEALTHDB_SETUP_PROBE=1 "$@" -- login --check 2>&1)"; rc=$?; }
reset
probe
[[ "$rc" == 78 && "$out" == "testcol: not set up yet" ]] && ok "no Colima: no one signed in here, and nothing is asked" || bad "exit $rc: $out"
reset tools
probe
[[ "$rc" == 78 && -z "$(calls 'colima start')$(calls docker)" ]] && ok "an engine never made is not made for it" || bad "exit $rc: $(cat "$STUB_LOG")"
reset tools made
probe STUB_NO_IMAGE=1
[[ "$rc" == 78 && -z "$(calls 'docker pull')" ]] && ok "an image never fetched is not fetched for it" || bad "exit $rc: $(cat "$STUB_LOG")"
probe STUB_NO_IMAGE=1 WEALTHDB_CONTAINER_ENGINE=existing
[[ "$rc" == 78 && -z "$(calls 'docker pull')" ]] && ok "...nor into the Docker that is there" || bad "exit $rc: $(cat "$STUB_LOG")"
reset tools made
probe
[[ "$rc" == 0 ]] && has "with the image there, the engine starts and the session is asked for" "docker run" "$(calls docker)" ||
    bad "exit $rc: $out"
reset tools running made
out="$(verb TEST_TREE="$CHK" WEALTHDB_SETUP_PROBE=1 STUB_NO_IMAGE=1 -- login --check 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && has "a checkout, which fetches no image, says what is missing" "is not built yet" "$out" || bad "exit $rc: $out"

echo "Colima and Docker not installed:"
reset
out="$(verb -- login 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && ok "with no one to ask, the verb stops" || bad "exit $rc: $out"
[[ "$out" == "testcol runs in a container. That needs Colima and Docker, which Homebrew installs with:
    brew install colima docker
Run it, then run this again." ]] && ok "...naming the command, and nothing else" || bad "it says: $out"
[[ -z "$(calls brew)" ]] && ok "...and running none" || bad "brew ran: $(calls brew)"
reset docker
out="$(verb -- login 2>&1)"
has "only what is missing is named" "    brew install colima" "$out"
lacks "...and no more" "colima docker" "$out"
reset
out="$(verb WEALTHDB_SETUP_ASK=1 -- login <<<"n" 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && has "a person is asked first" "Run it now? [y/N]" "$out" || bad "exit $rc: $out"
[[ -z "$(calls brew)" ]] && ok "...and a no runs nothing" || bad "brew ran: $(calls brew)"
reset
out="$(verb WEALTHDB_SETUP_ASK=1 -- login <<<"y" 2>&1)"; rc=$?
[[ "$rc" == 0 ]] && ok "a yes installs them, and the verb goes on" || bad "exit $rc: $out"
has "...with the command that was shown" "brew install colima docker" "$(calls brew)"
has "...to the start" "colima start --profile wealthdb" "$(calls colima)"
has "...and the run" "docker run" "$(calls docker)"
reset
out="$(verb WEALTHDB_SETUP_ASK=1 STUB_BREW_FAILS=1 -- login <<<"y" 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && has "an install that fails stops the verb" "testcol: Homebrew could not install them." "$out" || bad "exit $rc: $out"

echo "an image fetch:"
reset tools running made
out="$(verb STUB_NO_IMAGE=1 STUB_PULL_S=1 WEALTHDB_ENGINE_AWAKE_S=0.2 -- login 2>&1)"; rc=$?
[[ "$rc" == 0 ]] && has "the image is fetched in the engine" "docker pull registry.example/owner/wealthdb-testcol@sha256" "$(calls docker)" ||
    bad "exit $rc: $out"
marks="$(awk '/^docker pull/ { p = 1 } /^docker image inspect/ && p { p = 0 } p && /^docker volume create/' "$STUB_LOG" | wc -l)"
[[ "$marks" -ge 2 ]] && ok "the mark is renewed while it runs ($((marks)) times in a second)" || bad "marks during the fetch: $marks"
before="$(grep -c '^docker volume create' "$STUB_LOG")"
sleep 0.6
[[ "$(grep -c '^docker volume create' "$STUB_LOG")" == "$before" ]] && ok "...and no more once it ended" || bad "marks go on after the fetch"
reset tools running made
began=$SECONDS
out="$(verb STUB_NO_IMAGE=1 WEALTHDB_ENGINE_AWAKE_S=20 -- login 2>&1)"
took=$((SECONDS - began))
[[ "$took" -lt 10 ]] && ok "...and whoever reads the verb's output does not wait for the next mark" || bad "the output stayed open for $took s"

echo "two wrappers at once:"
reset tools
mkdir -p "$LOCK"
( sleep 1; : > "$STATE/made"; : > "$STATE/running"; rmdir "$LOCK" ) &
out="$(verb -- login 2>&1)"; rc=$?
wait
[[ "$rc" == 0 ]] && ok "the second waits for the first one's start, then runs" || bad "exit $rc: $out"
has "...saying so" "testcol: waiting for another run to start the container engine." "$out"
[[ -z "$(calls 'colima start')" ]] && ok "...and starts nothing itself" || bad "it started: $(calls 'colima start')"
reset tools
mkdir -p "$LOCK"
sh -c 'exit 0' & gone=$!
wait "$gone"
echo "$gone" > "$LOCK/pid"
began=$SECONDS
out="$(verb -- login 2>&1)"; rc=$?
[[ "$rc" == 0 && $((SECONDS - began)) -lt 10 ]] && ok "a lock whose maker is gone is broken at once" ||
    bad "exit $rc after $((SECONDS - began)) s: $out"
has "...and the engine started" "colima start --profile wealthdb" "$(calls colima)"
[[ ! -e "$LOCK" ]] && ok "...and the lock let go" || bad "the lock stays"
# Root writes to any folder, so the case is a user's.
if [[ "$(id -u)" != 0 ]]; then
    reset tools
    chmod 555 "$H/.cache/wealthdb"
    began=$SECONDS
    verb -- login > "$TMP/unwritable" 2>&1 &
    job=$!
    # A wrapper that waits instead is stopped, so the case cannot hang.
    for _ in $(seq 100); do kill -0 "$job" 2>/dev/null || break; sleep 0.1; done
    pkill -f "$TMP/wrapper" 2>/dev/null
    wait "$job"; rc=$?
    out="$(cat "$TMP/unwritable")"
    chmod 755 "$H/.cache/wealthdb"
    [[ "$rc" == 2 && $((SECONDS - began)) -lt 10 ]] && ok "a cache folder that cannot be written stops the verb at once (2)" ||
        bad "exit $rc after $((SECONDS - began)) s: $out"
    has "...naming the folder" "testcol: cannot write to $H/.cache/wealthdb, where the lock for the container engine's start goes." "$out"
    lacks "...and waiting for no one" "waiting for another run" "$out"
fi
reset tools
verb STUB_START_S=1 -- login > "$TMP/stopped" 2>&1 &
job=$!
for _ in $(seq 50); do [[ -s "$LOCK/pid" ]] && break; sleep 0.1; done
holder="$(cat "$LOCK/pid" 2>/dev/null)"
[[ -n "$holder" ]] && ok "the wrapper that starts the engine notes its process in the lock" || bad "no process in the lock"
kill -TERM "$holder" 2>/dev/null
wait "$job"; rc=$?
[[ "$rc" == 143 ]] && ok "a wrapper stopped during the start exits 143" || bad "exit $rc: $(cat "$TMP/stopped")"
[[ ! -e "$LOCK" ]] && ok "...and lets the lock go" || bad "the lock stays"
[[ -z "$(calls 'docker run')" ]] && ok "...and runs nothing" || bad "it ran: $(calls 'docker run')"
# The start it left runs on: let it end before the next case.
for _ in $(seq 50); do [[ -e "$STATE/running" ]] && break; sleep 0.1; done

echo "wealthdb collect status:"
mkdir -p "$INST/bin" "$CHK/bin"
cp "$HERE/../../../bin/wealthdb-collect" "$INST/bin/"
cp "$HERE/../../../bin/wealthdb-collect" "$CHK/bin/"
mkdir -p "$NOLOCK/bin"
cp "$HERE/../../../bin/wealthdb-collect" "$NOLOCK/bin/"
status() {  # status [ENV...] -- [TREE]: wealthdb collect status in TREE (the installed copy)
    local -a env=()
    while [[ "$1" != -- ]]; do env+=("$1"); shift; done
    shift
    (
        export PATH="$BIN:$SYS" HOME="$H" XDG_CACHE_HOME="$H/.cache" \
            XDG_DATA_HOME="$H/.local/share" XDG_CONFIG_HOME="$H/.config" ${env[@]+"${env[@]}"}
        "${1:-$INST}/bin/wealthdb-collect" status 2>&1
    )
}
reset tools running made
out="$(status --)"; rc=$?
[[ "$rc" == 0 ]] && ok "an engine that runs: status 0" || bad "exit $rc: $out"
has "...naming the engine and its state" "Container engine: wealthdb's own (Colima profile wealthdb), running." "$out"
has "...and when it stops" "It starts with the next collector that needs it, and stops after 10 idle minutes." "$out"
has "...with the image of the lock, fetched" "  testcol        fetched" "$out"
has "...asked of the engine's own Docker" "docker image inspect registry.example/owner/wealthdb-testcol@sha256" "$(calls docker)"
[[ -z "$(grep '^docker' "$STUB_LOG" | grep -v "@$SOCK")" ]] && ok "...at its socket" || bad "a call elsewhere: $(calls docker)"
reset tools running made
out="$(STUB_NO_IMAGE=1 status --)"
has "an image not fetched yet says so" "  testcol        not yet" "$out"
reset tools made
out="$(status WEALTHDB_ENGINE_IDLE_MINUTES=0 --)"; rc=$?
[[ "$rc" == 0 ]] && has "an engine that is stopped" "Container engine: wealthdb's own (Colima profile wealthdb), stopped." "$out" || bad "exit $rc: $out"
has "...that never stops by itself, with 0 minutes" "and never stops by itself." "$out"
has "...lists no image" "Images: listed when the engine runs." "$out"
[[ -z "$(calls 'colima start')" && -z "$(calls 'docker')" ]] && ok "...and starts nothing" || bad "status started: $(cat "$STUB_LOG")"
reset tools
out="$(status --)"
has "an engine not made yet" "Container engine: wealthdb's own (Colima profile wealthdb), not made yet." "$out"
reset
out="$(status --)"; rc=$?
[[ "$rc" == 0 ]] && has "Colima and Docker not installed" "Container engine: wealthdb's own, not installed yet." "$out" || bad "exit $rc: $out"
has "...naming what the first collector asks to install" "brew install colima docker" "$out"
reset tools running made
rm "$CHK/images.lock"
out="$(status -- "$CHK")"
has "a checkout: the Docker of this computer" "Container engine: the Docker of this computer, answering." "$out"
lacks "...and without a lock, no images" "Images" "$out"
[[ -z "$(calls colima)" ]] && ok "...with Colima not asked" || bad "colima: $(calls colima)"
reset tools running made
out="$(status -- "$NOLOCK")"
has "a copy with no images.lock: the Docker of this computer" "Container engine: the Docker of this computer, answering." "$out"
[[ -z "$(calls colima)" && -z "$(calls launcher)" ]] && ok "...with neither Colima nor the setting asked" ||
    bad "asked: $(cat "$STUB_LOG")"
reset tools running made
out="$(status STUB_CFG_ENGINE=existing --)"
has "a copy whose config says existing: the Docker of this computer" "the Docker of this computer, answering." "$out"
has "...and the lock's images, from that Docker" "  testcol        fetched" "$out"
[[ -z "$(grep '^docker' "$STUB_LOG" | grep -v "@default")" ]] && ok "...at its usual socket" || bad "a call elsewhere: $(calls docker)"
reset running made
out="$(status STUB_CFG_ENGINE=existing --)"
has "...and no Docker at all" "Container engine: the Docker of this computer, not installed." "$out"

echo
summary "engine tests"
