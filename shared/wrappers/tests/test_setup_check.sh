#!/usr/bin/env bash
# Behavior test of the setup check (shared/wrappers/setup-lib.sh) and
# of every collector's setup declaration (collectors/<name>/setup.txt).
#
# Declarations: each one parses, names only keywords, verbs and README
# sections that exist, and names only variables its collector forwards
# (ENV_VARS) or sources on the host. Every credential-shaped name in a
# collector's code is declared, so the declaration cannot fall behind
# the code.
#
# The check: a fake collector `testcol` runs through wrapper_main (the
# Docker family), wrapper_login_folds and host_begin (the host family),
# with `docker` stubbed. Each case asserts the exit status, what is
# printed, that no value from an env file is ever printed, and that a
# complete setup prints nothing and reaches `docker run` with the argv
# it has with no declaration at all.
#
# A setup of its own: with WEALTHDB_COLLECT and WEALTHDB_PROGRAM set, as
# the engine launcher sets them, every command printed starts with their
# words, and a text or a wrapper's help banner that names the default
# data root names the setup's folder, each time a line names it. Unset,
# every text is as the declaration writes it.
#
# Fleet: every collector's `login` with an empty secrets folder prints
# its instructions and starts nothing; plaid, manual, svb and curves
# print the first step their declaration states and exit 0, and the
# last three end with the command that follows. A `login` with nothing
# to do names the verb that does it, but not in a run of several, which
# runs that verb itself.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"
REPO="$(cd "$HERE/../../.." && pwd -P)"
# shellcheck source=../image-tag.sh
. "$REPO/shared/wrappers/image-tag.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
TMP="$(cd "$TMP" && pwd -P)"
sandbox_env "$TMP"
unset HAS_ENV_FILE TESTCOL_USERNAME TESTCOL_EMAIL TESTCOL_PASSWORD \
    TESTCOL_NOTE OTHER_ENV_FILE

stub_docker "$TMP/bin"
# Every output of every case lands here too, to look for a leaked value.
ALL="$TMP/all-output"
: > "$ALL"
# The value of a secret in the env files below. It must never be printed.
SECRET_MARK="SYNTHETIC-SECRET"

# is DESC WANT GOT
is() {
    if [[ "$3" == "$2" ]]; then ok "$1"; else bad "$1 (want '$2', got '$3')"; fi
}

# ---- the fake collector ------------------------------------------------

COL="$TMP/col"
mkdir -p "$COL"
cat > "$COL/setup.txt" <<'EOF'
# A comment line.
var TESTCOL_USERNAME required plain <email> The email you sign in with
alias TESTCOL_USERNAME TESTCOL_EMAIL
var TESTCOL_PASSWORD required secret <password> Your password
flag TESTCOL_PASSWORD --pass-from-test
checks login download
skip --sandbox
provider Ask the provider for access first.
docs Setup
signin A code arrives by SMS.
then warm-up --mode none
EOF
COMPLETE="TESTCOL_USERNAME='synthetic-user'
TESTCOL_PASSWORD='$SECRET_MARK'"

# docker_run MODE DECL [args...]: run the fake collector, the Docker
# family when MODE is docker, else the host family. DECL names the
# setup.txt to use, or "none". The declaration's folder is a new
# $TMP/<RUN_DIR>-N, RUN_DIR run unless set. Prints stdout+stderr, then
# "rc=N" and, for the Docker family, "docker=yes" when `docker run` was
# reached.
docker_run() {
    local mode="$1" decl="$2"
    shift 2
    rm -f "$TMP/stub.log"
    local dir="$TMP/${RUN_DIR:-run}-$RANDOM"
    mkdir -p "$dir"
    [[ "$decl" != none ]] && cp "$decl" "$dir/setup.txt"
    (
        # The wrappers' own shell options.
        set -euo pipefail
        PATH="$TMP/bin:$PATH"
        export STUB_LOG="$TMP/stub.log"
        cd "$TMP" || exit 1
        HERE="$dir"
        NAME=testcol; ENV_PREFIX=TESTCOL
        if [[ "$mode" == docker ]]; then
            ENV_VARS=(TESTCOL_USERNAME TESTCOL_EMAIL TESTCOL_PASSWORD)
            # shellcheck disable=SC1091
            source "$REPO/shared/wrappers/wrapper-lib.sh"
            wrapper_init
            if [[ "${FOLD:-0}" == 1 ]] && wrapper_login_folds --help -- "$@"; then
                echo "folded notice"
                exit 0
            fi
            wrapper_main "$@"
        else
            # shellcheck disable=SC1091
            source "$REPO/shared/wrappers/host-lib.sh"
            host_begin login download load -- "$@"
            echo "host verb ran"
        fi
    ) > "$TMP/out" 2>&1
    local rc=$?
    cat "$TMP/out" >> "$ALL"
    cat "$TMP/out"
    echo "rc=$rc"
    if [[ -f "$TMP/stub.log" ]] && grep -qx '  run' "$TMP/stub.log"; then
        echo "docker=yes"
    fi
}

# docker_argv: the `docker run` call of the last run, masked of the
# per-run declaration dir.
docker_argv() {
    awk '/^docker$/ {n++} n' "$TMP/stub.log" 2>/dev/null | sed "s|$TMP/run-[0-9]*|<HERE>|g"
}

DECL="$COL/setup.txt"
SECRETS="$TMP/home/.secrets"
export HOME="$TMP/home"
fresh_secrets() { rm -rf "$SECRETS" "$TMP/alt"; }

echo "the setup check, Docker family:"

fresh_secrets
out="$(docker_run docker "$DECL" login)"
has "no folder: exit 78" "rc=78" "$out"
lacks "no folder: no container" "docker=yes" "$out"
has "no folder: the folder is made" "mkdir -p $SECRETS" "$out"
has "no folder: the folder is 0700" "chmod 700 $SECRETS" "$out"
has "no folder: the file is made" "touch $SECRETS/testcol.env" "$out"
has "no folder: the file is 0600" "chmod 600 $SECRETS/testcol.env" "$out"
has "no folder: the label" "# The email you sign in with." "$out"
has "no folder: the template line" "TESTCOL_USERNAME='<email>'" "$out"
has "no folder: the secret's line" "TESTCOL_PASSWORD='<password>'" "$out"
has "no folder: how to write a single quote" "it's becomes 'it'\\''s'" "$out"
has "no folder: the provider step" "Ask the provider for access first." "$out"
has "no folder: the README section" "section \"Setup\"" "$out"
has "no folder: the README, named as it is" "More: $TMP/run-" "$out"
has "no folder: how the sign-in runs" "A code arrives by SMS." "$out"
has "no folder: run login again" "Then run: wealthdb collect testcol login" "$out"
lacks "no folder: ...and no other command to remember" "testcol download" "$out"
lacks "no folder: the old error is gone" "secrets dir does not exist" "$out"
is "no folder: the README is named once" 1 "$(grep -c "More: " <<<"$out")"

# With no provider step, the README section follows how the sign-in runs.
grep -v '^provider ' "$DECL" > "$TMP/no-provider.txt"
out="$(docker_run docker "$TMP/no-provider.txt" login)"
has "no provider step: the README section" $'A code arrives by SMS.\n   More: '"$TMP/run-" "$out"

mkdir -p "$SECRETS"
out="$(docker_run docker "$DECL" login)"
has "folder, no file: exit 78" "rc=78" "$out"
has "folder, no file: the file is made" "touch $SECRETS/testcol.env" "$out"
has "folder, no file: both lines" "TESTCOL_PASSWORD='<password>'" "$out"

echo "TESTCOL_USERNAME='synthetic-user'" > "$SECRETS/testcol.env"
out="$(docker_run docker "$DECL" login)"
has "a required variable missing: exit 78" "rc=78" "$out"
lacks "a required variable missing: no container" "docker=yes" "$out"
has "a required variable missing: its line" "TESTCOL_PASSWORD='<password>'" "$out"
lacks "a variable that is set: no line" "TESTCOL_USERNAME=" "$out"
lacks "the file exists: not made again" "touch " "$out"
has "the file exists: open it" "open -e $SECRETS/testcol.env" "$out"

