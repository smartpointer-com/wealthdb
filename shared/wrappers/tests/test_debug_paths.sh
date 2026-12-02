#!/usr/bin/env bash
# Behaviour test of wrapper_map_debug_paths: a `--screenshot-dir` names a
# folder inside the container, which sees only the debug folder at
# /debug. A host path inside it maps onto /debug, a path under /debug
# stays, and any other folder is refused with the folder to use.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home"
DEBUG="$HOME/.cache/wealthdb/debug/testcol"
mkdir -p "$DEBUG/kept" "$TMP/elsewhere"

# map [HAS_DEBUG] ARGS...: the mapped args one per line, then "rc=N",
# with stderr after them.
map() {
    local has="$1"
    shift
    (
        NAME=testcol; ENV_PREFIX=TESTCOL; HAS_DEBUG="$has"
        # shellcheck disable=SC1091
        source "$HERE/../wrapper-lib.sh"
        HOST_DEBUG="$DEBUG"
        wrapper_map_debug_paths "$@"
        rc=$?
        printf '%s\n' ${DEBUG_ARGS[@]+"${DEBUG_ARGS[@]}"}
        echo "rc=$rc"
    ) 2>&1
}
check() { if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1 (got '$2', want '$3')"; fi; }
line() { printf '%s\n' "$@"; }

echo "--screenshot-dir:"
check "a host path inside the debug folder maps onto /debug" \
    "$(map 1 download --screenshot-dir "$DEBUG/run1" --debug)" \
    "$(line download --screenshot-dir /debug/run1 --debug rc=0)"
check "...in the =DIR form too" "$(map 1 --screenshot-dir="$DEBUG/kept/")" \
    "$(line --screenshot-dir=/debug/kept rc=0)"
check "...and the folder itself is /debug" "$(map 1 --screenshot-dir "$DEBUG")" \
    "$(line --screenshot-dir /debug rc=0)"
check "a ~ path is read from the home folder" \
    "$(map 1 --screenshot-dir '~/.cache/wealthdb/debug/testcol/s')" \
    "$(line --screenshot-dir /debug/s rc=0)"
check "a relative path is read from the current folder" \
    "$(cd "$DEBUG" && map 1 --screenshot-dir kept/x)" \
    "$(line --screenshot-dir /debug/kept/x rc=0)"
check "...and one that starts with ./ and does not exist yet" \
    "$(cd "$DEBUG" && map 1 --screenshot-dir ./new)" \
    "$(line --screenshot-dir /debug/new rc=0)"
check "a path under /debug stays" "$(map 1 --screenshot-dir /debug/a)" \
    "$(line --screenshot-dir /debug/a rc=0)"

out="$(map 1 download --screenshot-dir "$TMP/elsewhere")"
has "another folder is refused" "rc=1" "$out"
has "...naming the debug folder" "$DEBUG on this computer" "$out"
has "...and how to move it" "TESTCOL_DEBUG_DIR moves it" "$out"
has "a folder with .. in it is refused" "rc=1" \
    "$(map 1 --screenshot-dir "$DEBUG/../../x")"
check "without a debug folder the args pass unchanged" \
    "$(map 0 --screenshot-dir "$TMP/elsewhere")" \
    "$(line --screenshot-dir "$TMP/elsewhere" rc=0)"

echo
summary "debug path tests"
