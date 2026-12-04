#!/usr/bin/env bash
# Behaviour test of .github/retry.sh, which the workflows run their
# downloading steps under: a command that fails is run again, a few
# times and no more, and its status is the last run's. Nothing leaves
# the host.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"
unset RETRY_TRIES RETRY_NAME

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
R="$ROOT/.github/retry.sh"
# A command that fails its first FAILS runs, counted in a file, and
# notes each run's arguments.
cat > "$TMP/flaky" <<'STUB'
#!/usr/bin/env bash
n="$(cat "$COUNT" 2>/dev/null || echo 0)"
echo $((n + 1)) > "$COUNT"
printf '%s|' "$@" >> "$ARGS"; echo >> "$ARGS"
[ "$n" -ge "${FAILS:-0}" ] || exit "${STATUS:-1}"
STUB
chmod +x "$TMP/flaky"
export COUNT="$TMP/count" ARGS="$TMP/args" RETRY_S=0
run() {  # run FAILS [ENV...] -- ARGS...: retry.sh over the flaky command
    local fails="$1"
    shift
    local -a env=()
    while [[ "$1" != -- ]]; do env+=("$1"); shift; done
    shift
    rm -f "$COUNT" "$ARGS"
    env FAILS="$fails" ${env[@]+"${env[@]}"} "$R" "$TMP/flaky" "$@" 2>&1
}

echo "retry.sh:"
out="$(run 0 -- a "b c")"; rc=$?
[[ "$rc" == 0 && "$(cat "$COUNT")" == 1 ]] && ok "a command that works runs once" || bad "exit $rc after $(cat "$COUNT") runs: $out"
[[ -z "$out" ]] && ok "...and nothing is said" || bad "it said: $out"
[[ "$(cat "$ARGS")" == "a|b c|" ]] && ok "...with its arguments whole" || bad "arguments: $(cat "$ARGS")"
out="$(run 2 -- x)"; rc=$?
[[ "$rc" == 0 && "$(cat "$COUNT")" == 3 ]] && ok "one that fails twice is run a third time" || bad "exit $rc after $(cat "$COUNT") runs: $out"
has "...saying so each time, with the whole command" "retry: $TMP/flaky x failed (try 2 of 3); again in 0 s" "$out"
out="$(run 9 STATUS=7 -- x)"; rc=$?
[[ "$rc" == 7 && "$(cat "$COUNT")" == 3 ]] && ok "one that keeps failing stops after three runs, with its own status" ||
    bad "exit $rc after $(cat "$COUNT") runs: $out"
out="$(run 9 RETRY_TRIES=5 RETRY_NAME=fetch -- x)"; rc=$?
[[ "$(cat "$COUNT")" == 5 ]] && ok "RETRY_TRIES names another number of tries" || bad "$(cat "$COUNT") runs"
has "...and RETRY_NAME the word its lines start with" "fetch: $TMP/flaky x failed (try 4 of 5)" "$out"
out="$("$R" 2>&1)"; rc=$?
[[ "$rc" == 2 ]] && has "no command is a usage error" "usage: retry.sh CMD..." "$out" || bad "exit $rc: $out"
# The pause grows with the try: RETRY_S, then twice it.
out="$(run 2 RETRY_S=1 -- x)"
has "the first pause is RETRY_S" "again in 1 s" "$out"
has "...and the second twice it" "again in 2 s" "$out"
# Sourced, the file runs nothing and gives the function, which takes a
# shell function too.
out="$(bash -c '. "$1"; f() { echo "ran $*"; }; retry f one' sourcing "$R" 2>&1)"; rc=$?
[[ "$rc" == 0 && "$out" == "ran one" ]] && ok "sourced, it defines retry, which runs a function" || bad "exit $rc: $out"

echo "the workflows:"
# A test never runs under retry.sh: only steps that build or fetch do.
bad_lines="$(grep -nE 'retry\.sh .*( test( |$)| test-[a-z]|go test|pytest|wealthdb-test)' "$ROOT"/.github/workflows/*.yml || true)"
[[ -z "$bad_lines" ]] && ok "no workflow retries a test" || bad "a test under retry.sh: $bad_lines"
for wf in ci.yml release-check.yml; do
    grep -q 'retry\.sh' "$ROOT/.github/workflows/$wf" &&
        ok "$wf fetches under retry.sh" || bad "$wf runs no step under retry.sh"
done

echo
summary "ci retry tests"
