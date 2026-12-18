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
#     does not answer are skipped and named; any other check status fails,
#     with all the check printed, and its cause in the summary;
#   - each collector that downloaded and loaded is deduplicated at the end;
#   - a sign-in that needs a person again, with no one there, is named in
#     a last list, and makes the run 4;
#   - a failed step fails the run (1), a short download or a skip that is
#     no one's choice makes it 4, a usage error 2, Ctrl-C 130: a sign-in
#     at a terminal that ends with 130 too, and a step it stops gets a
#     grace to clean up;
#   - a source with no data yet is listed, collected with its first run's
#     other commands, then its whole history, and loaded at once; the
#     accounts show before the next sign-in; with no terminal it is only
#     named; one whose first download is long signs in last;
#   - a public source is downloaded with no check first;
#   - a step of a first run that fails ends that source's run, which stays
#     on the last list; one that came back short, or failed and left a run
#     to load, says what reads the rest;
#   - --dry-run, --lookback, --no-web, --start and named collectors; a
#     mistyped --lookback and a Python older than 3.10 stop it at once.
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
    "init ") : > "$STUB_GOLD_DB"; echo "init: made it"; exit "${STUB_INIT:-0}" ;;
    "load -a")
        echo "load: the rows"
        if [ -n "${STUB_GOLD_WARNS:-}" ]; then echo "load: warning: $STUB_GOLD_WARNS" >&2; fi
        exit "${STUB_GOLD:-0}" ;;
    "holdings accounts") echo "the accounts"; exit 0 ;;
    "web refresh")
        echo "web: refreshed"
        if [ -n "${STUB_WEB_WARNS:-}" ]; then echo "web: warning: $STUB_WEB_WARNS" >&2; fi
        exit "${STUB_WEB_REFRESH:-0}" ;;
    "web start") exit "${STUB_WEB_START:-0}" ;;
    "mcp start") exit "${STUB_MCP_START:-0}" ;;
    "mcp restart") exit "${STUB_MCP_RESTART:-0}" ;;
    "collect dedup") exit "${STUB_DEDUP:-0}" ;;
    "collect describe")
        if [ -n "${STUB_DESCRIBE_RC:-}" ]; then echo "describe: no declaration" >&2; exit "$STUB_DESCRIBE_RC"; fi
        shift 2
        if [ -n "${STUB_SLEEP_DESCRIBE:-}" ]; then sleep "$STUB_SLEEP_DESCRIBE" & echo "$!" > "$STUB_LOG.pid"; wait; fi
        for n in "$@"; do
            awk -v n="$n" '$1 == n { printf "{\"name\": \"%s\", \"unattended\": %s, \"window\": %s, \"reads_gold\": %s, \"trusted_device\": %s, \"first_run\": %s, \"files\": %s, \"session\": \"%s\", \"first_run_minutes\": %s}\n", $1, $2, $3, $4, $5, ($6 ? "[" $6 "]" : "[]"), ($7 ? "[" $7 "]" : "[]"), ($8 ? $8 : "token"), ($9 ? $9 : 0) }' FS='|' "$STUB_SPECS"
        done
        exit 0 ;;
    collect\ *)
        name="$2" verb="$3"
        if [ "$verb" = login ] && [ "${4:-}" = --check ]; then key="CHECK_$(up "$name")${6:+_$(up "$6")}"
        else key="$(up "$verb")_$(up "$name")"; fi
        if [ -t 0 ]; then echo "$name $verb tty" >> "$STUB_LOG.tty"; fi
        echo "$name $verb next=${WEALTHDB_SETUP_NEXT:-} probe=${WEALTHDB_SETUP_PROBE:-}" >> "$STUB_LOG.env"
        # A step with clean-up to do on Ctrl-C, which ignores SIGTERM.
        if [ -n "${STUB_CLEANUP_S:-}" ]; then
            trap 'sleep "$STUB_CLEANUP_S"; echo "$name $verb cleaned up" >> "$STUB_LOG.mark"; exit 130' INT
            trap '' TERM
            echo "$name $verb: cleans up on Ctrl-C"
        fi
        nap="STUB_SLEEP_$key"
        if [ -n "${!nap:-}" ]; then sleep "${!nap}" & echo "$!" > "$STUB_LOG.pid"; wait; fi
        says="STUB_SAYS_$key"
        warns="STUB_WARNS_$key"
        if [ -n "${!warns:-}" ]; then
            echo "2026-01-02 03:04:05,678 INFO $name.$verb: begins" >&2
            echo "2026-01-02 03:04:05,999 WARNING $name.$verb: ${!warns}" >&2
        elif [ -n "${!says:-}" ]; then
            echo "${!says}"
        elif [ -n "${STUB_LOGLINES:-}" ]; then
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
# name, unattended, window, reads_gold, trusted_device, first_run, files,
# session (token unless named), first_run_minutes: as `wealthdb collect
# describe`.
SPECS="$TMP/specs"
cat > "$SPECS" <<'EOF'
ready|true|"bounded"|false|false
person|true|"bounded"|false|false
quiet|true|"bounded"|false|false
signs|false|"bounded"|false|false
trust|false|"bounded"|false|true|"vnc-login --mode none"
slow|false|"bounded"|false|false||||60
paper|false|null|false|false||"positions.csv", "pdfs"|none
plaid|true|"bounded"|false|false
wanted|true|"full"|true|false
rates|true|"bounded"|false|false|||none
curves|true|"bounded"|false|false|||none
EOF
export WEALTHDB_ENTRY="$STUB" STUB_LIST="$LIST" STUB_SPECS="$SPECS" STUB_LOG="$TMP/log"
export STUB_CHECK_PERSON=1 STUB_CHECK_QUIET=3 STUB_CHECK_PLAID_SECOND=1
unset WEALTHDB_PROGRAM WEALTHDB_COLLECT WEALTHDB_SETUP_NEXT

