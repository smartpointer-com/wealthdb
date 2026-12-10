#!/usr/bin/env bash
# Behavior test of bin/wealthdb-refresh under a stub launcher that
# records every call and answers as each case asks:
#   - each collector's declaration decides its run: one with no download
#     is only loaded; one whose download signs in is never checked, and
#     runs only at a terminal; one that signs in on a trusted device runs
#     at a terminal with the person, else with no terminal; every other
#     one is checked first;
#   - a ready one is downloaded and loaded, then `load -a`; one whose
#     download reads gold runs after it, with a second `load -a`; then
#     the dashboards' refresh when they are on;
#   - the ones that need a person run first at a terminal, each announced
#     (Enter, or s to skip), and are skipped and named without one, with
#     --unattended and with --dry-run; the rest never gets the terminal;
#   - one whose download is skipped or fails is loaded all the same,
#     unless it is not set up;
#   - a collector of several logins downloads the ready ones and names
#     the others;
#   - a check with no verdict, a collector not set up, and a check that
#     does not answer are skipped and named; any other check status fails;
#   - each collector that downloaded and loaded is deduplicated at the end;
#   - a sign-in that needs a person again, with no one there, is named in
#     a last list, and makes the run 4;
#   - a failed step fails the run (1), a short download or a skip that is
#     no one's choice makes it 4, a usage error 2, Ctrl-C 130;
#   - --dry-run, --lookback, --no-web and named collectors.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"
R="$ROOT/bin/wealthdb-refresh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
STUB="$TMP/wealthdb"
cat > "$STUB" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
up() { printf '%s' "$1" | tr 'a-z-' 'A-Z_'; }
case "$1 $2" in
    "config-env refresh")
        if [ -n "${STUB_ENV_RC:-}" ]; then echo "wealthdb: Not set up yet. Run: wealthdb config" >&2; exit "$STUB_ENV_RC"; fi
        cat "$STUB_LIST"; exit 0 ;;
    "config-env web") echo "WEALTHDB_WEB_ENABLED=${STUB_WEB:-1}"; exit 0 ;;
    "load -a") exit "${STUB_GOLD:-0}" ;;
    "web refresh") exit "${STUB_WEB_REFRESH:-0}" ;;
    "mcp restart") exit "${STUB_MCP_RESTART:-0}" ;;
    "collect dedup") exit "${STUB_DEDUP:-0}" ;;
    "collect describe")
        if [ -n "${STUB_DESCRIBE_RC:-}" ]; then echo "describe: no declaration" >&2; exit "$STUB_DESCRIBE_RC"; fi
        shift 2
        for n in "$@"; do
            awk -v n="$n" '$1 == n { printf "{\"name\": \"%s\", \"unattended\": %s, \"window\": %s, \"reads_gold\": %s, \"trusted_device\": %s}\n", $1, $2, $3, $4, $5 }' "$STUB_SPECS"
        done
        exit 0 ;;
    collect\ *)
        name="$2" verb="$3"
        if [ "$verb" = login ] && [ "${4:-}" = --check ]; then key="CHECK_$(up "$name")${6:+_$(up "$6")}"
        else key="$(up "$verb")_$(up "$name")"; fi
        if [ -t 0 ]; then echo "$name $verb tty" >> "$STUB_LOG.tty"; fi
        if [ -n "${WEALTHDB_SETUP_NEXT:-}" ]; then echo "$name $verb next=$WEALTHDB_SETUP_NEXT" >> "$STUB_LOG.tty"; fi
        nap="STUB_SLEEP_$key"
        if [ -n "${!nap:-}" ]; then sleep "${!nap}" & echo "$!" > "$STUB_LOG.pid"; wait; fi
        if [ -n "${STUB_LOGLINES:-}" ]; then
            echo "2026-01-02 03:04:05,678 ERROR $name.login: the token was refused."
            echo "2026-01-02 03:04:05,999 INFO $name.login: probe done"
        else
            echo "$name: $verb said its last line"
        fi
        rc="STUB_$key"
        exit "${!rc:-0}" ;;
