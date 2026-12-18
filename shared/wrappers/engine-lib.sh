# shellcheck shell=bash
# engine-lib.sh — the container engine of an installed copy on a Mac. A
# collector that runs in a container needs a Docker that answers, and a
# person who installed wealthdb with Homebrew may have none and know
# none. So an installed copy on a Mac keeps an engine of its own: a
# Colima profile named `wealthdb`, a small virtual machine that holds
# nothing but the collectors' images. wrapper-lib.sh sources this file.
#
#   - The wrapper starts the engine before a verb that needs a
#     container, and says so in one line. Nothing is asked.
#   - Every Docker call of the wrapper then goes to that engine
#     (DOCKER_HOST). The Docker context a person works with stays as it
#     is, and so does their ssh config.
#   - The engine stops itself: a timer inside the machine powers it off
#     when no container has run, and no verb has begun, for
#     ENGINE_IDLE_MIN minutes. A verb's beginning is a mark the wrapper
#     leaves in the engine (engine_mark).
#   - Colima or Docker missing: at a terminal the wrapper shows the
#     command that installs them, asks, and runs it. Without a terminal
#     it names the command and stops.
#
# A checkout, an installed copy on Linux, and an image no images.lock
# pins (wrapper-lib.sh, _wrapper_engine) use the Docker that answers,
# and so does a copy whose wealthdb.cfg says so:
#
#   "containers": {"engine": "existing", "idle_minutes": 10}
#
# `engine` is "own" (the default) or "existing". `idle_minutes` is the
# time the own engine stays up with nothing to do (10); 0 never stops
# it. WEALTHDB_CONTAINER_ENGINE and WEALTHDB_ENGINE_IDLE_MINUTES name
# either for one run, ahead of the config. WEALTHDB_ENGINE_PROFILE
# names another Colima profile than `wealthdb`, and
# WEALTHDB_ENGINE_AWAKE_S the seconds between two marks of a fetch (60).
#
# Caller must SET: NAME (the collector), _WRAPPER_ROOT (the tree).
# engine_ensure also needs setup-lib.sh sourced first (setup_can_prompt,
# _setup_colors, _setup_paint) and image-tag.sh (wealthdb_shell_word);
# engine_resolve and engine_status need nothing more.
# bash 3.2 compatibility: no namerefs or associative arrays.

ENGINE_PROFILE="${WEALTHDB_ENGINE_PROFILE:-wealthdb}"
# The machine's size: one browser collector takes up to 2 GiB.
ENGINE_CPUS=2
ENGINE_MEMORY_GIB=4
ENGINE_DISK_GIB=60
# The Docker volume whose creation time is the mark of a verb's beginning.
ENGINE_MARK=wealthdb-active

# engine_resolve — set ENGINE_KIND to `own` for an installed copy on a
# Mac with an images.lock whose setting is not `existing`, else to
# `existing`, and ENGINE_IDLE_MIN to the minutes an own engine stays up
# idle. A setting that is neither word, or minutes that are no whole
# number, stop the wrapper with status 2.
engine_resolve() {
    ENGINE_KIND=existing ENGINE_IDLE_MIN=10
    [[ ! -f "$_WRAPPER_ROOT/Makefile" && -f "$_WRAPPER_ROOT/images.lock" &&
        "$(uname -s)" == Darwin ]] || return 0
    local kind="${WEALTHDB_CONTAINER_ENGINE:-}" idle="${WEALTHDB_ENGINE_IDLE_MINUTES:-}" out line rc=0
    if [[ -z "$kind" || ( "$kind" == own && -z "$idle" ) ]]; then
        # The engine is the one reader of wealthdb.cfg. A config that is
        # not written or not finished yet (status 2) sets nothing here.
        # Nor does one the engine refuses (status 1), which is named.
        out="$("$_WRAPPER_ROOT/wealthdb/wealthdb" ${WEALTHDB_CONFIG:+-c "$WEALTHDB_CONFIG"} \
            config-env containers 2>/dev/null)" || rc=$?
        if [[ "$rc" == 1 ]]; then
            echo "$NAME: wealthdb.cfg is not valid, so its \"containers\" block is not read. Check it with: ${WEALTHDB_PROGRAM:-wealthdb} config validate" >&2
        fi
        while IFS= read -r line; do
            case "$line" in
                WEALTHDB_CONTAINERS_ENGINE=*) : "${kind:=${line#*=}}" ;;
                WEALTHDB_CONTAINERS_IDLE_MINUTES=*) : "${idle:=${line#*=}}" ;;
            esac
        done <<< "$out"
    fi
    case "${kind:=own}" in
        own | existing) ;;
        *)  echo "$NAME: the container engine is \"own\" or \"existing\", not \"$kind\"." >&2
            exit 2 ;;
    esac
    case "${idle:=10}" in
        '' | *[!0-9]*)
            echo "$NAME: the engine's idle minutes are a whole number, not \"$idle\"." >&2
            exit 2 ;;
    esac
    # In base 10: bash reads a leading zero as octal.
    ENGINE_KIND="$kind" ENGINE_IDLE_MIN="$((10#$idle))"
}