reset_log() { : > "$STUB_LOG"; : > "$STUB_LOG.tty"; : > "$STUB_LOG.env"; rm -f "$STUB_LOG.pid" "$STUB_LOG.mark"; }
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
has "the summary names gold" "gold loaded (load -a)" "$out"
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
# once the output or the stub's log holds INTERRUPT (empty: none). A run
# that asks more than it is answered fails after 30 s instead of hanging.
attended() {
    reset_log
    out="$(python3 - "$R" "$@" <<'PY'
import os, pty, select, signal, sys
r, answers, stop_at, args = sys.argv[1], sys.argv[2].split(","), sys.argv[3].encode(), sys.argv[4:]
pid, fd = pty.fork()
if pid == 0:
    os.execvp(sys.executable, [sys.executable, r, *args])
out, i, stopped, quiet = b"", 0, False, 0
while True:
    ready, _, _ = select.select([fd], [], [], 0.2)
    if stop_at and not stopped:
        with open(os.environ["STUB_LOG"], "rb") as log:
            if stop_at in out + log.read():
                os.write(fd, b"\x03")
                stopped = True
    if not ready:
        quiet += 1
        if quiet < 150:
            continue
        os.kill(pid, signal.SIGKILL)
        sys.stdout.write(out.decode(errors="replace") + "\n[no output for 30 s]")
        sys.exit(99)
    quiet = 0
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
lacks "no step names a next command of its own" "next= " "$(cat "$STUB_LOG.env")"
lacks "no check of a source with data is a setup probe" "probe=1" "$(cat "$STUB_LOG.env")"
lacks "a run with no new source lists none" "no data yet" "$out"
lacks "...and ends with no list" "To fetch what is new" "$out"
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
has "...and names the setup" "person skipped not set up. At a terminal, run: wealthdb refresh person" "$out"
lacks "...and it is not loaded" "collect person load" "$(calls)"
# ended DESC: the process that the stub left waiting has ended.
ended() {
    local pid
    pid="$(cat "$STUB_LOG.pid" 2>/dev/null)"
    if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then ok "$1"; else bad "$1 (pid '$pid')"; fi
}
STUB_SLEEP_DOWNLOAD_READY=30 attended "" "refresh: ready download" ready
check_rc "Ctrl-C stops the run with 130" 130
has "...and says so" "refresh: stopped" "$out"
has "...and still prints the summary" "refresh: summary" "$out"
lacks "...with no traceback" "Traceback" "$out"
STUB_SLEEP_DESCRIBE=30 attended "" "collect describe" ready
check_rc "Ctrl-C while the declarations are read stops it with 130 too" 130
has "...and says so" "refresh: stopped" "$out"
lacks "...with no traceback" "Traceback" "$out"
lacks "...and no summary, as nothing ran" "refresh: summary" "$out"
ended "...and what was read is stopped"
# A container that holds the terminal reads Ctrl-C as a key: the sign-in
# ends with 130, and no signal reaches refresh.
STUB_LOGIN_PERSON=130 attended "" "" person ready
check_rc "a sign-in that Ctrl-C ended stops the run with 130" 130
has "...and says so" "refresh: stopped" "$out"
has "...naming it in the summary" "person stopped with Ctrl-C, in its login" "$out"
lacks "...and nothing runs after it" "collect person download" "$(calls)"
lacks "..." "collect ready download" "$(calls)"
lacks "...with no traceback" "Traceback" "$out"
STUB_DOWNLOAD_READY=130 refresh ready
check_rc "with no terminal, a step's 130 is a failure like any other" 1
has "..." "ready failed download exit 130" "$out"
STUB_SLEEP_DOWNLOAD_READY=30 STUB_CLEANUP_S=1 attended "" "ready download: cleans up on Ctrl-C" ready
check_rc "a step that Ctrl-C stops" 130
has "...ends its clean-up first" "ready download cleaned up" "$(cat "$STUB_LOG.mark" 2>/dev/null)"
has "...and the summary names it" "ready stopped with Ctrl-C, in its download" "$out"
lacks "...with no traceback" "Traceback" "$out"
# A refresh whose grace for a step that Ctrl-C stops is a second.
cat > "$TMP/short-grace" <<'PY'
import importlib.machinery, importlib.util, os, sys
sys.dont_write_bytecode = True  # leaves no __pycache__ in bin/
loader = importlib.machinery.SourceFileLoader("refresh", os.environ["REFRESH"])
m = importlib.util.module_from_spec(importlib.util.spec_from_loader("refresh", loader))
sys.modules["refresh"] = m
loader.exec_module(m)
m.STOP_GRACE_S = 1
sys.exit(m.main(sys.argv[1:]))
PY
started=$SECONDS
REFRESH="$R" R="$TMP/short-grace" STUB_SLEEP_DOWNLOAD_READY=30 STUB_CLEANUP_S=30 \
    attended "" "ready download: cleans up on Ctrl-C" ready
took=$((SECONDS - started))
check_rc "a clean-up that takes too long, SIGTERM ignored" 130
[ "$took" -lt 10 ] && ok "...is killed after the grace and SIGTERM's" || bad "the run waited ${took} s for the step"
[ ! -s "$STUB_LOG.mark" ] && ok "...before it ends" || bad "the clean-up ended: $(cat "$STUB_LOG.mark")"
lacks "...with no traceback" "Traceback" "$out"
# A second Ctrl-C ends the wait at once.
out="$(python3 - "$R" <<'PY' 2>&1
import importlib.machinery, importlib.util, os, signal, subprocess, sys, threading, time
sys.dont_write_bytecode = True  # leaves no __pycache__ in bin/
loader = importlib.machinery.SourceFileLoader("refresh", sys.argv[1])
m = importlib.util.module_from_spec(importlib.util.spec_from_loader("refresh", loader))
sys.modules["refresh"] = m
loader.exec_module(m)
m.STOP_GRACE_S = 30
proc = subprocess.Popen(["sleep", "60"])
threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGINT)).start()
began = time.monotonic()
m.let_end(proc)
print(f"ended after {int(time.monotonic() - began)} s with {proc.returncode}")
PY
)"
has "a second Ctrl-C kills the step at once" "ended after 0 s with -9" "$out"

