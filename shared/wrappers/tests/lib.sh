# Shared helpers for the wrapper tests. A test sources this file; it is
# not a test itself (the Makefile runs only test_*.sh).

PASS=0
FAIL=0

# The wrappers under test run the container engine, whatever ./configure
# recorded for this checkout (engine-mode.sh). A test of the native
# engine names a record of its own.
export WEALTHDB_BUILD_CONFIG=/dev/null
# No ambient config reaches a wrapper, nor the words a setup of its own
# prints its commands with, nor a real data or secrets root: every case
# runs the default config and its own folders unless it names others.
unset WEALTHDB_CONFIG WEALTHDB_COLLECT WEALTHDB_PROGRAM WEALTHDB_DATA_ROOT WEALTHDB_SECRETS_DIR
# No real token reaches a stand-in of GitHub or of a registry: a release
# test names the token it tests.
unset GHCR_TOKEN RELEASE_TOKEN WEALTHDB_GITHUB_TOKEN_FILE
# No test starts a container engine. An installed copy on a Mac would
# start one of its own (engine-lib.sh): every case uses the Docker of
# its stand-in instead, but the engine's own test, which names the
# setting and brings stand-ins for Colima and Homebrew too.
export WEALTHDB_CONTAINER_ENGINE=existing

ok()  { PASS=$((PASS+1)); echo "  ok   $1"; }
bad() { FAIL=$((FAIL+1)); echo "  FAIL $1"; }

# has DESC NEEDLE TEXT: TEXT contains NEEDLE, which may be several lines.
# lacks is the opposite.
has()   { if [[ "$3" == *"$2"* ]]; then ok "$1"; else bad "$1 (no '$2' in: $3)"; fi; }
lacks() { if [[ "$3" == *"$2"* ]]; then bad "$1 ('$2' in: $3)"; else ok "$1"; fi; }

# has_item DESC ITEM ARGV: ARGV, one item per line, holds ITEM as a whole
# item. The failure message prints ARGV on one line.
has_item() {
    if grep -qxF -- "$2" <<<"$3"; then ok "$1"; else bad "$1 (no '$2' in: $(printf '%s ' $3))"; fi
}
lacks_item() {
    if grep -qxF -- "$2" <<<"$3"; then bad "$1 ('$2' in: $(printf '%s ' $3))"; else ok "$1"; fi
}

# The verbs every collector answers, named in its help or not.
FLEET_VERBS="login download load prune"

# verbs: the verbs a help text names, then the fleet's, one per line.
# A verb line is indented by two spaces and holds one verb or several
# joined by `|`. Then comes the end of the line, or a description after
# two spaces or one before a capital, or an `[args]` or a flag before
# it.
verbs() {
    { sed -nE 's/^  ([a-z][a-z0-9_-]*( ?\| ?[a-z][a-z0-9_-]*)*)( {2,}[^ ].*| [A-Z].*| \[[^]]*\]( +[^ ].*)?| --?[a-z][a-z-]*( [A-Z]+)?( {2,}[^ ].*)?)?$/\1/p' |
        tr '|' '\n' | tr -d ' '; printf '%s\n' $FLEET_VERBS; } | awk 'NF && $0 != "help" && !seen[$0]++'
}

# summary LABEL: prints the tally and fails when any case failed. It is
# the last command of a test, so its status is the test's.
summary() {
    echo "$1: $PASS passed, $FAIL failed"
    [ "$FAIL" -eq 0 ]
}

# stub_docker DIR: writes a fake `docker` into DIR. It answers `ps` with
# no container and `image inspect` with an image's id, so a wrapper
# finds its image, starts nothing and exits 0. With STUB_NO_IMAGE it
# holds no image, and with STUB_DOWN it is a Docker that does not
# answer. When STUB_LOG names a file, each call is appended to
# it: "docker", then the argv one item per line, then, for each `-e NAME`
# that passes a name only, the value NAME holds in the stub's
# environment, since that value is what would reach the container.
stub_docker() {
    mkdir -p "$1"
    cat > "$1/docker" <<'STUB'
#!/usr/bin/env bash
if [ -n "${STUB_LOG:-}" ]; then
    {
        echo docker
        if [ $# -gt 0 ]; then printf '  %s\n' "$@"; fi
        prev=
        for a in "$@"; do
            if [ "$prev" = -e ] && [[ "$a" != *=* ]]; then
                echo "  [env] $a=${!a-<unset>}"
            fi
            prev="$a"
        done
    } >> "$STUB_LOG"
fi
if [ -n "${STUB_DOWN:-}" ]; then
    echo "failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct and if the daemon is running" >&2
    echo "a second line of Docker's" >&2
    exit 1
fi
if [ "${1:-}" = image ]; then
    if [ -n "${STUB_NO_IMAGE:-}" ]; then
        echo "Error response from daemon: No such image: ${*: -1}" >&2
        exit 1
    fi
    echo sha256:stub
fi
exit 0
STUB
    chmod +x "$1/docker"
}

# stub_uname DIR: writes a fake `uname` into DIR, so a message that
# depends on the system reads the same wherever the test runs: it names
# a Mac (Darwin), or the system in STUB_OS. Any other question goes to
# the real one.
stub_uname() {
    mkdir -p "$1"
    cat > "$1/uname" <<'STUB'
#!/bin/sh
case "$*" in
    "" | -s) echo "${STUB_OS:-Darwin}" ;;
    *) exec /usr/bin/uname "$@" ;;
esac
STUB
    chmod +x "$1/uname"
}

# sandbox_env DIR: keeps a wrapper away from the live tree. It unsets the
# data and secrets roots and the TESTCOL_* dir overrides, and points the
# XDG data, cache and config dirs into DIR.
sandbox_env() {
    unset WEALTHDB_DATA_ROOT WEALTHDB_SECRETS_DIR \
        TESTCOL_DATA_DIR TESTCOL_SECRETS_DIR TESTCOL_SILVER_DB \
        TESTCOL_DEBUG_DIR TESTCOL_ENV_FILE
    export XDG_DATA_HOME="$1/xdgdata"
    export XDG_CACHE_HOME="$1/xdgcache"
    export XDG_CONFIG_HOME="$1/xdgconfig"
}