# _engine_socket — print the Docker socket of the profile, as Colima
# states it, when the profile runs. Fails when it does not, or Colima is
# not there.
_engine_socket() {
    local sock
    sock="$(colima status --profile "$ENGINE_PROFILE" --json 2>/dev/null |
        sed -n 's/.*"docker_socket":"\([^"]*\)".*/\1/p')"
    [[ -n "$sock" ]] && printf '%s\n' "$sock"
}

# _engine_tools — stop, with status 2, unless Colima and Docker are
# installed. At a terminal the command that installs what is missing is
# shown and run on a yes; a no, or no terminal, leaves the command to
# the person.
_engine_tools() {
    local -a missing=()
    command -v colima >/dev/null 2>&1 || missing+=(colima)
    command -v docker >/dev/null 2>&1 || missing+=(docker)
    [[ ${#missing[@]} -gt 0 ]] || return 0
    local cmd="brew install ${missing[*]}" answer=
    _setup_colors
    {
        echo "$NAME runs in a container. That needs Colima and Docker, which Homebrew installs with:"
        echo "    $(_setup_paint 36 "$cmd")"
    } >&2
    if setup_can_prompt && command -v brew >/dev/null 2>&1; then
        printf 'Run it now? [y/N] ' >&2
        read -r answer || true
        if [[ "$answer" == y || "$answer" == yes ]]; then
            if brew install "${missing[@]}" >&2; then return 0; fi
            echo "$NAME: Homebrew could not install them. Its own message is above." >&2
            exit 2
        fi
    fi
    echo "Run it, then run this again." >&2
    exit 2
}

# _engine_timer — put the idle timer into the machine: a script, the
# seconds it waits, and a systemd timer that runs it twice a minute.
# They stay on the machine's disk, and writing them again changes
# nothing. A machine that takes none of it still runs the verb.
_engine_timer() {
    colima ssh --profile "$ENGINE_PROFILE" -- sudo sh -s >/dev/null 2>&1 <<EOF || \
        echo "$NAME: the container engine took no idle timer, so it stays up. Stop it with: colima stop --profile $ENGINE_PROFILE" >&2
set -e
echo $((ENGINE_IDLE_MIN * 60)) > /etc/wealthdb-idle-seconds
cat > /usr/local/sbin/wealthdb-idle <<'SH'
#!/bin/sh
# Power this machine off when, for the seconds in
# /etc/wealthdb-idle-seconds, no container has run and no wealthdb verb
# has begun. A verb's beginning is the creation time of the Docker
# volume $ENGINE_MARK. 0 seconds never powers off.
idle="\$(cat /etc/wealthdb-idle-seconds 2>/dev/null)"
[ "\${idle:-0}" -gt 0 ] 2>/dev/null || exit 0
stamp=/run/wealthdb-idle.stamp
[ -e "\$stamp" ] || touch "\$stamp"
if [ -n "\$(docker ps -q 2>/dev/null)" ]; then touch "\$stamp"; exit 0; fi
last="\$(stat -c %Y "\$stamp")"
mark="\$(docker volume inspect -f '{{.CreatedAt}}' $ENGINE_MARK 2>/dev/null)" &&
    mark="\$(date -d "\$mark" +%s 2>/dev/null)" && [ "\$mark" -gt "\$last" ] && last="\$mark"
[ \$(( \$(date +%s) - last )) -lt "\$idle" ] || systemctl poweroff
SH
chmod 755 /usr/local/sbin/wealthdb-idle
cat > /etc/systemd/system/wealthdb-idle.service <<'UNIT'
[Unit]
Description=Power off when wealthdb has had nothing to run for a while
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/wealthdb-idle
UNIT
cat > /etc/systemd/system/wealthdb-idle.timer <<'UNIT'
[Unit]
Description=Look twice a minute whether wealthdb is idle
[Timer]
OnBootSec=30
OnUnitActiveSec=30
AccuracySec=1
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now wealthdb-idle.timer
EOF
}

# _engine_made — is the profile made, whether it runs or not?
_engine_made() {
    colima list 2>/dev/null | awk -v p="$ENGINE_PROFILE" '$1 == p { found = 1 } END { exit !found }'
}

# _engine_start — start the profile, which makes it the first time, and
# put the idle timer in. Colima's own lines print only when it fails,
# and the start then returns 1.
_engine_start() {
    local out
    local -a size=()
    # The size is given once, when the profile is made: a person who
    # gave it another keeps theirs.
    if ! _engine_made; then
        size=(--cpu "$ENGINE_CPUS" --memory "$ENGINE_MEMORY_GIB" --disk "$ENGINE_DISK_GIB")
    fi
    echo "$NAME: starting the container engine that runs this collector. The first start takes about a minute, a later one seconds." >&2
    # --activate=false, --ssh-config=false: the Docker context and the
    # ssh config of the person stay as they are.
    if ! out="$(colima start --profile "$ENGINE_PROFILE" ${size[@]+"${size[@]}"} \
        --activate=false --ssh-config=false 2>&1)"; then
        {
            echo "$NAME: the container engine did not start. Colima's last lines:"
            printf '%s\n' "$out" | tail -n 5 | sed 's/^/    /'
            echo "Run this again. If it fails again, remove the engine, and the next run makes it anew:"
            echo "    colima delete --profile $ENGINE_PROFILE"
            echo "That removes the engine and the images it fetched, and no data."
        } >&2
        return 1
    fi
    _engine_timer
}

# engine_mark — leave the mark of a verb's beginning in the engine: the
# volume $ENGINE_MARK, made anew. The machine reads its creation time on
# its own clock. Nothing depends on the mark being made.
engine_mark() {
    [[ "${ENGINE_KIND:-}" == own ]] || return 0
    docker volume rm -f "$ENGINE_MARK" >/dev/null 2>&1 || true
    docker volume create "$ENGINE_MARK" >/dev/null 2>&1 || true
}

# engine_awake_start, engine_awake_stop — while something long runs with
# no container (an image fetch), renew the mark every minute, so the
# idle timer does not take the machine away under it. The loop holds
# neither output: its sleep outlives the stop, and whoever reads this
# verb's output through a pipe would wait for it.
engine_awake_start() {
    ENGINE_AWAKE=
    [[ "${ENGINE_KIND:-}" == own ]] || return 0
    ( while sleep "${WEALTHDB_ENGINE_AWAKE_S:-60}"; do engine_mark; done ) >/dev/null 2>&1 &
    ENGINE_AWAKE=$!
}
engine_awake_stop() {
    [[ -n "${ENGINE_AWAKE:-}" ]] || return 0
    kill "$ENGINE_AWAKE" 2>/dev/null || true
    wait "$ENGINE_AWAKE" 2>/dev/null || true
    ENGINE_AWAKE=
}

# engine_ensure — before a verb that needs a container, once
# engine_resolve has run: with an engine of its own, see that Colima and
# Docker are installed, start the profile unless it runs, point this
# wrapper's Docker calls at it, and leave the mark. With `existing` it
# does nothing: the wrapper then says what is wrong when no Docker
# answers. Two wrappers that find the engine down at once start it once:
# the second waits for the first, and says so.
engine_ensure() {
    [[ "${ENGINE_KIND:-}" == own ]] || return 0
    _engine_tools
    local sock lock pid waited=0 told=
    if ! sock="$(_engine_socket)"; then
        lock="${XDG_CACHE_HOME:-$HOME/.cache}/wealthdb/engine-start.lock"
        mkdir -p "$(dirname "$lock")"
        # The lock is a folder that holds its maker's process id. Its
        # maker gone, or five minutes past, which cover a first start on
        # a slow line, the lock is one left behind and is broken.
        until mkdir "$lock" 2>/dev/null; do
            if sock="$(_engine_socket)"; then break; fi
            # No lock, and none can be made: no other run holds it.
            if [[ ! -e "$lock" && ! -w "$(dirname "$lock")" ]]; then
                echo "$NAME: cannot write to $(wealthdb_shell_word "$(dirname "$lock")"), where the lock for the container engine's start goes." >&2
                exit 2
            fi
            pid="$(cat "$lock/pid" 2>/dev/null)" || pid=
            if [[ "$waited" -ge 300 ]] || { [[ -n "$pid" ]] && ! kill -0 "$pid" 2>/dev/null; }; then
                rm -rf "$lock"
                waited=0
                continue
            fi
            if [[ -z "$told" ]]; then
                echo "$NAME: waiting for another run to start the container engine." >&2
                told=1
            fi
            sleep 2
            waited=$((waited + 2))
        done
        if [[ -z "$sock" ]]; then
            # This wrapper holds the lock, and lets it go when it is
            # stopped too. Another may have started the engine just
            # before the lock was free.
            _ENGINE_LOCK="$lock"
            trap '_engine_unlock; exit 130' INT
            trap '_engine_unlock; exit 143' TERM
            trap '_engine_unlock; exit 129' HUP
            echo "$$" > "$lock/pid"
            _engine_socket >/dev/null || _engine_start || { _engine_unlock; exit 2; }
            _engine_unlock
            sock="$(_engine_socket)" || {
                echo "$NAME: the container engine started, but Colima names no Docker socket for it." >&2
                exit 2
            }
        fi
    fi
    export DOCKER_HOST="$sock"
    engine_mark
}

# _engine_unlock — let go of the start's lock, and of the traps that
# let it go when the wrapper is stopped.
_engine_unlock() {
    rm -rf "$_ENGINE_LOCK"
    trap - INT TERM HUP
}

# engine_status — print, for `wealthdb collect status`, the container
# engine this copy runs its collectors in and its state, then each
# image of the copy's images.lock as fetched or not. It starts nothing:
# an own engine that does not run lists no images.
engine_status() {
    local sock= state lock="$_WRAPPER_ROOT/images.lock" name ref rest entries
    if [[ "$ENGINE_KIND" == own ]]; then
        if ! command -v colima >/dev/null 2>&1 || ! command -v docker >/dev/null 2>&1; then
            echo "Container engine: wealthdb's own, not installed yet."
            echo "  The first collector that runs in a container asks to install it: brew install colima docker"
            return 0
        fi
        if sock="$(_engine_socket)"; then
            state=running
        elif _engine_made; then
            state=stopped
        else
            state="not made yet"
        fi
        echo "Container engine: wealthdb's own (Colima profile $ENGINE_PROFILE), $state."
        if [[ "$ENGINE_IDLE_MIN" -gt 0 ]]; then
            echo "  It starts with the next collector that needs it, and stops after $ENGINE_IDLE_MIN idle minutes."
        else
            echo "  It starts with the next collector that needs it, and never stops by itself."
        fi
    elif ! command -v docker >/dev/null 2>&1; then
        echo "Container engine: the Docker of this computer, not installed."
    elif docker info >/dev/null 2>&1; then
        echo "Container engine: the Docker of this computer, answering."
    else
        echo "Container engine: the Docker of this computer, not answering."
    fi
    [[ -f "$lock" ]] || return 0
    if [[ "$ENGINE_KIND" == own && "$state" != running ]]; then
        echo "Images: listed when the engine runs."
        return 0
    fi
    echo "Images, fetched once at a collector's first run:"
    # Read whole before the first line prints (host_print_banner says why).
    entries="$(sed -e 's/#.*//' "$lock")"
    while read -r name ref rest; do
        [[ -n "$name" && "$ref" == *@sha256:* ]] || continue
        if DOCKER_HOST="${sock:-${DOCKER_HOST:-}}" docker image inspect "$ref" >/dev/null 2>&1; then
            printf '  %-14s fetched\n' "$name"
        else
            printf '  %-14s not yet\n' "$name"
        fi
    done <<< "$entries"
}