echo "checks:"
STUB_CHECK_READY=2 refresh ready
check_rc "a check that fails otherwise (Docker down) fails the run" 1
has "...with what it said" "ready failed check exit 2: ready: login said its last line" "$out"
lacks "...and nothing downloads" "download" "$(calls)"
has "...and what it has is loaded" "collect ready load|load -a|" "$(calls)"
DOWN=$'ready: Docker does not answer. Start it, then run this again: start-it\n    no socket\n    a hint'
STUB_CHECK_READY=2 STUB_SAYS_CHECK_READY="$DOWN" refresh ready
has "...the first line of its message, which names the cause" \
    "ready failed check exit 2: ready: Docker does not answer. Start it, then run this again: start-it" "$out"
has "...and all of it prints" "refresh: ready's check failed
$(tr -s ' ' <<<"$DOWN")
" "$out"
STUB_CHECK_READY=2 STUB_SAYS_CHECK_READY=$'ready: a note\n'"$DOWN" refresh ready
has "...of the last message, when a note comes before it" "ready failed check exit 2: ready: Docker does not answer." "$out"
STUB_CHECK_READY=2 STUB_LOGLINES=1 refresh ready
has "...or its last error, where it logs" "ready failed check exit 2: the token was refused" "$out"
STUB_CHECK_READY=2 STUB_SAYS_CHECK_READY=$'ready: a broken \xff byte' refresh ready
check_rc "a byte that is no UTF-8 in what a check says" 1
has "...prints as a mark of its own" "ready failed check exit 2: ready: a broken "$'\xef\xbf\xbd'" byte" "$out"
lacks "...with no traceback" "Traceback" "$out"
STUB_CHECK_PLAID_SECOND=2 STUB_SAYS_CHECK_PLAID_SECOND=$'plaid: no image\n    build it' refresh plaid
check_rc "a failed check of one login fails the run" 1
has "...and names the login with the cause" "plaid loaded the login second failed: check exit 2: plaid: no image" "$out"
has "...and its whole message prints" "refresh: plaid's check of second failed
plaid: no image
 build it