esac
EOF
chmod +x "$STUB"
LIST="$TMP/list"
cat > "$LIST" <<'EOF'
WEALTHDB_COLLECTOR='ready' WEALTHDB_START='login' WEALTHDB_ITEMS=''
WEALTHDB_COLLECTOR='person' WEALTHDB_START='login' WEALTHDB_ITEMS=''
WEALTHDB_COLLECTOR='quiet' WEALTHDB_START='login' WEALTHDB_ITEMS=''
WEALTHDB_COLLECTOR='signs' WEALTHDB_START='login' WEALTHDB_ITEMS=''
WEALTHDB_COLLECTOR='trust' WEALTHDB_START='login' WEALTHDB_ITEMS=''
WEALTHDB_COLLECTOR='paper' WEALTHDB_START='login' WEALTHDB_ITEMS=''
WEALTHDB_COLLECTOR='plaid' WEALTHDB_START='link --item {item}' WEALTHDB_ITEMS='first second'
WEALTHDB_COLLECTOR='wanted' WEALTHDB_START='login' WEALTHDB_ITEMS=''
EOF
# name, unattended, window, reads_gold, trusted_device: as
# `wealthdb collect describe`.
SPECS="$TMP/specs"
cat > "$SPECS" <<'EOF'
ready true "bounded" false false
person true "bounded" false false
quiet true "bounded" false false
signs false "bounded" false false
trust false "bounded" false true
paper false null false false
plaid true "bounded" false false
wanted true "full" true false
EOF
export WEALTHDB_ENTRY="$STUB" STUB_LIST="$LIST" STUB_SPECS="$SPECS" STUB_LOG="$TMP/log"
export STUB_CHECK_PERSON=1 STUB_CHECK_QUIET=3 STUB_CHECK_PLAID_SECOND=1
unset WEALTHDB_PROGRAM WEALTHDB_COLLECT WEALTHDB_SETUP_NEXT

reset_log() { : > "$STUB_LOG"; : > "$STUB_LOG.tty"; rm -f "$STUB_LOG.pid"; }
# refresh ARGS...: the run's output (blanks squeezed) and status, with no
# terminal.
refresh() { reset_log; out="$(python3 "$R" "$@" < /dev/null 2>&1 | tr -s ' ')"; rc="${PIPESTATUS[0]}"; }
calls() { tr '\n' '|' < "$STUB_LOG"; }
check_rc() { [ "$rc" = "$2" ] && ok "$1" || bad "$1 (exit $rc: $out)"; }

echo "a run with no terminal:"
refresh
check_rc "a check with no verdict makes the run 4" 4
# The checks run side by side, in any order; every one comes before any
# download, and none is of a collector whose download signs in.
first_dl="$(grep -n ' download' "$STUB_LOG" | head -n 1 | cut -d: -f1)"
last_check="$(grep -n 'login --check' "$STUB_LOG" | tail -n 1 | cut -d: -f1)"
[ "$(grep -c 'login --check' "$STUB_LOG")" = 6 ] && [ "${last_check:-0}" -lt "${first_dl:-0}" ] &&
    ok "every collector that has a session is checked first" || bad "the checks: $(calls)"
lacks "one whose download signs in is never checked" "collect signs login" "$(calls)"
lacks "...nor downloaded" "collect signs download" "$(calls)"
lacks "one on a trusted device is not checked" "collect trust login" "$(calls)"
lacks "one with no download is neither checked nor downloaded" "collect paper download" "$(calls)"
has "a login of several is checked on its own" "collect plaid login --check --item second|" "$(calls)"
has "the ready ones and the trusted one download, the ready login alone; every one loads, one skipped too; gold" \
    "collect ready download|collect trust download|collect plaid download --item first|collect ready load|collect person load|collect quiet load|collect signs load|collect trust load|collect paper load|collect plaid load|load -a|" "$(calls)"