out="$(docker_run docker "$DECL" download)"
has "download is checked too" "Then run: wealthdb collect testcol download" "$out"

printf '%s\n' "$COMPLETE" > "$SECRETS/testcol.env"
out="$(docker_run docker none login)"
want_argv="$(docker_argv)"
out="$(docker_run docker "$DECL" login)"
is "complete: prints nothing" "rc=0
docker=yes" "$out"
is "complete: the same docker argv as with no declaration" "$want_argv" "$(docker_argv)"
out="$(docker_run docker none download --dry-run)"
want_argv="$(docker_argv)"
out="$(docker_run docker "$DECL" download --dry-run)"
is "complete download --dry-run: prints nothing" "rc=0
docker=yes" "$out"
is "complete download: the same docker argv" "$want_argv" "$(docker_argv)"

printf "TESTCOL_USERNAME='a b \$c'\nTESTCOL_PASSWORD='%s it'\\\\''s \$HOME'\n" "$SECRET_MARK" \
    > "$SECRETS/testcol.env"
out="$(docker_run docker "$DECL" login)"
is "a value with \$, spaces and a single quote: prints nothing" "rc=0
docker=yes" "$out"

echo "TESTCOL_EMAIL='synthetic-user'
TESTCOL_PASSWORD='$SECRET_MARK'" > "$SECRETS/testcol.env"
out="$(docker_run docker "$DECL" login)"
is "an alias stands for its variable" "rc=0
docker=yes" "$out"

# A value still equal to its placeholder, as copied from the template.
printf "TESTCOL_USERNAME='<email>'\nTESTCOL_PASSWORD='%s'\n" "$SECRET_MARK" \
    > "$SECRETS/testcol.env"
out="$(docker_run docker "$DECL" login)"
has "a placeholder in the file: exit 78" "rc=78" "$out"
lacks "a placeholder in the file: no container" "docker=yes" "$out"
has "a placeholder in the file: said so" "These lines still hold the placeholder." "$out"
has "a placeholder in the file: its line" "TESTCOL_USERNAME='<email>'" "$out"
lacks "a placeholder in the file: no line to add" "Add these lines." "$out"
lacks "a placeholder in the file: a real value is not listed" "TESTCOL_PASSWORD=" "$out"
printf "TESTCOL_EMAIL='<email>'\nTESTCOL_PASSWORD='%s'\n" "$SECRET_MARK" \
    > "$SECRETS/testcol.env"
out="$(docker_run docker "$DECL" login)"
has "a placeholder under an alias: exit 78" "rc=78" "$out"
has "a placeholder under an alias: said so" "still hold the placeholder" "$out"
printf "TESTCOL_USERNAME='<email>x'\nTESTCOL_PASSWORD='%s'\n" "$SECRET_MARK" \
    > "$SECRETS/testcol.env"
out="$(docker_run docker "$DECL" login)"
is "a value that only starts like the placeholder: prints nothing" "rc=0
docker=yes" "$out"
rm -f "$SECRETS/testcol.env"
out="$(TESTCOL_USERNAME=u TESTCOL_PASSWORD='<password>' docker_run docker "$DECL" login)"
has "a placeholder in the environment: exit 78" "rc=78" "$out"
has "a placeholder in the environment: its line" "TESTCOL_PASSWORD='<password>'" "$out"
lacks "a placeholder in the environment: a real value is not listed" "TESTCOL_USERNAME=" "$out"

rm -f "$SECRETS/testcol.env"
out="$(TESTCOL_USERNAME=u TESTCOL_PASSWORD="$SECRET_MARK" docker_run docker "$DECL" login)"
is "set in the environment only: prints nothing" "rc=0
docker=yes" "$out"
out="$(TESTCOL_USERNAME=u TESTCOL_PASSWORD= docker_run docker "$DECL" login)"
has "an empty variable is missing" "TESTCOL_PASSWORD='<password>'" "$out"
out="$(TESTCOL_USERNAME=u docker_run docker "$DECL" login --pass-from-test x)"
is "a flag stands for its variable" "rc=0
docker=yes" "$out"

mkdir -p "$TMP/alt"
out="$(docker_run docker "$DECL" login --secrets-dir "$TMP/alt")"
has "--secrets-dir: the file there" "touch $TMP/alt/testcol.env" "$out"
lacks "--secrets-dir: not the default" "$SECRETS/testcol.env" "$out"
out="$(docker_run docker "$DECL" login --secrets-dir="$TMP/alt/new")"
has "--secrets-dir=DIR: the folder there" "mkdir -p $TMP/alt/new" "$out"
printf '%s\n' "$COMPLETE" > "$TMP/alt/testcol.env"
out="$(docker_run docker "$DECL" login --secrets-dir "$TMP/alt")"
is "--secrets-dir: a complete file there" "rc=0
docker=yes" "$out"
out="$(TESTCOL_SECRETS_DIR="$TMP/alt" docker_run docker "$DECL" login)"
is "TESTCOL_SECRETS_DIR: a complete file there" "rc=0
docker=yes" "$out"

printf '%s\n' "$COMPLETE" > "$TMP/named.env"
out="$(TESTCOL_ENV_FILE="$TMP/named.env" docker_run docker "$DECL" login)"
has "TESTCOL_ENV_FILE without HAS_ENV_FILE: the container's file" \
    "touch $SECRETS/testcol.env" "$out"
out="$(HAS_ENV_FILE=1 TESTCOL_ENV_FILE="$TMP/named.env" docker_run docker "$DECL" login)"
is "TESTCOL_ENV_FILE under HAS_ENV_FILE=1: that file" "rc=0
docker=yes" "$out"
out="$(HAS_ENV_FILE=1 TESTCOL_ENV_FILE="$TMP/sub/none.env" docker_run docker "$DECL" login)"
has "TESTCOL_ENV_FILE that does not exist: made there" "touch $TMP/sub/none.env" "$out"
has "TESTCOL_ENV_FILE in another folder: that folder too" "mkdir -p $TMP/sub" "$out"

printf "TESTCOL_USERNAME=u\nTESTCOL_PASSWORD='%s\n" "$SECRET_MARK" > "$SECRETS/testcol.env"
out="$(docker_run docker "$DECL" login)"
has "a file that fails bash -n: exit 78" "rc=78" "$out"
has "a file that fails bash -n: said so" "testcol: the file $SECRETS/testcol.env is not valid." "$out"
lacks "a file that fails bash -n: no container" "docker=yes" "$out"

rm -f "$SECRETS/testcol.env"
for args in "login --help" "login -h" "login --check" "login --env-file /secrets/x.env" \
    "login --env-file=/secrets/x.env" "login --sandbox" "load" "explore"; do
    # shellcheck disable=SC2086
    out="$(docker_run docker "$DECL" $args)"
    is "skipped: $args" "rc=0
docker=yes" "$out"
done

out="$(FOLD=1 docker_run docker "$DECL" login)"
has "a folded login: the instructions" "TESTCOL_PASSWORD='<password>'" "$out"
lacks "a folded login: no notice" "folded notice" "$out"
mkdir -p "$TMP/alt2"
printf '%s\n' "$COMPLETE" > "$TMP/alt2/testcol.env"
out="$(FOLD=1 docker_run docker "$DECL" login --secrets-dir "$TMP/alt2")"
is "a folded login, complete in --secrets-dir: the notice" "folded notice
rc=0" "$out"
out="$(FOLD=1 docker_run docker "$DECL" login --help)"
lacks "a folded login's pass flag: not checked" "rc=78" "$out"
out="$(FOLD=1 docker_run docker "$DECL" login --check --secrets-dir "$TMP/alt2")"
has "a folded login's --check: a person has to sign in (6), never alive" "rc=6" "$out"
has "...saying why, and naming the download" \
    "testcol: no session to check: its download signs in each time it runs. Run: wealthdb collect testcol download" "$out"
