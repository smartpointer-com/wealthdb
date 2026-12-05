# Shared functions for the collector wrappers that run a collector's
# .py directly on a host venv rather than in a container — the pure
# host-venv collectors and the host-side subcommands of the hybrid
# ones. The host-venv analogue of wrapper-lib.sh: no Docker, no
# mounts — it resolves the secrets / data / silver paths the same way
# (paths-lib.sh) and runs the collector's own .py under its .venv.
#
# Caller must SET (before sourcing):
#   HERE         absolute path to the wrapper's own directory. Convention:
#                HERE="$(cd "$(dirname "$0")" && pwd)".
#   NAME         short collector name, e.g. "schwab-api".
# Caller MAY SET:
#   ENV_PREFIX   upper-snake env-var prefix, derived from NAME when unset
#                (see paths-lib.sh).
#
# In a checkout the .venv comes from `make build-<name>`. An installed
# copy has no Makefile; there a collector that needs packages gets an
# environment under the cache folder at its first run, from the wheels
# its requirements.lock pins (host_make_env).
#
# A host wrapper reads, in order:
#   host_begin VERB... -- "$@"   help, the verb check, the paths
#   host_source_env_file         where the collector takes a credential
#   case "$VERB" in ... esac     one host_run per verb; a `login` with
#                                no session calls host_login_probe,
#                                then prints its notice
#
# host_resolve_dirs "$@" POPULATES (for the caller):
#   SECRETS_DIR, DATA_DIR, SILVER_DB  — the resolved paths.
#   DEBUG_DIR                         — the host-side debug/trace cache
#                                       (only meaningful for a collector
#                                       that writes debug output).
#   FORWARD_ARGS                      — the args left after the dir flags
#                                       are consumed (pass to the .py).
#   SILVER_DB_GIVEN                   — 1 when --silver-db or
#                                       ${ENV_PREFIX}_SILVER_DB names the
#                                       silver DB, else 0.
#
# bash 3.2 compatibility: avoids namerefs / associative arrays.

_HOST_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# image-tag.sh for its path helpers (wealthdb_abs_path, wealthdb_shell_word,
# wealthdb_engine_paths) and the lock host_make_env waits on
# (wealthdb_build_lock): a host wrapper runs no image.
# shellcheck disable=SC1091
. "$(dirname "${BASH_SOURCE[0]}")/image-tag.sh"
# shellcheck disable=SC1091
. "$(dirname "${BASH_SOURCE[0]}")/envfile-lib.sh"
# shellcheck disable=SC1091
. "$(dirname "${BASH_SOURCE[0]}")/engine-mode.sh"
# shellcheck disable=SC1091
. "$(dirname "${BASH_SOURCE[0]}")/paths-lib.sh"
# shellcheck disable=SC1091
. "$(dirname "${BASH_SOURCE[0]}")/setup-lib.sh"

# host_python — the interpreter to run the collector's .py with: the
# collector's own .venv (built by `make build-<name>`), else the
# environment an installed copy made for it (HOST_ENV_PY, from
# host_make_env), else the Python ./configure recorded.
host_python() {
    if [[ -x "$HERE/.venv/bin/python" ]]; then
        echo "$HERE/.venv/bin/python"
    elif [[ -n "${HOST_ENV_PY:-}" ]]; then
        echo "$HOST_ENV_PY"
    else
        _host_base_python
    fi
}

# _host_base_python — the Python ./configure recorded, else the one on
# PATH.
_host_base_python() {
    wealthdb_tool "$_HOST_ROOT" PYTHON "$(command -v python3 || command -v python)"
}