has "one whose download reads gold runs after, with gold again, then dedup, then the dashboards" \
    "load -a|collect wanted download|collect wanted load|load -a|collect dedup --source ready --min-age-hours 0|collect dedup --source trust --min-age-hours 0|collect dedup --source plaid --min-age-hours 0|collect dedup --source wanted --min-age-hours 0|config-env web|web refresh|" "$(calls)"
lacks "one with no download is not deduplicated" "dedup --source paper" "$(calls)"
lacks "...nor one that was not downloaded" "dedup --source person" "$(calls)"
lacks "the one that needs a person is not signed in" "collect person login|" "$(calls)"
lacks "...nor downloaded" "collect person download" "$(calls)"
[ ! -s "$STUB_LOG.tty" ] && ok "no step gets a terminal" || bad "a step got the terminal: $(cat "$STUB_LOG.tty")"
has "it is named with the command for a terminal" \
    "person skipped the sign-in needs you: person: login said its last line. At a terminal, run: wealthdb refresh person" "$out"
has "so is the one whose download signs in" "signs skipped its download signs in. At a terminal, run: wealthdb refresh signs" "$out"
has "no verdict, with what the check said" "quiet skipped no verdict: quiet: login said its last line" "$out"
has "the one with no download is loaded" "paper loaded" "$out"
has "the login to renew is named with its command" \
    "plaid loaded the login second needs renewing: plaid: login said its last line. Run: wealthdb collect plaid link --item second" "$out"
has "the summary names gold, merged twice" "gold loaded (load -a, and again after the collectors that read gold)" "$out"
has "...and the dashboards" "dashboards refreshed" "$out"
has "...and dedup" "dedup done for 4 collector(s)" "$out"
has "a last list names what needs a person again" "refresh: these need a person to sign in again" "$out"
has "...the lapsed session" "person the sign-in needs you: person: login said its last line." "$(sed -n '/need a person to sign in again/,$p' <<<"$out")"
has "...and the login to renew" "plaid the login second needs renewing" "$(sed -n '/need a person to sign in again/,$p' <<<"$out")"
lacks "...not the one that always needs a terminal" "signs " "$(sed -n '/need a person to sign in again/,$p' <<<"$out")"

echo "--unattended:"
STUB_CHECK_QUIET=0 refresh --unattended
check_rc "a session that lapsed makes it 4" 4
lacks "...and no login runs" "login|" "$(calls)"
lacks "...nor the download of one that signs in" "collect signs download" "$(calls)"
has "...but its load does" "collect signs load|" "$(calls)"
has "the one on a trusted device downloads" "collect trust download|" "$(calls)"
[ ! -s "$STUB_LOG.tty" ] && ok "...with no terminal" || bad "a step got the terminal: $(cat "$STUB_LOG.tty")"
refresh --unattended ready trust paper
check_rc "with no lapsed sign-in it is 0" 0
lacks "...and no last list" "need a person to sign in again" "$out"
STUB_DOWNLOAD_TRUST=6 refresh --unattended trust
check_rc "a trusted device whose trust lapsed makes it 4" 4
has "...named in the last list" "trust its sign-in needs a person again: its credentials or its device trust have lapsed. At a terminal, run: wealthdb refresh trust" "$(sed -n '/need a person to sign in again/,$p' <<<"$out")"
has "...and what it has is loaded" "collect trust download|collect trust load|load -a|" "$(calls)"

echo "--dry-run:"
STUB_CHECK_QUIET=0 refresh --dry-run
check_rc "a dry run names a lapsed session too, so it is 4" 4
has "it asks each ready collector for its dry run" "collect ready download --dry-run|" "$(calls)"
lacks "...and loads nothing" " load|" "$(calls)"
lacks "...nor gold" "load -a" "$(calls)"
lacks "...nor runs the one whose dry run signs in" "collect signs" "$(calls)"
lacks "...nor the one on a trusted device" "collect trust" "$(calls)"
has "...and says why" "signs skipped its download signs in, a dry run too. At a terminal, run: wealthdb refresh signs" "$out"
lacks "...and dedups nothing" "dedup" "$(calls)"
lacks "...and restarts no server" "mcp restart" "$(calls)"
has "the one with no download has no dry run" "paper dry run it has no download" "$out"