" "$out"
refresh ready person
lacks "a check that did not fail prints nothing of its own" "check failed" "$out"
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
# A source with data that takes no sign-in.
echo "WEALTHDB_COLLECTOR='rates' WEALTHDB_START='login' WEALTHDB_ITEMS=''" > "$TMP/public"
STUB_LIST="$TMP/public" STUB_CHECK_RATES=3 refresh --unattended
check_rc "a public source needs no check" 0
has "...and downloads its own window" "collect describe rates|collect rates download|collect rates load|load -a|" "$(calls)"
STUB_LIST="$TMP/public" STUB_DOWNLOAD_RATES=1 refresh --unattended
check_rc "...and its download says when it does not answer" 1
has "..." "rates failed download exit 1" "$out"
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
ended "...and what it started is stopped"

echo "downloads and loads:"
STUB_DOWNLOAD_READY=1 refresh ready
check_rc "a failed download fails the run" 1
has "...and is named" "ready failed download exit 1" "$out"
has "...and what it has is loaded" "collect ready download|collect ready load|load -a|" "$(calls)"
lacks "...and not deduplicated" "collect dedup" "$(calls)"
# The blanks of this one count.
out="$(STUB_DOWNLOAD_READY=1 python3 "$R" ready person < /dev/null 2>&1)"
has "...and the summary aligns why each one ended as it did" "  ready       failed   download exit 1
  person      skipped  the sign-in needs you" "$out"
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
refresh --lookback 2025-01-31 ready
has "...a date too" "collect ready download --lookback 2025-01-31|" "$(calls)"
refresh --lookback 3x ready
check_rc "a window that is neither is a usage error" 2
has "...naming what it takes" "'3x' is neither a named preset (1w, 4w, 3m, 6m, 1y, 2y, 5y, all) nor an ISO date" "$out"
[ ! -s "$STUB_LOG" ] && ok "...before anything runs" || bad "it ran: $(calls)"
out="$(PYTHONPATH="$ROOT/shared/collectorkit" python3 - "$R" <<'PY' 2>&1
import importlib.machinery, importlib.util, sys
sys.dont_write_bytecode = True  # leaves no __pycache__ in the tree
from collectorkit import cli
loader = importlib.machinery.SourceFileLoader("refresh", sys.argv[1])
m = importlib.util.module_from_spec(importlib.util.spec_from_loader("refresh", loader))
sys.modules["refresh"] = m
loader.exec_module(m)
print("same" if m.LOOKBACK_PRESETS == tuple(cli.LOOKBACK_PRESETS) else "differ")
PY
)"
[ "$out" = same ] && ok "...whose names are the collectors' own" || bad "the names differ from collectorkit.cli's: $out"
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

echo "a first run:"
# first_setup: the config of a first run, with a folder of its own and no
# database. One login of plaid has data.
FIRST="$TMP/first"
export STUB_LIST="$FIRST/list" STUB_GOLD_DB="$FIRST/wealthdb.db"
first_setup() {
    rm -rf "$FIRST"
    mkdir -p "$FIRST/person"
    {
        echo "WEALTHDB_GOLD_DB='$STUB_GOLD_DB'"
        cat <<'EOF'
WEALTHDB_COLLECTOR='rates' WEALTHDB_START='login' WEALTHDB_ITEMS=''
WEALTHDB_COLLECTOR='curves' WEALTHDB_START='login' WEALTHDB_ITEMS=''
WEALTHDB_COLLECTOR='person' WEALTHDB_START='login' WEALTHDB_ITEMS=''
WEALTHDB_COLLECTOR='plaid' WEALTHDB_START='link --item {item}' WEALTHDB_ITEMS='sand first'
WEALTHDB_COLLECTOR='paper' WEALTHDB_START='login' WEALTHDB_ITEMS=''
EOF
        waits rates "" "Exchange rates" "" 0 1
        waits curves "" "Yield curves" "" 0 0
        waits person "" "The Bank" "sign in" 1 0
        waits plaid sand sand "sign in at your bank" 1 0 "setup --item {item}"
        waits paper "" "Paper" "put two files in its folder" 1 0
    } > "$STUB_LIST"
}
# waits COLLECTOR ITEM NAME ASKS ACCOUNTS FX [SETUP]: a source with no data.
waits() {
    echo "WEALTHDB_WAITING='$1' WEALTHDB_ITEM='$2' WEALTHDB_NAME='$3' WEALTHDB_ASKS='$4' WEALTHDB_SETUP='${7:-}' WEALTHDB_FOLDER='$FIRST/$1${2:+/$2}' WEALTHDB_ACCOUNTS=$5 WEALTHDB_FX=$6"
}
export STUB_CHECK_PERSON=78 STUB_CHECK_PLAID_SAND=1 STUB_CHECK_PLAID_FIRST=0
first_setup
attended "," ""
check_rc "files a person still has to bring make it 4" 4
has "a list names every source with no data, the ones that need a person first" \
    "5 sources have no data yet: 1 The Bank needs you: sign in 2 sand needs you: sign in at your bank 3 Paper needs you: put two files in its folder 4 Exchange rates runs by itself 5 Yield curves runs by itself" \
    "$(tr -s '\n ' ' ' <<<"$out")"