lacks "...and no notice" "folded notice" "$out"
out="$(FOLD=1 docker_run docker "$DECL" login --check)"
has "a folded login's --check with no credential: the setup check passes a probe over, and it is 6" "rc=6" "$out"

# A declaration with a session, a key file, fallbacks and an optional
# variable.
cat > "$TMP/decl2" <<'EOF'
envfile first.env second.env
var TESTCOL_USERNAME required plain <id> The id
keyfile testcol_key The key
session testcol-profile
checks login
EOF
fresh_secrets; mkdir -p "$SECRETS"
echo "TESTCOL_USERNAME=u" > "$SECRETS/second.env"
out="$(docker_run docker "$TMP/decl2" login)"
has "a missing key file: exit 78" "rc=78" "$out"
has "a missing key file: its path" "$SECRETS/testcol_key  The key" "$out"
lacks "a fallback file that is read: its variable is there" "TESTCOL_USERNAME=" "$out"
: > "$SECRETS/testcol_key"
out="$(docker_run docker "$TMP/decl2" login)"
is "the fallback file and the key: prints nothing" "rc=0
docker=yes" "$out"
: > "$SECRETS/first.env"
out="$(docker_run docker "$TMP/decl2" login)"
has "the first file that exists is the one read" "TESTCOL_USERNAME='<id>'" "$out"
has "the instructions name the first file" "open -e $SECRETS/first.env" "$out"
mkdir -p "$SECRETS/testcol-profile"
out="$(docker_run docker "$TMP/decl2" login)"
is "a stored session: never blocks" "rc=0
docker=yes" "$out"

cat > "$TMP/decl3" <<'EOF'
var TESTCOL_NOTE optional plain <x> A setting that helps
checks login
EOF
fresh_secrets; mkdir -p "$SECRETS"
out="$(docker_run docker "$TMP/decl3" login)"
has "only optional variables, no file: a note" "TESTCOL_NOTE  A setting that helps" "$out"
has "only optional variables, no file: the file it names" \
    "testcol: $SECRETS/testcol.env does not exist. It can hold:" "$out"
has "only optional variables, no file: it goes on" "docker=yes" "$out"
echo "TESTCOL_NOTE='<x>'" > "$SECRETS/testcol.env"
out="$(docker_run docker "$TMP/decl3" login)"
has "an optional placeholder: exit 78" "rc=78" "$out"
has "an optional placeholder: said so" "still hold the placeholder" "$out"
echo "# empty" > "$SECRETS/testcol.env"
out="$(docker_run docker "$TMP/decl3" login)"
is "only optional variables, a file: prints nothing" "rc=0
docker=yes" "$out"

echo
echo "relative folders are named absolute in the instructions:"
fresh_secrets
out="$(WEALTHDB_SECRETS_DIR=rel/sec docker_run docker "$DECL" login)"
has "relative secrets: exit 78" "rc=78" "$out"
has "relative secrets: the folder is absolute" "mkdir -p $TMP/rel/sec" "$out"
has "relative secrets: the file is absolute" "touch $TMP/rel/sec/testcol.env" "$out"
lacks "relative secrets: no relative path" "mkdir -p rel/sec" "$out"
mkdir -p "$TMP/rel/sec"
echo "$COMPLETE" > "$TMP/rel/sec/testcol.env"
out="$(WEALTHDB_SECRETS_DIR=rel/sec docker_run docker "$DECL" login)"
has "relative secrets, complete: docker runs" "docker=yes" "$out"
rm -rf "$TMP/rel"
fresh_secrets
out="$(TESTCOL_ENV_FILE=rel/my.env docker_run host "$DECL" login)"
has "relative env file: named absolute" "touch $TMP/rel/my.env" "$out"
rm -rf "$TMP/rel"

echo
echo "a path in the instructions is one word of a shell command:"
# As the engine quotes a path (wealthdb_shell_word): a plain one as it
# is (the cases above), one with a blank in double quotes, and one with
# a \$ in single quotes.
SP="$TMP/my secrets"
out="$(docker_run docker "$DECL" login --secrets-dir "$SP")"
has "a blank: the folder is made" "mkdir -p \"$SP\"" "$out"
has "a blank: the folder is 0700" "chmod 700 \"$SP\"" "$out"
has "a blank: the file is made" "touch \"$SP/testcol.env\"" "$out"
has "a blank: the file is 0600" "chmod 600 \"$SP/testcol.env\"" "$out"
has "a blank: the file to open" "open -e \"$SP/testcol.env\"" "$out"
mkdir -p "$SP"
printf "TESTCOL_USERNAME=u\nTESTCOL_PASSWORD='%s\n" "$SECRET_MARK" > "$SP/testcol.env"
out="$(docker_run docker "$DECL" login --secrets-dir "$SP")"
has "a blank: the file that is not valid" "testcol: the file \"$SP/testcol.env\" is not valid." "$out"
rm -f "$SP/testcol.env"
out="$(docker_run docker "$TMP/decl2" login --secrets-dir "$SP")"
has "a blank: a key file" "     \"$SP/testcol_key\"  The key" "$out"
out="$(docker_run docker "$TMP/decl3" login --secrets-dir "$SP")"
has "a blank: the note" "testcol: \"$SP/testcol.env\" does not exist. It can hold:" "$out"
out="$(HAS_ENV_FILE=1 TESTCOL_ENV_FILE="$TMP/sub dir/none.env" docker_run docker "$DECL" login)"
has "a blank: the env file's own folder" "mkdir -p \"$TMP/sub dir\"" "$out"
has "...and the file" "touch \"$TMP/sub dir/none.env\"" "$out"
out="$(RUN_DIR="my col" docker_run docker "$DECL" login --secrets-dir "$SP")"
has "a blank: the README" "More: \"$TMP/my col-" "$out"
out="$(docker_run docker "$DECL" login --secrets-dir "$TMP/cost \$5")"
has "a \$: the folder in single quotes" "mkdir -p '$TMP/cost \$5'" "$out"
rm -rf "$SP" "$TMP/sub dir" "$TMP/my col-"*

echo "a login that ends well names the one command that follows:"
fresh_secrets
mkdir -p "$SECRETS"
echo "$COMPLETE" > "$SECRETS/testcol.env"
CFG_DIR="$TMP/xcfg-next"
# next_run ARGS...: docker_run as a person at a terminal sees it, with
# the config in $CFG_DIR.
next_run() { WEALTHDB_SETUP_NEXT="${NEXT-1}" XDG_CONFIG_HOME="$CFG_DIR" docker_run "$@"; }
out="$(next_run docker "$DECL" login)"
has "login: docker runs" "docker=yes" "$out"
has "login, with no config yet: the setup" "Next: wealthdb config
" "$out"
has "login: exit 0" "rc=0" "$out"
mkdir -p "$CFG_DIR"
echo '{"silver_sources": [{"id": "other", "kind": "x", "path": "${WEALTHDB_DATA_ROOT}/other/other.db"}]}' > "$CFG_DIR/wealthdb.cfg"
has "login, with a config that does not read the source: the step that adds it" "Next: wealthdb config banks
" "$(next_run docker "$DECL" login)"
echo '{"silver_sources": [{"id": "t", "kind": "x", "path": "${WEALTHDB_DATA_ROOT}/testcol/testcol.db"},
    {"id": "one", "kind": "x", "path": "${WEALTHDB_DATA_ROOT}/testcol/one/one.db"}]}' > "$CFG_DIR/wealthdb.cfg"