echo "at a terminal:"
# attended ANSWERS [INTERRUPT] ARGS...: the run under a pseudo-terminal,
# ANSWERS (comma-separated) typed at each prompt in turn, and Ctrl-C sent
# once the output holds INTERRUPT (empty: none). A run that asks more
# than it is answered fails after 30 s instead of hanging.
attended() {
    reset_log
    out="$(python3 - "$R" "$@" <<'PY'
import os, pty, select, signal, sys
r, answers, stop_at, args = sys.argv[1], sys.argv[2].split(","), sys.argv[3].encode(), sys.argv[4:]
pid, fd = pty.fork()
if pid == 0:
    os.execvp(sys.executable, [sys.executable, r, *args])
out, i, stopped = b"", 0, False
while True:
    ready, _, _ = select.select([fd], [], [], 30)
    if not ready:
        os.kill(pid, signal.SIGKILL)
        sys.stdout.write(out.decode(errors="replace") + "\n[no output for 30 s]")
        sys.exit(99)
    try:
        chunk = os.read(fd, 4096)
    except OSError:
        break
    if not chunk:
        break
    out += chunk
    if out.count(b"s to skip: ") > i and i < len(answers):
        os.write(fd, (answers[i] + "\n").encode())
        i += 1
    if stop_at and not stopped and stop_at in out:
        os.write(fd, b"\x03")
        stopped = True
_, status = os.waitpid(pid, 0)
sys.stdout.write(out.decode(errors="replace"))
sys.exit(os.waitstatus_to_exitcode(status))
PY
)"
    rc=$?
    out="$(printf '%s' "$out" | tr -d '\r' | tr -s ' ')"
}
STUB_CHECK_QUIET=0 STUB_CHECK_PLAID_SECOND=0 attended ",," ""
check_rc "a person signs in, and the run is 0" 0
has "the one whose check said so is asked" "person: the sign-in needs you. Its check said: person: login said its last line." "$out"
has "the one whose download signs in is asked" "signs: its download signs in, and may ask you for a code or a push." "$out"
has "so is the one on a trusted device" "trust: its download signs in on a trusted device, and asks for a code only if the trust has lapsed." "$out"
has "...each signed in, then downloaded, before the ready ones" \
    "collect person login|collect person download|collect signs login|collect signs download|collect trust login|collect trust download|collect ready download|" "$(calls)"
has "the sign-in and its download keep the terminal" "person login tty" "$(cat "$STUB_LOG.tty")"
has "..." "signs download tty" "$(cat "$STUB_LOG.tty")"
lacks "the ready ones get none" "ready download tty" "$(cat "$STUB_LOG.tty")"
has "the setup's own next steps stay quiet" "person login next=0" "$(cat "$STUB_LOG.tty")"
has "then the run says the rest needs no one" "every sign-in is done; the rest needs no one" "$out"
STUB_CHECK_QUIET=0 STUB_CHECK_PLAID_SECOND=0 attended "s,s,s" ""
check_rc "s skips them, and the run is 0" 0
lacks "...and none is signed in" "login|" "$(calls)"
has "...and each is named" "person skipped skipped at the prompt. At a terminal, run: wealthdb refresh person" "$out"
lacks "...and no sign-in is said to be done" "every sign-in is done" "$out"
has "...and each is loaded" "collect person load|" "$(calls)"
lacks "...nor named as needing a person again" "need a person to sign in again" "$out"
STUB_LOGIN_PERSON=1 attended "" "" person
check_rc "a sign-in that fails fails the run" 1
has "...and is named" "person failed login exit 1" "$out"
lacks "...and nothing of it downloads" "collect person download" "$(calls)"
has "...and what it has is loaded" "collect person login|collect person load|load -a|" "$(calls)"
STUB_LOGIN_PERSON=78 attended "" "" person
check_rc "a sign-in of a collector not set up makes it 4" 4
has "...and names the setup" "person skipped not set up. Run: wealthdb config banks" "$out"
lacks "...and it is not loaded" "collect person load" "$(calls)"
STUB_SLEEP_DOWNLOAD_READY=30 attended "" "refresh: ready download" ready
check_rc "Ctrl-C stops the run with 130" 130
has "...and says so" "refresh: stopped" "$out"
has "...and still prints the summary" "refresh: summary" "$out"
lacks "...with no traceback" "Traceback" "$out"