has "a check of a new one is a setup probe" "person login next=0 probe=1" "$(cat "$STUB_LOG.env")"
has "...one of a login with data is not" "plaid login next=0 probe= " "$(tr '\n' ' ' < "$STUB_LOG.env")"
lacks "a public source is not checked" "rates login" "$(calls)"
has "one that needs a person is named by its name" "The Bank needs you: sign in. Enter to start, s to skip: " "$(tr -s '\n ' ' ' <<<"$out")"
has "it signs in, downloads and loads at once; the rates, the database and the accounts follow, before the next sign-in" \
    "collect person login|collect person download --lookback all|collect person load|collect rates download --lookback all|collect rates load|init|load -a|holdings accounts|collect plaid setup --item sand|" "$(calls)"
has "a new login's setup has the terminal" "plaid setup tty" "$(cat "$STUB_LOG.tty")"
lacks "...and the public sources have none" "rates download tty" "$(cat "$STUB_LOG.tty")"
has "the rest follows, and the logins with data download by name; nothing is loaded twice" \
    "collect plaid setup --item sand|collect curves download --lookback all|collect curves load|collect plaid download --item first|collect paper login|collect plaid load|load -a|" "$(calls)"
[ "$(grep -c '^collect person load$' "$STUB_LOG")" = 1 ] && ok "...the bank neither" || bad "the loads: $(calls)"
lacks "a source whose files are not there is not loaded" "collect paper load" "$(calls)"
has "...and is named with its folder" "paper waiting its files are not in $FIRST/paper yet" "$out"
[ -d "$FIRST/paper/pdfs" ] && ok "...which is there" || bad "no folder $FIRST/paper/pdfs"
has "at the end the dashboards refresh, the accounts show again, and servers that never ran start" \
    "config-env web|web refresh|holdings accounts|web start --if-new|mcp start --if-new|mcp restart --if-outdated|" "$(calls)"
has "the last lines name what is left, and the one command" \
    "One source has no data yet: 1 Paper needs you: put two files in its folder To go on with it, run this again at any time: wealthdb refresh" "$(tr -s '\n ' ' ' <<<"$out")"

first_setup
mkdir -p "$FIRST/paper/pdfs"; : > "$FIRST/paper/positions.csv"; : > "$FIRST/paper/pdfs/.DS_Store"
refresh paper
lacks "a folder with nothing but a hidden file is empty still" "collect paper load" "$(calls)"
has "..." "paper waiting its files are not in $FIRST/paper yet" "$out"
: > "$FIRST/paper/pdfs/one.pdf"
attended "," ""
check_rc "with every file there it is 0" 0
has "...the files are loaded" "collect paper load|" "$(calls)"
has "...the list says so" "Paper runs by itself" "$out"
has "...and the end says what the command does from now on" \
    "Every source has data. To fetch what is new, run this at any time: wealthdb refresh" "$(tr -s '\n ' ' ' <<<"$out")"

first_setup
WEALTHDB_REFRESH_LISTED=1 attended "s" "" person --start web
check_rc "one skipped at the prompt is 0" 0
[ "$(grep -c 'no data yet' <<<"$out")" = 1 ] && ok "a list the setup has shown is not shown again, but for the end" || bad "the lists: $out"
has "...which names every source left, not only those named" "5 sources have no data yet" "$out"
lacks "...and it is not loaded, which would make an empty database" "collect person load" "$(calls)"
lacks "nothing loaded: no database, and no server starts" "init|" "$(calls)"
lacks "..." "web start" "$(calls)"
mkdir -p "$FIRST/person/20260102T030405Z"
echo '{"status": "in-progress"}' > "$FIRST/person/20260102T030405Z/run.json"
attended "s" "" person
lacks "a run that did not complete is not loaded" "collect person load" "$(calls)"
echo '{"status": "complete"}' > "$FIRST/person/20260102T030405Z/run.json"
attended "s" "" person
has "a run that a download by hand left is loaded" "collect person load|init|load -a|" "$(calls)"