# host_needs_packages — does the collector's requirements.txt name a
# package its scripts import? pytest is there for the tests alone.
host_needs_packages() {
    [[ -f "$HERE/requirements.txt" ]] || return 1
    [[ -n "$(grep -vE '^[[:space:]]*(#|$)' "$HERE/requirements.txt" |
        grep -vE '^[[:space:]]*pytest([^A-Za-z0-9_.-]|$)')" ]]
}

# host_without_venv — get a collector with no .venv ready to run. The
# shared library is found in the tree. One that needs only the standard
# library runs on the recorded Python; a copy installed with a prefix
# has no .venv. One that needs packages stops in a checkout, where its
# first import would have failed, and says how to build them. An
# installed copy has no Makefile and builds nothing, and makes the
# collector's environment instead (host_make_env).
host_without_venv() {
    [[ -x "$HERE/.venv/bin/python" ]] && return 0
    if host_needs_packages; then
        if [[ -f "$_HOST_ROOT/Makefile" ]]; then
            echo "$NAME: its Python packages are not installed. In a checkout, run: make build-$NAME" >&2
            exit 2
        fi
        host_make_env
    fi
    export PYTHONPATH="$_HOST_ROOT/shared/collectorkit${PYTHONPATH:+:$PYTHONPATH}"
}

# host_env_dir NAME — the folder of NAME's environment in an installed
# copy. It is a cache: removing it costs one fetch.
host_env_dir() {
    echo "${XDG_CACHE_HOME:-$HOME/.cache}/wealthdb/venv/$1"
}

# _host_env_target PY — this computer's section name in a
# requirements.lock, as PY sees it: macos-arm64-cp313,
# linux-x86_64-cp312.
_host_env_target() {
    "$1" -c 'import platform, sys
p = {"darwin": "macos"}.get(sys.platform, sys.platform)
m = platform.machine().lower().replace("amd64", "x86_64").replace("aarch64", "arm64")
print("%s-%s-cp%d%d" % ((p, m) + tuple(sys.version_info[:2])))'
}

# _host_env_section LOCK TARGET — TARGET's section of LOCK, its
# "[TARGET] SIZE" line first; nothing when LOCK has none.
_host_env_section() {
    awk -v t="[$2]" '$1 == t {f = 1; print; next} /^\[/ {f = 0} f && NF' "$1"
}

# _host_env_ready DIR SECTION — true when DIR holds an environment made
# from SECTION whose Python still starts. The stamp is written last, so
# an environment a stopped run left half made is none.
_host_env_ready() {
    [[ -f "$1/.stamp" && "$(cat "$1/.stamp")" == "$2" ]] &&
        "$1/bin/python" -c '' 2>/dev/null
}

# host_make_env — in an installed copy, set HOST_ENV_PY to the Python
# of this collector's environment, made first when it is missing, was
# made from another section of the lock, or its Python no longer
# starts. The wheels are the ones its requirements.lock pins for this
# platform and Python: pip takes no other file, builds nothing and
# resolves nothing, and each file is held to its SHA-256. A lock whose
# section for this computer changed, or another Python (an upgrade),
# makes the environment again. A lock that changed elsewhere keeps it.
# Two runs that find it missing make it once: the second waits for the
# first. One line says what is fetched, and how much. A computer the
# lock has no section for stops the verb with status 2, and so does a
# failed fetch.
host_make_env() {
    local py lock="$HERE/requirements.lock" target sec dir
    dir="$(host_env_dir "$NAME")"
    if [[ ! -f "$lock" ]]; then
        echo "$NAME: its Python packages are not installed, and this copy has no requirements.lock for them. Run this collector from a checkout." >&2
        exit 2
    fi
    py="$(_host_base_python)"
    target="$(_host_env_target "$py")" || {
        echo "$NAME: $py does not start, so its Python packages cannot be fetched." >&2
        exit 2
    }
    sec="$(_host_env_section "$lock" "$target")"
    if [[ -z "$sec" ]]; then
        echo "$NAME: its Python packages are locked for $(grep -o '^\[[^]]*\]' "$lock" | tr -d '[]' | paste -sd ' ' - | sed 's/ /, /g'), and this computer is $target. Run this collector from a checkout." >&2
        exit 2
    fi
    if ! _host_env_ready "$dir" "$sec"; then
        wealthdb_build_lock "$dir.lock" || exit 2
        if ! _host_env_ready "$dir" "$sec"; then
            echo "$NAME: fetching its Python packages ($(head -n 1 <<<"$sec" | cut -d' ' -f2-)), once." >&2
            rm -rf "$dir"
            mkdir -p "$(dirname "$dir")"
            if ! "$py" -m venv "$dir" >&2; then
                echo "$NAME: $py could not make an environment in $dir." >&2
                exit 2
            fi
            tail -n +2 <<<"$sec" > "$dir/requirements.txt"
            if ! "$dir/bin/python" -m pip install --quiet --disable-pip-version-check \
                --no-deps --only-binary=:all: --require-hashes -r "$dir/requirements.txt" >&2; then
                echo "$NAME: its Python packages could not be fetched. Check the network, then run this again." >&2
                exit 2
            fi
            if ! "$dir/bin/python" -m pip check >&2; then
                echo "$NAME: the packages of $lock do not fit together on $target." >&2
                exit 2
            fi
            printf '%s\n' "$sec" > "$dir/.stamp"
        fi
        exec 9>&-
    fi
    HOST_ENV_PY="$dir/bin/python"
}

# host_env_status — print, for `wealthdb collect status`, each collector
# of an installed copy that fetches Python packages, and whether its
# environment is made. A checkout builds its .venv with make and prints
# nothing.
host_env_status() {
    local py target lock name sec state
    [[ -f "$_HOST_ROOT/Makefile" ]] && return 0
    set -- "$_HOST_ROOT"/collectors/*/requirements.lock
    [[ -f "$1" ]] || return 0
    py="$(_host_base_python)"
    target="$(_host_env_target "$py" 2>/dev/null)" || target=
    echo "Python packages, fetched once at a collector's first run:"
    for lock; do
        name="$(basename "$(dirname "$lock")")"
        sec=
        [[ -z "$target" ]] || sec="$(_host_env_section "$lock" "$target")"
        if [[ -z "$sec" ]]; then
            state="none for ${target:-this Python}"
        elif _host_env_ready "$(host_env_dir "$name")" "$sec"; then
            state=fetched
        else
            state="not yet"
        fi
        printf '  %-14s %s\n' "$name" "$state"
    done
}

# host_resolve_dirs VERB [args...] — resolve the secrets / data / silver
# paths by the precedence of paths-lib.sh. The dir flags among args are
# consumed and the rest land in FORWARD_ARGS. SILVER_DB defaults to
# <data-dir>/<name>.db. VERB is the subcommand being run: a --silver-db
# on a verb that does not read the silver DB exits 2.
#
# DEBUG_DIR comes from collector_default_paths, like wrapper-lib.sh's
# HOST_DEBUG, so a hybrid collector's halves name one dir. Unlike
# DATA_DIR it is NOT created — a debug dir that does not exist
# means no debug output was ever written, which `prune` treats as a no-op.
host_resolve_dirs() {
    collector_default_paths
    collector_parse_dir_flags "${1:-}" "${@:2}"
    FORWARD_ARGS=("${FORWARD_ARGS[@]:1}")
    [[ -z "$SILVER_DB" ]] && SILVER_DB="$DATA_DIR/$NAME.db"
    mkdir -p "$DATA_DIR"
    # Same reasoning as the Docker wrappers: per-collector, owner-only.
    chmod 700 "$DATA_DIR"
}

# host_begin VERB... -- [ARGS...] — the start of a host wrapper. With no
# ARGS, or help / --help / -h as the first, print the wrapper's banner and
# exit 0. A first arg that is none of the VERBs exits 2, before any
# directory is made or any env file read. Otherwise set VERB to it,
# resolve the paths of the rest (host_resolve_dirs) and run the setup
# check (setup_check), which stops a verb that signs in when a
# credential is missing.
host_begin() {
    local -a verbs=()
    while [[ "$1" != -- ]]; do
        verbs+=("$1")
        shift
    done
    shift
    VERB="${1:-help}"
    [[ $# -gt 0 ]] && shift
    case "$VERB" in
        -h|--help|help)
            host_print_banner "${BASH_SOURCE[1]}"
            exit 0
            ;;
    esac
    local v known=0
    for v in "${verbs[@]}"; do
        [[ "$VERB" == "$v" ]] && known=1
    done
    if [[ $known == 0 ]]; then
        local IFS='|'
        echo "$NAME: unknown command '$VERB' (expected: ${verbs[*]})" >&2
        exit 2
    fi
    host_resolve_dirs "$VERB" "$@"
    setup_check host "$SECRETS_DIR" "$VERB" ${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}
    setup_arm_next "$VERB" ${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}
}

# host_run SCRIPT [ARGS...] — exec the collector's SCRIPT on its
# interpreter (host_python) with ARGS, then FORWARD_ARGS. ARGS name the
# resolved paths, so a flag in FORWARD_ARGS overrides them (argparse
# last-wins). PYTHON_COLORS=0 keeps the help free of color (AGENTS.md
# §6), which Python 3.14's argparse would add at a terminal.
host_run() {
    local py script="$1"
    shift
    host_without_venv
    py="$(host_python)"
    export PYTHON_COLORS=0
    setup_exec "$py" "$HERE/$script" "$@" ${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}
}

# host_login_probe SCRIPT [ARGS...] — the session probe in the `login`
# of a collector with no session to mint. With --check among
# FORWARD_ARGS, host_run SCRIPT ARGS: the script probes the credential or
# the source. Returns otherwise, and the caller prints its notice. The
# notice is never this call's stdin, so SCRIPT reads the wrapper's own.
host_login_probe() {
    if host_has_flag --check ${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}; then
        host_run "$@"
    fi
}

# host_print_banner FILE — print FILE's leading comment banner (every
# line after the shebang up to the first line of code) as help, so the
# help text is the file's own header whatever its length.
#
# The banner names the data folder's default as the default config has
# it, $XDG_DATA_HOME/wealthdb. In a setup of its own (wealthdb -c FILE
# collect) that is FILE's folder, so the banner names that folder
# instead, as the setup texts do (_setup_text). Joined by hand, as there.
host_print_banner() {
    local line out
    _setup_own_root
    while IFS= read -r line; do
        if [[ -n "$_S_OWN_ROOT" ]]; then
            out=""
            while [[ "$line" == *'$XDG_DATA_HOME/wealthdb'* ]]; do
                out="$out${line%%\$XDG_DATA_HOME/wealthdb*}${_S_OWN_ROOT%/}"
                line="${line#*\$XDG_DATA_HOME/wealthdb}"
            done
            line="$out$line"
        fi
        printf '%s\n' "$line"
    done < <(awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "$1")
}

# host_has_flag FLAG ARGS... — true when FLAG is one of ARGS.
host_has_flag() {
    local flag="$1" a
    shift
    for a; do
        [[ "$a" == "$flag" ]] && return 0
    done
    return 1
}

# host_source_env_file [FILE] — source $SECRETS_DIR/<FILE>.env, so the
# credential env vars are set before the .py runs. FILE defaults to the
# collector's NAME. A collector that reads another source's credential
# names that source's file (refdata: finra). ${PREFIX}_ENV_FILE names
# another path. PREFIX is ENV_PREFIX for the collector's own file, else
# FILE in upper snake case (FINRA_ENV_FILE). The file is checked with
# `bash -n`, then sourced with every assignment exported. A missing file
# is fine. One that does not parse is skipped with a warning, and its
# error output is dropped, since it may quote a secret. The file wins
# over the environment, which changes nothing when an orchestrator
# already sourced the same file.
host_source_env_file() {
    local name="$NAME" prefix="$ENV_PREFIX" var f
    if [[ -n "${1:-}" ]]; then
        name="$1"
        prefix="$(collector_env_prefix "$name")"
    fi
    var="${prefix}_ENV_FILE"
    f="${!var:-$SECRETS_DIR/$name.env}"
    [[ -f "$f" ]] || return 0
    wealthdb_source_bash "$f" ||
        echo "${NAME}: env file $f has a bash syntax error; not sourcing it" >&2
}