echo "checks:"
STUB_CHECK_READY=2 refresh ready
check_rc "a check that fails otherwise (Docker down) fails the run" 1
has "...with what it said" "ready failed check exit 2: ready: login said its last line" "$out"
lacks "...and nothing downloads" "download" "$(calls)"
has "...and what it has is loaded" "collect ready load|load -a|" "$(calls)"
STUB_CHECK_READY=6 refresh ready
check_rc "a check that says a person has to sign in makes it 4" 4
has "...named in the last list" "ready the sign-in needs you: ready: login said its last line. At a terminal, run: wealthdb refresh ready" "$(sed -n '/need a person to sign in again/,$p' <<<"$out")"
STUB_CHECK_READY=1 STUB_LOGLINES=1 refresh ready
has "a check's verdict is its last error, without the log's time and level" \
    "ready skipped the sign-in needs you: the token was refused. At a terminal, run: wealthdb refresh ready" "$out"
STUB_CHECK_READY=78 refresh ready
check_rc "a collector not set up makes it 4" 4
has "...and is named" "ready skipped not set up: ready: login said its last line" "$out"
lacks "...and not loaded" "collect ready load" "$(calls)"
# A check that does not answer: the timeout is a second, and the check's
# whole process group ends with it.
reset_log
started=$SECONDS
out="$(STUB_SLEEP_CHECK_READY=30 python3 - "$R" ready <<'PY' 2>&1
import importlib.machinery, importlib.util, sys
sys.dont_write_bytecode = True  # leaves no __pycache__ in bin/
loader = importlib.machinery.SourceFileLoader("refresh", sys.argv[1])
m = importlib.util.module_from_spec(importlib.util.spec_from_loader("refresh", loader))
sys.modules["refresh"] = m
loader.exec_module(m)
m.CHECK_TIMEOUT_S, m.STOP_GRACE_S = 1, 1
sys.exit(m.main(sys.argv[2:]))
PY
)"
rc=$?
took=$((SECONDS - started))
out="$(printf '%s' "$out" | tr -s ' ')"
check_rc "a check that does not answer makes it 4" 4
[ "$took" -lt 15 ] && ok "...and the run goes on at once" || bad "the run waited ${took} s for the check"
has "...and is named" "ready skipped no verdict: its check did not answer within 1 s" "$out"
pid="$(cat "$STUB_LOG.pid" 2>/dev/null)"
[ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null && ok "...and what it started is stopped" || bad "the check's child still runs ($pid)"

echo "downloads and loads:"
STUB_DOWNLOAD_READY=1 refresh ready
check_rc "a failed download fails the run" 1
has "...and is named" "ready failed download exit 1" "$out"
has "...and what it has is loaded" "collect ready download|collect ready load|load -a|" "$(calls)"
lacks "...and not deduplicated" "collect dedup" "$(calls)"
STUB_DOWNLOAD_READY=4 refresh ready
check_rc "a short download makes it 4" 4
has "...and it is loaded all the same" "collect ready download|collect ready load|load -a|" "$(calls)"
STUB_DOWNLOAD_READY=6 refresh ready
check_rc "a download that says a person has to sign in makes it 4" 4
has "...named with the command for a terminal" \
    "ready skipped its sign-in needs a person again: its credentials or its device trust have lapsed. At a terminal, run: wealthdb refresh ready" "$out"
has "...and what it has is loaded" "collect ready load|load -a|" "$(calls)"
STUB_DOWNLOAD_READY=78 refresh ready
check_rc "a download not set up makes it 4" 4
lacks "...and it is not loaded" "collect ready load" "$(calls)"
STUB_LOAD_READY=1 refresh ready paper
check_rc "a failed load fails the run" 1
has "...and is named" "ready failed load exit 1" "$out"
has "...and the others still reach gold" "collect paper load|load -a|" "$(calls)"
STUB_LOAD_READY=1 refresh ready
lacks "nothing loaded: no load -a" "load -a" "$(calls)"
STUB_LOAD_PERSON=1 refresh person
check_rc "a failed load of one that was skipped fails the run" 1
has "...with why it was skipped, in the last list too" \
    "person failed load exit 1; the sign-in needs you: person: login said its last line. At a terminal, run: wealthdb refresh person" "$out"
has "..." "person load exit 1; the sign-in needs you" "$(sed -n '/need a person to sign in again/,$p' <<<"$out")"
STUB_CHECK_QUIET=0 STUB_GOLD=1 refresh
check_rc "a failed load -a fails the run" 1
has "...and is named" "gold failed (load -a exit 1)" "$out"
lacks "...and the dashboards are not refreshed" "web refresh" "$(calls)"
STUB_WEB_REFRESH=1 refresh ready
check_rc "a failed dashboards' refresh fails the run" 1
has "...and is named" "dashboards failed (web refresh exit 1)" "$out"
STUB_DEDUP=1 refresh ready
check_rc "a failed dedup fails the run" 1
has "...and is named" "dedup failed for ready (exit 1)" "$out"
refresh ready
has "an MCP server on an older engine is restarted last" "web refresh|mcp restart --if-outdated|" "$(calls)"
lacks "...and one that needed nothing is not named" "mcp server" "$out"
STUB_MCP_RESTART=1 refresh ready
check_rc "a failed restart fails the run" 1
has "...and is named" "mcp server failed to restart (mcp restart exit 1)" "$out"

echo "flags:"
STUB_CHECK_QUIET=0 refresh --lookback 1y --no-web
has "--lookback reaches every download" "collect ready download --lookback 1y|" "$(calls)"
lacks "--no-web refreshes no dashboards" "web refresh" "$(calls)"
STUB_CHECK_QUIET=0 STUB_WEB=0 refresh
lacks "dashboards that are off are not refreshed" "web refresh" "$(calls)"
refresh ready
check_rc "a named collector alone" 0
lacks "...and no other is checked" "collect person" "$(calls)"
refresh nobody
check_rc "a collector the config does not read is a usage error" 2
has "...naming what it reads" "the config reads no data of nobody" "$out"
reset_log
out="$(python3 "$R" -h 2>&1)"
has "-h explains each flag" "nothing waits for a person" "$out"
has "...and the exit status" "stopped with Ctrl-C" "$out"
out="$(FORCE_COLOR=1 python3 "$R" -h 2>&1)"
lacks "...in no color, even where color is forced" $'\033[' "$out"
STUB_DESCRIBE_RC=2 refresh ready
check_rc "a declaration that cannot be read stops the run" 1
has "...saying why" "describe: no declaration" "$out"

echo "a setup of its own:"
STUB_CHECK_QUIET=0 WEALTHDB_PROGRAM='wealthdb -c "/x/my try/wealthdb.cfg"' \
    WEALTHDB_COLLECT='wealthdb -c "/x/my try/wealthdb.cfg" collect' refresh
has "its commands name its config" 'At a terminal, run: wealthdb -c "/x/my try/wealthdb.cfg" refresh person' "$out"
has "...so does a login's" 'Run: wealthdb -c "/x/my try/wealthdb.cfg" collect plaid link --item second' "$out"

echo "a config not set up yet:"
STUB_ENV_RC=2 refresh
check_rc "is the engine's usage error" 2
[ "$out" = "wealthdb: Not set up yet. Run: wealthdb config" ] && ok "...in the engine's own words" || bad "the message: $out"

echo "a config that reads no bank yet:"
: > "$LIST"
refresh
check_rc "is no failure" 0
has "...and names the setup" "Run: wealthdb config banks" "$out"

summary "refresh tests"