first_setup
attended "" "" person --start web --lookback 1y
has "--start starts a server that ran before too, unless it runs" "web start --if-down|mcp start --if-new|" "$(calls)"
has "--lookback replaces the whole history of a first run" "collect person download --lookback 1y|" "$(calls)"
first_setup
attended "" "" rates curves --lookback 1y --no-web
has "...of a public source too" "collect rates download --lookback 1y|" "$(calls)"
has "a run of public sources asks nobody, and loads them" "collect rates load|collect curves download --lookback 1y|collect curves load|init|load -a|" "$(calls)"
lacks "...and shows no accounts, which they do not hold" "holdings accounts" "$(calls)"
lacks "--no-web starts no dashboards" "web start" "$(calls)"

echo "a first run's steps that need no one print one line each:"
first_setup
attended "" "" person rates
lines="$(tr -d '\r' <<<"$out")"
has "a load, a new public source's download, the database, the merge and what follows it, with no blank line between" "
refresh: person load … done

refresh: every sign-in is done; the rest needs no one.

refresh: rates download … done
refresh: rates load … done
refresh: init … done
refresh: load -a … done
refresh: dedup … done
refresh: the dashboards' refresh … done

refresh: your accounts
the accounts" "$lines"
has "a step that may ask a person something shows its log" "refresh: person download
person: download said its last line" "$lines"
lacks "...the others do not" "rates: " "$lines"
lacks "......its load neither" "person: load" "$lines"
lacks "...nor the engine's" "load: the rows" "$lines"
first_setup
STUB_WARNS_LOAD_PERSON="two rows have no date" STUB_GOLD_WARNS="no rate for XYZ" attended "" "" person
lines="$(tr -d '\r' <<<"$out")"
has "a warning shows all the same" "refresh: person load … done
2026-01-02 03:04:05,999 WARNING person.load: two rows have no date

refresh: every sign-in is done; the rest needs no one.

refresh: init … done
refresh: load -a … done
load: warning: no rate for XYZ
" "$lines"
lacks "...without the lines around it" "person.load: begins" "$lines"
first_setup
STUB_WEB_WARNS="an older Metabase runs" attended "" "" person
has "...a server's too, and nothing else it said" "refresh: the dashboards' refresh … done
web: warning: an older Metabase runs
" "$(tr -d '\r' <<<"$out")"
first_setup
sed -E -i.bak "/WAITING='curves'/d" "$STUB_LIST"
attended "" "" person curves
has "a public source that has data prints one line too" "refresh: curves download … done
refresh: curves load … done
" "$(tr -d '\r' <<<"$out")"
first_setup
STUB_GOLD=1 STUB_GOLD_WARNS="the disk is full" attended "" "" person
has "a step that fails prints all it said" "refresh: load -a … exit 1
load: the rows
load: warning: the disk is full
" "$(tr -d '\r' <<<"$out")"
check_rc "...and fails the run" 1
first_setup
refresh --unattended rates
has "with no one there, every step shows its log" "refresh: rates load
rates: load said its last line" "$out"
first_setup
sed -E -i.bak "/WAITING|'(person|curves|paper|plaid)'/d" "$STUB_LIST"
attended "" ""
has "...as they do at a terminal when every source has data" "refresh: rates load
rates: load said its last line" "$(tr -d '\r' <<<"$out")"
# One that takes long shows that it runs. BEAT_S is set for the test.
beats="$(STUB_SLEEP_LOAD_RATES=0.5 python3 - "$R" <<'PY'
import importlib.machinery, importlib.util, sys
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("refresh", sys.argv[1])
refresh = importlib.util.module_from_spec(importlib.util.spec_from_loader("refresh", loader))
sys.modules["refresh"] = refresh
loader.exec_module(refresh)
refresh.BEAT_S = 0.1
print(refresh.run_captured(["collect", "rates", "load"]))
PY
)"
has "a long step adds dots to its line, and keeps all it prints" "..(0, 'rates: load said its last line\\n', '')" "$beats"