out="$(next_run docker "$DECL" login)"
has "login, with a config that reads it: the command that does the rest" "Next: wealthdb refresh
" "$out"
lacks "...and no list of commands" "testcol download" "$out"
mkdir -p "$TMP/root-next/testcol/one"
echo data > "$TMP/root-next/testcol/testcol.db"
lacks "login, with data of it there: no line" "Next:" "$(WEALTHDB_DATA_ROOT="$TMP/root-next" next_run docker "$DECL" login)"
has "link: ...nor is another login's data its own" "Next: wealthdb refresh" "$(WEALTHDB_DATA_ROOT="$TMP/root-next" next_run docker "$DECL" link --item one)"
echo data > "$TMP/root-next/testcol/one/one.db"
lacks "link: ...its own is: no line" "Next:" "$(WEALTHDB_DATA_ROOT="$TMP/root-next" next_run docker "$DECL" link --item one)"
lacks "no terminal: no line, a scheduled run's output is as it was" "Next:" "$(NEXT='' next_run docker "$DECL" login)"
lacks "a session probe: no line" "Next:" "$(next_run docker "$DECL" login --check)"
lacks "another verb: no line" "Next:" "$(next_run docker "$DECL" download)"
lacks "a step of a run of several: no line" "Next:" "$(NEXT=0 next_run docker "$DECL" login)"
out="$(FOLD=1 next_run docker "$DECL" login)"
has "a folded login: its notice, then the line" "folded notice

Next: wealthdb refresh" "$out"
out="$(FOLD=1 NEXT=0 next_run docker "$DECL" login)"
has "a folded login as a step of a run of several: exit 0" "rc=0" "$out"
lacks "...and no notice, as the download comes next by itself" "folded notice" "$out"
lacks "...and no container" "docker=yes" "$out"
out="$(next_run host "$DECL" login)"
has "host family: the verb, then the line" "host verb ran

Next: wealthdb refresh" "$out"
# A collector that links one login at a time: the line is the login's.
has "link: a login the config reads" "Next: wealthdb refresh" "$(next_run docker "$DECL" link --item one)"
has "link: ...named as --item=NAME too" "Next: wealthdb refresh" "$(next_run docker "$DECL" link --item=one)"
has "link: a login it does not read, though its name starts one" "Next: wealthdb config banks" \
    "$(next_run docker "$DECL" link --item on)"
# Colors, as wealthdb config shows them: only when asked for here.
has "colors: the command in cyan" $'Next: \033[36mwealthdb refresh\033[0m' \
    "$(WEALTHDB_SETUP_COLOR=1 next_run docker "$DECL" login)"
lacks "no colors without a terminal" $'\033[' "$(next_run docker "$DECL" login)"
lacks "NO_COLOR: no colors" $'\033[' "$(NO_COLOR= next_run docker "$DECL" login)"
out="$(WEALTHDB_SETUP_COLOR=1 docker_run docker "$TMP/decl2" login)"
has "colors: the key files' step in bold, as every numbered step" \
    $'\033[1m3. Put these files in the secrets folder:\033[0m' "$out"
rm -f "$SECRETS/testcol.env"
# A verb that names a login is named back with it.
sed -e 's/^checks .*/checks link login/' "$DECL" > "$TMP/item.txt"
out="$(docker_run docker "$TMP/item.txt" link --item schwab)"
has "a stopped link names itself with its login" "Then run: wealthdb collect testcol link --item schwab" "$out"
out="$(docker_run docker "$TMP/item.txt" link --item)"
has "an --item with no name after it: the check goes on to its instructions" "rc=78" "$out"
has "...and names the verb alone" "Then run: wealthdb collect testcol link
" "$out"
out="$(FOLD=1 docker_run docker "$DECL" login --secrets-dir)"
has "a folded login's --secrets-dir with no folder after it: the default folder" \
    "open -e $SECRETS/testcol.env" "$out"
out="$(WEALTHDB_SETUP_NEXT=0 docker_run docker "$TMP/item.txt" link --item schwab)"
has "...and as a step of a run of several, that run" "Then run: wealthdb refresh
" "$out"
printf "TESTCOL_USERNAME=u\nTESTCOL_PASSWORD='%s\n" "$SECRET_MARK" > "$SECRETS/testcol.env"
out="$(docker_run docker "$TMP/item.txt" link --item schwab)"
has "a file that is not valid: exit 78" "rc=78" "$out"
has "a file that is not valid names the stopped link with its login" \
    "Then run: wealthdb collect testcol link --item schwab" "$out"
rm -f "$SECRETS/testcol.env"
out="$(next_run docker "$DECL" login)"
has "a login the check stops: exit 78" "rc=78" "$out"
lacks "a login the check stops: no line" "Next:" "$out"

echo "a setup probe, the check of a source with no data yet:"
probe() { WEALTHDB_SETUP_PROBE=1 docker_run "$@" login --check; }
for mode in docker host; do
    fresh_secrets
    out="$(probe "$mode" "$DECL")"
    is "$mode, no credentials: 78 at once, in one line" "testcol: not set up yet
rc=78" "$out"
    # Whatever the verbs the declaration checks (plaid's are link and setup).
    sed -e 's/^checks .*/checks link/' "$DECL" > "$TMP/probe.txt"
    has "$mode, ...of a collector whose login needs none too" "rc=78" "$(probe "$mode" "$TMP/probe.txt")"
    mkdir -p "$SECRETS"
    echo "$COMPLETE" > "$SECRETS/testcol.env"
    has "$mode, credentials in place: the session is asked for" "rc=0" "$(probe "$mode" "$DECL")"
    out="$(WEALTHDB_SETUP_PROBE=1 docker_run "$mode" "$DECL" login --help)"
    has "$mode, a help flag is no probe" "rc=0" "$out"
done
has "docker: the container starts then" "docker=yes" "$(probe docker "$DECL")"

echo "a setup of its own: the commands name its config:"
# The words the engine launcher hands the wrappers of `-c $OWN_CFG`.
OWN_CFG="$TMP/my try/wealthdb.cfg"
OWN="wealthdb -c $(wealthdb_shell_word "$OWN_CFG")"
# Exported in a subshell, as a wrapper finds them.
own() { (export WEALTHDB_CONFIG="$OWN_CFG" WEALTHDB_PROGRAM="$OWN" WEALTHDB_COLLECT="$OWN collect"; "$@"); }
cat > "$TMP/own.txt" <<'EOF'
var TESTCOL_USERNAME required plain <email> The email you sign in with
checks login link
provider On a new computer, sign in once by hand. Run
provider   wealthdb collect testcol vnc-login --mode none
provider and wealthdb says the rest.
signin To test the key, run: wealthdb collect testcol login --check
signin   wealthdb config banks
first Put the files in $XDG_DATA_HOME/wealthdb/testcol by default.
first Keep $XDG_DATA_HOME/wealthdb/testcol apart from $XDG_DATA_HOME/wealthdb/old.
first   wealthdb collect testcol link --item <name>
EOF
fresh_secrets
out="$(own docker_run docker "$TMP/own.txt" login)"
has "the stopped verb is named with the config" "Then run: $OWN collect testcol login" "$out"
lacks "...and never as the default setup's command" "Then run: wealthdb collect" "$out"
has "a command indented in a text line carries it" "     $OWN collect testcol vnc-login --mode none" "$out"
has "a command inside a sentence carries it" "To test the key, run: $OWN collect testcol login --check" "$out"
has "an engine command indented in a text line carries it" "     $OWN config banks" "$out"
has "a sentence that names wealthdb stays a sentence" "   and wealthdb says the rest." "$out"
out="$(own docker_run docker "$TMP/own.txt" link --item schwab)"
has "a stopped link names itself with its login and the config" \
    "Then run: $OWN collect testcol link --item schwab" "$out"
