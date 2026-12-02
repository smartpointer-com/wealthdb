#!/usr/bin/env bash
# Behaviour test of angellist's `login --check` (its entrypoint.sh): the
# exit status says what the probe found.
#   - a session cookie the server accepts: 0;
#   - no session cookie, or one the server rejects: 1;
#   - a saved profile that cannot be read, or a probe that cannot tell:
#     3, no verdict, and the server is not asked when the profile cannot
#     be read;
#   - a plain `login` opens Firefox for a sign-in in each case but the
#     first.
# The entrypoint runs as in test_argv_golden.sh: a BASH_ENV `source`
# loads the real entrypoint-lib.sh with its file commands and its
# displays stubbed. A `python3` stub notes each script and exits with
# STUB_EXTRACT for extract_cookies.py and STUB_PROBE for download.py.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"
REPO="$(cd "$HERE/../../.." && pwd -P)"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

BIN="$TMP/bin"
mkdir -p "$BIN" "$TMP/home"
cat > "$BIN/python3" <<'STUB'
#!/usr/bin/env bash
script="$(basename "$1")"
echo "python3 $script" >> "$STUB_LOG"
case "$script" in
    extract_cookies.py) exit "${STUB_EXTRACT:-0}" ;;
    download.py) exit "${STUB_PROBE:-0}" ;;
esac
STUB
printf '#!/bin/sh\necho firefox >> "$STUB_LOG"\n' > "$BIN/firefox"
chmod +x "$BIN/python3" "$BIN/firefox"

cat > "$TMP/bashenv.sh" <<'EOF'
source() {
    if [ "${1:-}" = /opt/entrypoint-lib.sh ]; then
        mkdir() { :; }; rm() { :; }; ln() { :; }
        builtin source "$REALLIB"
        unset -f mkdir rm ln
        start_xvfb() { :; }
        start_x11vnc() { :; }
    else
        builtin source "$@"
    fi
}
EOF

# login [ENV...] -- ARGS...: the entrypoint's login ARGS with ENV, its
# output, then "rc=N"; the stub's calls are in $TMP/log.
login() {
    local -a env=()
    while [[ "$1" != -- ]]; do env+=("$1"); shift; done
    shift
    : > "$TMP/log"
    env -i PATH="$BIN:/usr/bin:/bin" HOME="$TMP/home" LC_ALL=C TMPDIR="$TMP" \
        STUB_LOG="$TMP/log" BASH_ENV="$TMP/bashenv.sh" \
        REALLIB="$REPO/shared/images/entrypoint-lib.sh" ${env[@]+"${env[@]}"} \
        bash "$REPO/collectors/angellist/entrypoint.sh" login "$@" < /dev/null 2>&1
    echo "rc=$?"
}
calls() { tr '\n' '|' < "$TMP/log"; }

echo "login --check:"
out="$(login -- --check)"
has "a session the server accepts: 0" "rc=0" "$out"
out="$(login STUB_EXTRACT=6 -- --check)"
has "no session cookie: 1" "rc=1" "$out"
[[ "$(calls)" != *download.py* ]] && ok "...and the server is not asked" || bad "calls: $(calls)"
out="$(login STUB_PROBE=1 -- --check)"
has "a cookie the server rejects: 1" "rc=1" "$out"
out="$(login STUB_EXTRACT=3 -- --check)"
has "a profile that cannot be read: 3" "rc=3" "$out"
has "...saying it is no verdict" "login --check: the saved profile could not be read (exit 3) — no verdict." "$out"
[[ "$(calls)" != *download.py* ]] && ok "...and the server is not asked" || bad "calls: $(calls)"
out="$(login STUB_PROBE=3 -- --check)"
has "a probe that cannot tell: 3" "rc=3" "$out"
[[ "$(calls)" != *firefox* ]] && ok "no check opens Firefox" || bad "calls: $(calls)"

echo "login:"
out="$(login --)"
has "a session the server accepts: no sign-in" "rc=0" "$out"
[[ "$(calls)" != *firefox* ]] && ok "...and no Firefox" || bad "calls: $(calls)"
for stub in STUB_EXTRACT=6 STUB_EXTRACT=3 STUB_PROBE=1; do
    out="$(login "$stub" --)"
    [[ "$(calls)" == *firefox*"python3 extract_cookies.py|" ]] &&
        ok "$stub: Firefox for a sign-in, then its cookies lifted" || bad "$stub: calls: $(calls)"
done

echo
summary "angellist login --check tests"