echo "a first run that fails or comes back short:"
# person_ran: a folder where a download of person left a complete run.
person_ran() {
    mkdir -p "$FIRST/person/20260102T030405Z"
    echo '{"status": "complete"}' > "$FIRST/person/20260102T030405Z/run.json"
}
left_on_list() { has "...and it stays on the last list" "One source has no data yet: 1 $1 needs you: sign in" "$(tr -s '\n ' ' ' <<<"$out")"; }
first_setup
sed -E -i.bak "/'(rates|curves|paper|plaid)'/d" "$STUB_LIST"
STUB_DOWNLOAD_PERSON=1 attended "" ""
check_rc "a download that fails fails the run" 1
has "...and is named" "person failed download exit 1" "$out"
lacks "...and nothing is loaded" " load" "$(calls)"
left_on_list "The Bank"
person_ran
STUB_LOAD_PERSON=1 attended "" ""
check_rc "a load that fails fails the run" 1
[ "$(grep -c '^collect person load$' "$STUB_LOG")" = 1 ] && ok "...and runs once" || bad "the loads: $(calls)"
has "...and is named, once" "person failed load exit 1
" "$out"
left_on_list "The Bank"
STUB_DOWNLOAD_PERSON=2 attended "" ""
check_rc "a download that fails and leaves a complete run fails the run" 1
has "...and the run is loaded, with the command that asks for its history again" \
    "person failed download exit 2; to ask for its history again, run: wealthdb refresh person --lookback all
" "$out"
has "..." "collect person load|init|load -a|" "$(calls)"
STUB_DOWNLOAD_PERSON=4 attended "" ""
check_rc "a short download makes it 4" 4
has "...and is loaded, with the command that asks for its history again" \
    "person loaded the download came back short; to ask for its history again, run: wealthdb refresh person --lookback all
" "$out"
STUB_DOWNLOAD_PERSON=4 attended "" "" person --lookback 1y
has "...of another window, it names that one" \
    "person loaded the download came back short; to ask for its history again, run: wealthdb refresh person --lookback 1y
" "$out"
first_setup
STUB_DOWNLOAD_RATES=4 refresh --unattended rates
check_rc "a short whole history makes it 4" 4
has "...and names it as the window" "rates loaded the download came back short; to ask for its history again, run: wealthdb refresh rates --lookback all
" "$out"
STUB_DOWNLOAD_RATES=4 refresh --dry-run rates
lacks "...but not in a dry run" "to ask for its history again" "$out"

# A new login of several: the last case leaves it alone on the list.
first_setup
sed -E -i.bak "/'(rates|curves|paper|person)'/d" "$STUB_LIST"
STUB_SETUP_PLAID=1 attended "" ""
check_rc "a setup of a login that fails fails the run" 1
has "...and is named" "sand failed setup exit 1" "$out"
has "...and the logins with data are read" "collect plaid setup --item sand|collect plaid download --item first|collect plaid load|init|load -a|" "$(calls)"
lacks "...and the failed one is not loaded" "collect plaid load --item sand" "$(calls)"
STUB_SETUP_PLAID=78 attended "" ""
check_rc "one that was not set up makes it 4" 4
has "...and is named" "sand skipped not set up" "$out"
STUB_SETUP_PLAID=6 attended "" ""
check_rc "one whose sign-in needs a person again makes it 4" 4
has "...and is named in the last list" "sand its sign-in needs a person again" "$(sed -n '/need a person to sign in again/,$p' <<<"$out")"
STUB_SETUP_PLAID=4 attended "" ""
check_rc "one whose download came back short makes it 4" 4
has "...is loaded, and says what reads the rest" "sand loaded its older rows are still to come; the next run reads them" "$out"
has "...and has data" "Every source has data." "$out"

first_setup
STUB_WEB_START=1 attended "" "" person
check_rc "a server that does not start fails the run" 1
has "...and is named" "dashboards failed to start (web start exit 1)" "$out"
first_setup
STUB_INIT=1 attended "" "" person
check_rc "a database that cannot be made fails the run" 1
has "...and is named" "gold failed (init exit 1)" "$out"
lacks "...and nothing merges" "load -a" "$(calls)"
first_setup
STUB_LOGIN_PERSON=78 attended "" "" person
check_rc "a key that a person does not have yet makes it 4" 4
has "...and the source stays on the list" "1 The Bank needs you: sign in" "$out"
has "...which ends with the one command" "run this again at any time: wealthdb refresh" "$(tr -s '\n ' ' ' <<<"$out")"
lacks "...and the summary names no other" "At a terminal, run" "$out"
first_setup
STUB_CHECK_PERSON=3 attended "" "" person
has "one whose check gave no verdict goes to the sign-in" "collect person login|collect person download --lookback all|" "$(calls)"
first_setup
STUB_CHECK_PERSON=0 attended "" "" person
has "one that a sign-in by hand left ready asks nobody" "collect person login --check|collect person download --lookback all|collect person load|" "$(calls)"
first_setup
STUB_SLEEP_DOWNLOAD_CURVES=30 attended "," "refresh: curves download"
check_rc "Ctrl-C stops it with 130" 130
has "...and the end names what is left" "To go on with them, run this again at any time:" "$out"
lacks "...without what has loaded" "The Bank needs you" "$(sed -n '/refresh: summary/,$p' <<<"$out")"