out="$(WEALTHDB_SETUP_NEXT=0 own docker_run docker "$TMP/own.txt" link --item schwab)"
has "...and so does the run it is a step of" "Then run: $OWN refresh" "$out"
mkdir -p "$SECRETS"
echo "$COMPLETE" > "$SECRETS/testcol.env"
out="$(WEALTHDB_SETUP_NEXT=1 own docker_run docker "$TMP/own.txt" login)"
has "a login that ends well names the next command with the config" "Next: $OWN config" "$out"
# The first step of a collector with nothing to sign in to.
first_lines() {
    (
        set -euo pipefail
        cd "$TMP" || exit 1
        HERE="$TMP/first-own"; NAME=testcol
        mkdir -p "$HERE" && cp "$TMP/own.txt" "$HERE/setup.txt"
        # shellcheck disable=SC1091
        source "$REPO/shared/wrappers/host-lib.sh"
        setup_print_first
    ) 2>&1
}
out="$(own first_lines)"
has "a first line names the setup's folder, not the default data root" \
    "testcol: Put the files in $TMP/my try/testcol by default." "$out"
has "...each time a line names it" \
    "testcol: Keep $TMP/my try/testcol apart from $TMP/my try/old." "$out"
has "...and its command carries the config" "testcol:   $OWN collect testcol link --item <name>" "$out"
# In a run of several the default setup's folder is named too.
out="$(WEALTHDB_SETUP_NEXT=0 WEALTHDB_DATA_ROOT="$TMP/root" first_lines)"
has "a run of several names the real folder" "testcol: Put the files in $TMP/root/testcol by default." "$out"
# A wrapper's help banner names the folder the same way.
printf '#!/bin/sh\n# Bronze: $XDG_DATA_HOME/wealthdb/testcol, silver: $XDG_DATA_HOME/wealthdb/silver.\nexit 0\n' \
    > "$TMP/banner.sh"
banner() {
    (
        set -euo pipefail
        cd "$TMP" || exit 1
        HERE="$TMP/first-own"; NAME=testcol
        # shellcheck disable=SC1091
        source "$REPO/shared/wrappers/host-lib.sh"
        host_print_banner "$TMP/banner.sh"
    ) 2>&1
}
out="$(own banner)"
[ "$out" = "Bronze: $TMP/my try/testcol, silver: $TMP/my try/silver." ] &&
    ok "a help banner names the setup's folder each time a line names it" || bad "the banner: $out"
out="$(banner)"
[ "$out" = 'Bronze: $XDG_DATA_HOME/wealthdb/testcol, silver: $XDG_DATA_HOME/wealthdb/silver.' ] &&
    ok "...and in the default config as the file writes it" || bad "the default banner: $out"
out="$(first_lines)"
has "the default config: a first line as the declaration writes it" \
    'testcol: Put the files in $XDG_DATA_HOME/wealthdb/testcol by default.' "$out"
has "...the line with two mentions too" \
    'testcol: Keep $XDG_DATA_HOME/wealthdb/testcol apart from $XDG_DATA_HOME/wealthdb/old.' "$out"
has "...its command too" "testcol:   wealthdb collect testcol link --item <name>" "$out"
rm -f "$SECRETS/testcol.env"
out="$(docker_run docker "$TMP/own.txt" login)"
has "the default config: the stopped verb as the declaration writes it" "Then run: wealthdb collect testcol login" "$out"
has "...an engine command too" "     wealthdb config banks" "$out"
has "...and a text line" "To test the key, run: wealthdb collect testcol login --check" "$out"
lacks "...and no config anywhere" " -c " "$out"
# Words with a quote, an & or a backslash reach the text as they are
# given: a path the launcher puts in double quotes, and one it puts in
# single quotes.
for p in "/x/it's & co/w.cfg" "/x/it's \$5 & co/w.cfg"; do
    words="wealthdb -c $(wealthdb_shell_word "$p") collect"
    out="$(WEALTHDB_COLLECT="$words" docker_run docker "$TMP/own.txt" login)"
    has "the words of $p are printed as they are" \
        "To test the key, run: $words testcol login --check" "$out"
done

echo "the setup check, host family:"
fresh_secrets
out="$(docker_run host "$DECL" login)"
has "host, no folder: exit 78" "rc=78" "$out"
has "host, no folder: the folder is made" "mkdir -p $SECRETS" "$out"
lacks "host, no folder: the verb does not run" "host verb ran" "$out"
out="$(docker_run host "$TMP/decl3" login)"
has "host, no folder, only optional: a note" "A setting that helps" "$out"
has "host, no folder, only optional: it goes on" "host verb ran" "$out"
mkdir -p "$TMP/alt"
printf '%s\n' "$COMPLETE" > "$TMP/named.env"
out="$(TESTCOL_ENV_FILE="$TMP/named.env" docker_run host "$DECL" login)"
is "host: TESTCOL_ENV_FILE names the file" "host verb ran
rc=0" "$out"
out="$(docker_run host "$DECL" load)"
is "host: an unchecked verb" "host verb ran
rc=0" "$out"
out="$(docker_run host "$DECL" login --check)"
is "host: login --check" "host verb ran
rc=0" "$out"

echo
echo "at a terminal, the check asks for what is missing and saves it:"
OWN_LINE="# Written by the wealthdb setup."
# ask ANSWERS MODE DECL ARGS...: docker_run with ANSWERS on stdin, as
# a person at a terminal types them (WEALTHDB_SETUP_ASK=1).
ask() {
    local answers="$1"
    shift
    printf '%s' "$answers" | WEALTHDB_SETUP_ASK=1 docker_run "$@"
}
# valueof FILE NAME: NAME once FILE is sourced in a subshell.
valueof() { ( set +u; source "$1" >/dev/null 2>&1; printf '%s' "${!2:-}" ); }
mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }
ENVF="$SECRETS/testcol.env"

fresh_secrets
out="$(ask $'synthetic-user\n'"$SECRET_MARK"$'\n' host "$DECL" login)"
has "asked: the verb goes on" "host verb ran" "$out"
has "asked: exit 0" "rc=0" "$out"
has "asked: the provider step comes first" "Ask the provider for access first." "$out"
has "asked: each variable by its label" "The email you sign in with: " "$out"
has "asked: ...the secret too" "Your password: " "$out"
has "asked: where it is saved" "Saved in $ENVF." "$out"
has "asked: how to stop, before the first question" "To stop here, press Ctrl+C. Nothing is saved then." "$out"
has "asked: how the sign-in runs" "A code arrives by SMS." "$out"
lacks "asked: no instructions to edit a file" "open -e" "$out"
is "asked: the file says the setup wrote it" "$OWN_LINE" "$(head -n 1 "$ENVF")"
is "asked: the file is the owner's alone" "600" "$(mode "$ENVF")"
is "asked: ...in a folder only the owner opens" "700" "$(mode "$SECRETS")"
is "asked: the username, as typed" "synthetic-user" "$(valueof "$ENVF" TESTCOL_USERNAME)"
is "asked: the secret, as typed" "$SECRET_MARK" "$(valueof "$ENVF" TESTCOL_PASSWORD)"

fresh_secrets
out="$(ask $'synthetic-user\n'"it's \$HOME \"q\""$'\n' docker "$DECL" login)"
has "asked, Docker family: the container starts" "docker=yes" "$out"
is "asked: a quote, a \$ and double quotes stay as typed" "it's \$HOME \"q\"" "$(valueof "$ENVF" TESTCOL_PASSWORD)"

printf '%s\n%s\n' "$OWN_LINE" "TESTCOL_USERNAME='synthetic-user'" > "$ENVF"
out="$(ask "$SECRET_MARK"$'\n' host "$DECL" login)"
has "the setup's own file: it asks for what is missing" "Your password: " "$out"
lacks "...and only that" "The email you sign in with: " "$out"
is "...and adds it" "$SECRET_MARK" "$(valueof "$ENVF" TESTCOL_PASSWORD)"
is "...keeping what was there" "synthetic-user" "$(valueof "$ENVF" TESTCOL_USERNAME)"

# An editor can leave the last line without its newline.
printf '%s\n%s' "$OWN_LINE" "TESTCOL_USERNAME='synthetic-user'" > "$ENVF"
out="$(ask "$SECRET_MARK"$'\n' host "$DECL" login)"
is "the setup's own file, its last line not ended: that line keeps its value" \
    "synthetic-user" "$(valueof "$ENVF" TESTCOL_USERNAME)"
is "...and the new one is a line of its own" "TESTCOL_PASSWORD='$SECRET_MARK'" "$(sed -n '3p' "$ENVF")"
is "...in a file of three lines" 3 "$(($(wc -l < "$ENVF")))"
is "...and nothing else is left in the folder" "testcol.env" "$(ls -A "$SECRETS")"

# A link to the setup's own file stays a link.
printf '%s\n%s\n' "$OWN_LINE" "TESTCOL_USERNAME='synthetic-user'" > "$TMP/linked.env"
rm -f "$ENVF"
ln -s "$TMP/linked.env" "$ENVF"
out="$(ask "$SECRET_MARK"$'\n' host "$DECL" login)"
[[ -L "$ENVF" ]] && ok "a link to the setup's own file stays a link" || bad "the link was replaced by a file"
is "...and the file it names gets the value" "$SECRET_MARK" "$(valueof "$TMP/linked.env" TESTCOL_PASSWORD)"
rm -f "$ENVF" "$TMP/linked.env"

# A write that fails leaves the old file: the new one never takes its place.
printf '%s\n%s\n' "$OWN_LINE" "TESTCOL_USERNAME='synthetic-user'" > "$ENVF"
before="$(cat "$ENVF")"
mkdir -p "$TMP/failbin"
printf '#!/bin/sh\nexit 1\n' > "$TMP/failbin/mv"
chmod +x "$TMP/failbin/mv"
out="$(PATH="$TMP/failbin:$PATH" ask "$SECRET_MARK"$'\n' host "$DECL" login)"
has "a write that fails: the instructions" "rc=78" "$out"
is "...the file as it was" "$before" "$(cat "$ENVF")"
is "...and no half-written one beside it" "testcol.env" "$(ls -A "$SECRETS")"

printf '%s\n' "TESTCOL_USERNAME='synthetic-user'" > "$ENVF"
before="$(cat "$ENVF")"
out="$(ask "$SECRET_MARK"$'\n' host "$DECL" login)"
has "a file a person wrote: never changed, the instructions instead" "rc=78" "$out"
lacks "...and nothing is asked" "Your password: " "$out"
is "...the file as it was" "$before" "$(cat "$ENVF")"

chmod 644 "$ENVF"
printf '%s\n%s\n' "$OWN_LINE" "TESTCOL_USERNAME='synthetic-user'" > "$ENVF"
out="$(ask "$SECRET_MARK"$'\n' host "$DECL" login)"
is "the setup's own file, made readable by others: its owner's alone again" "600" "$(mode "$ENVF")"

fresh_secrets
mkdir -p "$SECRETS"
printf '%s\n' "TESTCOL_USERNAME='synthetic-user'" > "$SECRETS/fallback.env"
cp "$DECL" "$TMP/decl-fallback"
echo "envfile testcol.env fallback.env" >> "$TMP/decl-fallback"
out="$(ask "$SECRET_MARK"$'\n' host "$TMP/decl-fallback" login)"
has "a fallback file the collector reads: the instructions instead" "rc=78" "$out"
lacks "...and nothing is asked" "Your password: " "$out"
[[ ! -e "$ENVF" ]] && ok "...and no first file is made to hide it" || bad "a first file was made: $(cat "$ENVF")"

fresh_secrets
out="$(TESTCOL_ENV_FILE="$TMP/alt/named.env" ask $'synthetic-user\n'"$SECRET_MARK"$'\n' host "$DECL" login)"
has "TESTCOL_ENV_FILE outside the secrets folder: the instructions" "rc=78" "$out"
lacks "...and nothing is asked" "The email you sign in with: " "$out"
[[ ! -e "$TMP/alt/named.env" ]] && ok "...and no secret is saved there" || bad "a file was saved outside the secrets folder"
fresh_secrets
out="$(TESTCOL_ENV_FILE="$SECRETS/named.env" ask $'synthetic-user\n'"$SECRET_MARK"$'\n' host "$DECL" login)"
has "TESTCOL_ENV_FILE in the secrets folder: asked" "host verb ran" "$out"
is "...and saved there" "$SECRET_MARK" "$(valueof "$SECRETS/named.env" TESTCOL_PASSWORD)"

fresh_secrets
out="$(ask $'synthetic-user\n' host "$DECL" login)"
has "input that ends before the last answer: the instructions" "rc=78" "$out"
[[ ! -e "$ENVF" ]] && ok "...and nothing is saved" || bad "a file was saved: $(cat "$ENVF")"

# A secret's prompt is followed by the line break its hidden input
# lacks, a plain one's is not: the line after the one the prompt ends
# tells them apart.
after_prompt() {
    awk -v p="$1: " 'substr($0, length($0) - length(p) + 1) == p { getline; print "[" $0 "]"; exit }' <<<"$2"
}
fresh_secrets
out="$(ask $'synthetic-user\n'"$SECRET_MARK"$'\n' host "$DECL" login)"
is "a secret is read hidden" "[]" "$(after_prompt "Your password" "$out")"
sed 's/ secret / secrte /' "$DECL" > "$TMP/decl-kind"
fresh_secrets
out="$(ask $'synthetic-user\n'"$SECRET_MARK"$'\n' host "$TMP/decl-kind" login)"
is "...and so is a value of a kind misspelled" "[]" "$(after_prompt "Your password" "$out")"

fresh_secrets
out="$(ask $'\n\n\n' host "$DECL" login)"
has "a required value left empty is asked again" "A value is needed here." "$out"
has "...three times, then the instructions" "rc=78" "$out"
has "...which name the file to write" "touch $ENVF" "$out"
[[ ! -e "$ENVF" ]] && ok "...and nothing is saved" || bad "a file was saved: $(cat "$ENVF")"
out="$(WEALTHDB_SETUP_NEXT=0 ask $'synthetic-user\n\n' host "$DECL" login)"
has "in a run of several, Enter leaves the source for later" "rc=78" "$out"
has "...as the lines above the questions say" "If you do not have them yet, press Enter to go on without
   testcol. Nothing is saved then, and the next run asks again." "$out"
lacks "...with nothing asked again" "A value is needed here." "$out"
lacks "...and no long instructions" "open -e" "$out"
[[ ! -e "$ENVF" ]] && ok "...and nothing is saved" || bad "a file was saved: $(cat "$ENVF")"

cp "$DECL" "$TMP/decl-opt"
echo "var TESTCOL_NOTE optional plain <note> A note for the provider" >> "$TMP/decl-opt"
fresh_secrets
out="$(ask $'synthetic-user\n'"$SECRET_MARK"$'\n\n' host "$TMP/decl-opt" login)"
has "an optional value: Enter skips it" "host verb ran" "$out"
lacks "...and it gets no line" "TESTCOL_NOTE" "$(cat "$ENVF")"

fresh_secrets
out="$(printf 'x\n' | WEALTHDB_SETUP_ASK=0 docker_run host "$DECL" login)"
has "WEALTHDB_SETUP_ASK=0: the instructions" "rc=78" "$out"
lacks "...and nothing asked" "The email you sign in with: " "$out"

cp "$DECL" "$TMP/decl-key"
echo "keyfile testcol_key The key the provider issued" >> "$TMP/decl-key"
fresh_secrets
out="$(ask $'synthetic-user\n'"$SECRET_MARK"$'\n' host "$TMP/decl-key" login)"
has "a key file missing: the instructions" "rc=78" "$out"
lacks "...since a file cannot be typed" "The email you sign in with: " "$out"

lacks "no output ever holds a value from an env file" "$SECRET_MARK" "$(cat "$ALL")"
lacks "no output ever holds the username" "synthetic-user" "$(cat "$ALL")"

# ---- every collector's declaration ------------------------------------