first_setup
{
    echo "WEALTHDB_COLLECTOR='slow' WEALTHDB_START='login' WEALTHDB_ITEMS=''"
    waits slow "" "Long Bank" "sign in" 1 0
    cat "$STUB_LIST"
} > "$FIRST/slow-first"
mv "$FIRST/slow-first" "$STUB_LIST"
attended "," "" slow person
has "the list says how long a first download can take, the long one last" \
    "1 The Bank needs you: sign in 2 Long Bank needs you: sign in; its first download can take 60 minutes" \
    "$(tr -s '\n ' ' ' <<<"$out")"
has "...so does its prompt" "Long Bank needs you: sign in; its first download can take 60 minutes. Enter to start" "$(tr -s '\n ' ' ' <<<"$out")"
has "...and it keeps no other sign-in waiting" "collect person load|init|load -a|holdings accounts|collect slow login|collect slow download --lookback all|" "$(calls)"
attended "" "" slow --lookback 1y
lacks "another window takes no such time" "can take 60 minutes" "$out"

first_setup
sed -i.bak "s/'curves'/'trust'/; s/WEALTHDB_ASKS='' WEALTHDB_SETUP='' WEALTHDB_FOLDER='[^']*curves'/WEALTHDB_ASKS='sign in' WEALTHDB_SETUP='' WEALTHDB_FOLDER='$(sed 's/[\/&]/\\&/g' <<<"$FIRST")\/trust'/" "$STUB_LIST"
attended "" "" trust
has "a first run's other commands come before the download" "collect trust login|collect trust vnc-login --mode none|collect trust download --lookback all|collect trust load|" "$(calls)"
rm "$STUB_GOLD_DB"
STUB_VNC_LOGIN_TRUST=1 attended "" "" trust
check_rc "one of them that fails fails the run" 1
has "...and is named" "trust failed vnc-login exit 1" "$out"
lacks "...and no download follows" "collect trust download" "$(calls)"
lacks "...nor a load" " load" "$(calls)"
refresh --unattended
check_rc "with no one there, a first sign-in to do makes it 4" 4
lacks "...and no sign-in runs" "person login|" "$(calls)"
lacks "...not on a trusted device either" "collect trust" "$(calls)"
lacks "...nor a link" "plaid setup" "$(calls)"
has "...and each is named with its command" "person skipped no data yet; it needs you: sign in. At a terminal, run: wealthdb refresh person" "$out"
has "...a login too" "sand skipped no data yet; it needs you: sign in at your bank. At a terminal, run: wealthdb refresh plaid" "$out"
lacks "...and none is one to sign in to again" "need a person to sign in again" "$out"
has "what needs no one runs" "collect rates download --lookback all|collect rates load|" "$(calls)"
lacks "...and makes no database: a missing one fails the load" "init|" "$(calls)"
has "..." "load -a|" "$(calls)"
lacks "...and no server starts" "start --if-new" "$(calls)"
lacks "...nor are accounts shown" "holdings" "$(calls)"
first_setup
refresh --dry-run
lacks "a dry run makes no database" "init" "$(calls)"
has "...and asks a public source for its dry run" "collect rates download --lookback all --dry-run|" "$(calls)"
lacks "...and links nothing" "plaid setup" "$(calls)"
export STUB_LIST="$LIST" STUB_CHECK_PERSON=1

echo "a setup of its own:"
STUB_CHECK_QUIET=0 WEALTHDB_PROGRAM='wealthdb -c "/x/my try/wealthdb.cfg"' \
    WEALTHDB_COLLECT='wealthdb -c "/x/my try/wealthdb.cfg" collect' refresh
has "its commands name its config" 'At a terminal, run: wealthdb -c "/x/my try/wealthdb.cfg" refresh person' "$out"
has "...so does a login's" 'Run: wealthdb -c "/x/my try/wealthdb.cfg" collect plaid link --item second' "$out"

echo "a Python older than 3.10:"
reset_log
out="$(python3 - "$R" <<'PY' 2>&1
import runpy, sys
sys.version_info = (3, 9, 6, "final", 0)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
PY
)"
rc=$?
check_rc "is a usage error" 2
has "...that says what it needs" "wealthdb refresh: needs Python 3.10 or newer" "$out"
has "...and what it found" " is 3.9.6. Install a newer python3" "$out"
[ ! -s "$STUB_LOG" ] && ok "...before anything runs" || bad "it ran: $(calls)"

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