echo
echo "the setup declarations:"

KEYWORDS=" var alias flag envfile keyfile session checks skip provider signin first then files docs "

# validate NAME DECL: print one line per fault of the declaration.
validate() {
    local name="$1" decl="$2" kw rest n need kind shape label a b vars=" " f has_verbs
    # The verbs the collector answers, by its wrapper's help.
    has_verbs=" $(HOME="$TMP/home" "$REPO/collectors/$name/$name" help < /dev/null 2>/dev/null | verbs | tr '\n' ' ')"
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ -z "$line" || "$line" == \#* ]] && continue
        kw="${line%% *}"
        rest="${line#"$kw" }"
        [[ "$KEYWORDS" == *" $kw "* ]] || { echo "unknown keyword '$kw'"; continue; }
        case "$kw" in
            var)
                read -r n need kind shape label <<< "$rest"
                [[ "$n" =~ ^[A-Z][A-Z0-9_]*$ ]] || echo "bad name '$n'"
                [[ "$need" == required || "$need" == optional ]] || echo "$n: need '$need'"
                [[ "$kind" == secret || "$kind" == plain ]] || echo "$n: kind '$kind'"
                [[ -n "$shape" && "$shape" != *"'"* ]] || echo "$n: bad shape"
                [[ -n "$label" && ${#label} -le 60 ]] || echo "$n: no label, or one over 60 columns"
                vars+="$n "
                ;;
            alias|flag)
                read -r a b <<< "$rest"
                [[ "$vars" == *" $a "* ]] || echo "$kw of an undeclared '$a'"
                [[ -n "$b" ]] || echo "$kw $a: nothing given"
                ;;
            provider|signin|first)
                [[ ${#rest} -le 66 ]] || echo "$kw line over 66 columns"
                ;;
            then)
                # A verb of the collector and its flags. The download
                # comes after it by itself.
                [[ "$rest" =~ ^[a-z][a-z-]*(\ --[a-z-]+(\ [a-z0-9-]+)?)*$ ]] ||
                    echo "then '$rest' is no verb with its flags"
                [[ "$has_verbs" == *" ${rest%% *} "* ]] || echo "then: the wrapper has no verb '${rest%% *}'"
                [[ "${rest%% *}" != download ]] || echo "then: a first run downloads by itself"
                ;;
            checks)
                for a in $rest; do
                    [[ "$has_verbs" == *" $a "* ]] || echo "checks: the wrapper has no verb '$a'"
                done
                ;;
            files)
                [[ "$rest" =~ ^[A-Za-z0-9._-]+$ ]] || echo "files '$rest' is no name in the data folder"
                ;;
            docs)
                grep -qE "^#+ $rest\$" "$REPO/collectors/$name/README.md" ||
                    echo "docs: no section '$rest' in README.md"
                ;;
            envfile)
                for f in $rest; do [[ "$f" == *.env ]] || echo "envfile '$f'"; done
                ;;
        esac
    done < "$decl"
}

# wrapper_env_vars WRAPPER: the ENV_VARS the wrapper forwards, one per
# line, every assignment of it in the file (schwab-api sets it in a
# branch).
wrapper_env_vars() {
    awk '/ENV_VARS=\(/ {f=1} f {print} f && /\)/ {f=0}' "$1" |
        sed -e 's/.*ENV_VARS=(//' -e 's/[()\\]/ /g' | tr ' ' '\n' | grep -E '^[A-Z]'
}

# The forwarded names that are no sign-in credential, and why.
#   angellist: explore pre-fills its form with them; login and download
#              read none (README.md).
#   BINANCE_API_KEY, COINTRACKING_TIMEZONES: settings of load, from the
#              shell or cointracking.cfg, not cointracking.env.
NOT_CREDENTIALS=" ANGELLIST_USERNAME ANGELLIST_PASSWORD BINANCE_API_KEY COINTRACKING_TIMEZONES "

# A credential-shaped name in a collector's code.
CRED_RE='"[A-Z][A-Z0-9_]*_(USERNAME|EMAIL|LOGIN|LOGIN_ID|PASSWORD|SECRET|CLIENT_ID|CLIENT_SECRET|API_KEY|CONTRACT_NUMBER|REGION)"'

printf '%s\n' "checks login dowload" "then vnc-logn --mode none" "then download" > "$TMP/misspelled.txt"
is "a verb the wrapper does not have is a fault" \
    "checks: the wrapper has no verb 'dowload'
then: the wrapper has no verb 'vnc-logn'
then: a first run downloads by itself" "$(validate fidelity-web "$TMP/misspelled.txt")"
for d in "$REPO"/collectors/*/; do
    name="$(basename "$d")"
    w="$d$name"
    [[ -x "$w" ]] || continue
    decl="${d}setup.txt"
    if [[ ! -f "$decl" ]]; then
        bad "$name has no setup.txt"
        continue
    fi
    faults="$(validate "$name" "$decl")"
    is "$name: setup.txt is valid" "" "$faults"

    declared=" $(awk '$1 == "var" {print $2} $1 == "alias" {print $3}' "$decl" | tr '\n' ' ') "
    forwarded=" $(wrapper_env_vars "$w" | tr '\n' ' ') "
    if [[ "$forwarded" != "  " ]]; then
        for v in $declared; do
            [[ "$forwarded" == *" $v "* ]] || bad "$name: $v is declared but not in ENV_VARS"
        done
        for v in $forwarded; do
            [[ "$declared" == *" $v "* || "$NOT_CREDENTIALS" == *" $v "* ]] ||
                bad "$name: ENV_VARS forwards $v, which setup.txt does not declare"
        done
        ok "$name: declared and forwarded variables agree"
    elif [[ "$declared" != "  " ]]; then
        # A host wrapper: it sources each env file the declaration names.
        for f in $(awk '$1 == "envfile" {print $2}' "$decl"); do
            if [[ "$f" == "$name.env" ]]; then
                grep -qE 'host_source_env_file$' "$w" || bad "$name: $f is never sourced"
            else
                grep -qE "host_source_env_file ${f%.env}( |;|\$)" "$w" || bad "$name: $f is never sourced"
            fi
        done
        [[ -n "$(awk '$1 == "envfile"' "$decl")" ]] ||
            grep -qE 'host_source_env_file$' "$w" || bad "$name: $name.env is never sourced"
        ok "$name: the wrapper sources the env files it declares"
    fi

    code=" $(find "$d" -name '*.py' -not -path '*/tests/*' -not -name 'test_*' \
        -not -name conftest.py -not -path '*/.venv/*' -exec cat {} + |
        grep -oE "$CRED_RE" | tr -d '"' | sort -u | tr '\n' ' ') "
    missing=""
    for v in $code; do
        [[ "$declared" == *" $v "* || "$NOT_CREDENTIALS" == *" $v "* ]] || missing+=" $v"
    done
    is "$name: every credential its code reads is declared" "" "$missing"
done

# ---- every collector's login ------------------------------------------

echo
echo "login on each collector, from an empty secrets folder:"

# fleet_run NAME ROOT ARGS...: the collector's wrapper and setup.txt in a
# tree of their own (no .venv), with stub docker and python3. FLEET_NEXT=1
# asks for the line a login ends with, as a terminal does. FLEET_ENV
# holds more NAME=VALUE pairs for the wrapper's environment.
cat > "$TMP/bin/python3" <<'EOF'
#!/usr/bin/env bash
echo "python3 ran"
EOF
chmod +x "$TMP/bin/python3"
fleet_run() {
    local name="$1" root="$2"
    shift 2
    mkdir -p "$root/tree/collectors/$name" "$root/tree/shared/wrappers" "$root/home"
    cp -p "$REPO/collectors/$name/$name" "$REPO/collectors/$name/setup.txt" \
        "$root/tree/collectors/$name/"
    cp -p "$REPO/shared/wrappers/"*.sh "$root/tree/shared/wrappers/"
    env -i PATH="$TMP/bin:/usr/bin:/bin" HOME="$root/home" LC_ALL=C TMPDIR="$TMP" \
        XDG_DATA_HOME="$root/xd" XDG_CACHE_HOME="$root/xc" XDG_CONFIG_HOME="$root/xcfg" \
        STUB_LOG="$root/stub.log" WEALTHDB_SETUP_NEXT="${FLEET_NEXT:-}" \
        WEALTHDB_CONTAINER_ENGINE=existing \
        ${FLEET_ENV[@]+"${FLEET_ENV[@]}"} \
        "$root/tree/collectors/$name/$name" "$@" < /dev/null 2>&1
    echo "rc=$?"
}

for d in "$REPO"/collectors/*/; do
    name="$(basename "$d")"
    [[ -x "$d$name" && -f "${d}setup.txt" ]] || continue
    root="$TMP/fleet-$name"
    mkdir -p "$root/home/.secrets"
    out="$(fleet_run "$name" "$root" login)"
    required="$(awk '$1 == "var" && $3 == "required" {print $2}' "${d}setup.txt")"
    keys="$(awk '$1 == "keyfile" {print $2}' "${d}setup.txt")"
    if [[ -n "$required$keys" ]] && grep -qw login <<< "$(awk '$1 == "checks"' "${d}setup.txt")"; then
        has "$name: login stops with 78" "rc=78" "$out"
        for v in $required; do
            has "$name: login names $v" "$v='" "$out"
        done
        has "$name: login says to run it again" "Then run: wealthdb collect $name login" "$out"
        lacks "$name: no container starts" "  run" "$(cat "$root/stub.log" 2>/dev/null)"
        lacks "$name: no script runs" "python3 ran" "$out"
    else
        has "$name: login goes on" "rc=0" "$out"
    fi
done

for name in plaid manual svb; do
    root="$TMP/first-$name"
    mkdir -p "$root/home/.secrets"
    [[ $name == plaid ]] &&
        printf "PLAID_CLIENT_ID='x'\nPLAID_SECRET='%s'\n" "$SECRET_MARK" > "$root/home/.secrets/plaid.env"
    out="$(fleet_run "$name" "$root" login)"
    has "$name: login exits 0" "rc=0" "$out"
    case $name in
        plaid)  has "plaid: login names link as the first step" \
                    "wealthdb collect plaid link --item <name>" "$out" ;;
        manual) has "manual: login explains the CSVs" "positions.csv" "$out" ;;
        svb)    has "svb: login explains the statement folder" "bronze/" "$out" ;;
    esac
    lacks "$name: no value printed" "$SECRET_MARK" "$out"
done

# A collector with nothing to sign in to prints the `first` lines of its
# declaration, and its login ends with the command that follows it.
for name in manual svb curves; do
    root="$TMP/next-$name"
    mkdir -p "$root/home/.secrets"
    first="$(sed -n 's/^first //p' "$REPO/collectors/$name/setup.txt" | sed -n '1p')"
    last="$(sed -n 's/^first //p' "$REPO/collectors/$name/setup.txt" | sed -n '$p')"
    out="$(FLEET_NEXT=1 fleet_run "$name" "$root" login)"
    has "$name: login exits 0" "rc=0" "$out"
    has "$name: login prints the declaration's first step" "$name: $first" "$out"
    has "$name: ...to its last line" "$name: $last" "$out"
    has "$name: login ends with the one command to run next" "Next: wealthdb config
" "$out"
    lacks "$name: no script runs" "python3 ran" "$out"
    out="$(fleet_run "$name" "$root" login)"
    lacks "$name: no terminal, no such line" "Next:" "$out"
    out="$(FLEET_NEXT=1 fleet_run "$name" "$root" login --check)"
    lacks "$name: a session probe ends with none" "Next:" "$out"
    out="$(FLEET_NEXT=0 fleet_run "$name" "$root" login)"
    has "$name: as a step of a run of several, the first step" "$name: $first" "$out"
    # refresh runs no login of curves, which are public.
    [[ $name == curves ]] || lacks "$name: ...and no command" "wealthdb " "$out"
done
for name in manual svb; do
    out="$(FLEET_NEXT=1 fleet_run "$name" "$TMP/next-$name" download)"
    has "$name: download prints the first step too" \
        "$name: $(sed -n 's/^first //p' "$REPO/collectors/$name/setup.txt" | sed -n '1p')" "$out"
    lacks "$name: download ends with no next command" "Next:" "$out"
done

# A collector whose sign-in folds into its download, and one whose key is
# the credential: `login` has nothing to do, and says what does it. As a
# step of a run of several, which does it, it names no command.
for d in "$REPO"/collectors/*/; do
    name="$(basename "$d")"
    case "$name" in
        fred|ubs-psn) ;;
        *) grep -q '^if wrapper_login_folds' "$d$name" 2>/dev/null || continue ;;
    esac
    root="$TMP/run-$name"
    mkdir -p "$root/home/.secrets"
    awk '$1 == "var" {print $2 "=complete"}' "${d}setup.txt" > "$root/home/.secrets/$name.env"
    for k in $(awk '$1 == "keyfile" {print $2}' "${d}setup.txt"); do : > "$root/home/.secrets/$k"; done
    out="$(fleet_run "$name" "$root" login)"
    has "$name: a login with nothing to do exits 0" "rc=0" "$out"
    has "$name: ...and says so" "$name: " "$out"
    out="$(FLEET_NEXT=0 fleet_run "$name" "$root" login)"
    has "$name: as a step of a run of several it exits 0" "rc=0" "$out"
    lacks "$name: ...and names no verb to run" "download" "$out"
    lacks "$name: ...nor a command" "wealthdb " "$out"
    case "$name" in fred|ubs-psn) has "$name: ...but says where its key is read" "secrets folder." "$(tr '\n' ' ' <<<"$out")" ;; esac
done

# A setup of its own: a wrapper's own text names the config in the
# command it tells a person to run, and the declaration's text names the
# setup's folder.
echo
echo "the wrappers' own texts, for a setup of its own:"
FLEET_CFG="$TMP/try/wealthdb.cfg"
FLEET_ENV=(WEALTHDB_CONFIG="$FLEET_CFG" WEALTHDB_PROGRAM="wealthdb -c $FLEET_CFG"
           WEALTHDB_COLLECT="wealthdb -c $FLEET_CFG collect")
for name in manual svb curves refdata fred ubs-psn; do
    root="$TMP/own-$name"
    mkdir -p "$root/home/.secrets"
    case $name in
        fred)    printf "FRED_API_KEY='%s'\n" "$SECRET_MARK" > "$root/home/.secrets/fred.env" ;;
        ubs-psn) printf "UBS_PSN_CLIENT_ID='x'\n" > "$root/home/.secrets/ubs-psn.env"
                 : > "$root/home/.secrets/ubs_psn_key" ;;
    esac
    verb=load
    case $name in manual|svb) ;; *) verb="login --check" ;; esac
    out="$(FLEET_NEXT=1 fleet_run "$name" "$root" login)"
    has "$name: login exits 0" "rc=0" "$out"
    has "$name: its text names the command with the config" "wealthdb -c $FLEET_CFG collect $name $verb" "$out"
    lacks "$name: ...and never the default setup's" "wealthdb collect $name" "$out"
    lacks "$name: no value printed" "$SECRET_MARK" "$out"
done
out="$(FLEET_NEXT=1 fleet_run manual "$TMP/own-manual" login)"
has "manual: the data folder is the setup's" "the data folder, $TMP/try/manual by default." "$out"
has "manual: the next command is the setup's" "Next: wealthdb -c $FLEET_CFG config" "$out"
out="$(FLEET_NEXT=1 fleet_run svb "$TMP/own-svb" login)"
has "svb: the statement folder is the setup's" "folder of the data folder, $TMP/try/svb/bronze" "$out"
unset FLEET_ENV

echo
summary "setup check tests"
