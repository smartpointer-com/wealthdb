#!/usr/bin/env bash
# Behavior tests for host-lib's helpers: host_has_flag,
# host_print_banner, the SILVER_DB_GIVEN that host_resolve_dirs sets,
# host_begin, host_run and host_login_probe, run in a small wrapper
# whose interpreter is a stub that prints its argv, and the environment
# an installed copy makes from a requirements.lock (host_make_env,
# host_env_status), with a stub Python and pip.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
sandbox_env "$TMP"

# shellcheck disable=SC1091
source "$HERE/../host-lib.sh"

echo "host_has_flag:"
host_has_flag --check --dry-run --check && ok "finds the flag among others" \
    || bad "misses a flag among others"
host_has_flag --check --checks x && bad "matches a longer word" \
    || ok "matches whole arguments only"
host_has_flag --check "a --check b" && bad "matches inside an argument" \
    || ok "does not look inside an argument"
host_has_flag --check && bad "matches an empty list" \
    || ok "an empty list holds no flag"

echo "host_print_banner:"
printf '#!/bin/bash\n# first line\n#\n#   indented\nset -e\n# not banner\n' > "$TMP/wrapper"
banner="$(host_print_banner "$TMP/wrapper")"
[[ "$banner" == $'first line\n\n  indented' ]] && ok "prints the header up to the first code line" \
    || bad "banner was: $banner"

echo "SILVER_DB_GIVEN:"
# given ARGS...: SILVER_DB_GIVEN after host_resolve_dirs load ARGS.
given() {
    (
        NAME=testcol; ENV_PREFIX=TESTCOL
        host_resolve_dirs load "$@" >/dev/null 2>&1 || exit 1
        echo "$SILVER_DB_GIVEN"
    )
}
[[ "$(given)" == 0 ]] && ok "no flag and no variable: 0" || bad "default: $(given)"
[[ "$(given --silver-db "$TMP/x.db")" == 1 ]] && ok "--silver-db: 1" \
    || bad "--silver-db: $(given --silver-db "$TMP/x.db")"
[[ "$(given --silver-db="$TMP/x.db")" == 1 ]] && ok "--silver-db=PATH: 1" \
    || bad "--silver-db=PATH: $(given --silver-db="$TMP/x.db")"
[[ "$(TESTCOL_SILVER_DB="$TMP/x.db" given)" == 1 ]] && ok "TESTCOL_SILVER_DB: 1" \
    || bad "TESTCOL_SILVER_DB: $(TESTCOL_SILVER_DB="$TMP/x.db" given)"

# needs_value FLAG: the output and the status of host_resolve_dirs with
# FLAG as its last argument.
needs_value() {
    (
        set -euo pipefail
        NAME=testcol; ENV_PREFIX=TESTCOL
        host_resolve_dirs load --force "$1"
    ) 2>&1
    echo "rc=$?"
}
for flag in --secrets-dir --data-dir --silver-db; do
    [[ "$(needs_value "$flag")" == "testcol: $flag needs a value."$'\n'"rc=2" ]] \
        && ok "$flag with no value after it: a usage error (2) that says so" \
        || bad "$flag with no value: $(needs_value "$flag")"
done

echo "host_begin, host_run, host_login_probe:"
mkdir -p "$TMP/col/.venv/bin"
printf '#!/bin/sh\nprintf "%%s\\n" "$@"\n' > "$TMP/col/.venv/bin/python"
chmod +x "$TMP/col/.venv/bin/python"
cat > "$TMP/col/col" <<EOF
#!/usr/bin/env bash
# col: the banner.
set -euo pipefail
HERE="\$(cd "\$(dirname "\$0")" && pwd)"
NAME=col
source "$HERE/../host-lib.sh"
host_begin login load -- "\$@"
case "\$VERB" in
    login)
        host_login_probe probe.py --key "\$SECRETS_DIR/k"
        echo "col: no-op." >&2
        ;;
    load) host_run load.py --bronze-dir "\$DATA_DIR" ;;
esac
EOF
chmod +x "$TMP/col/col"
col() { "$TMP/col/col" "$@" 2>&1; }
check() { if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1 (got '$2', want '$3')"; fi; }
check "no verb prints the banner" "$(col)" "col: the banner."
check "-h prints the banner" "$(col -h)" "col: the banner."
check "an unknown verb names the verbs" "$(col bogus)" \
    "col: unknown command 'bogus' (expected: login|load)"
col bogus >/dev/null; check "an unknown verb exits 2" "$?" 2
[[ -e "$XDG_DATA_HOME/wealthdb/col" ]] && bad "an unknown verb made the data dir" \
    || ok "an unknown verb makes no data dir"
check "host_run passes its args, then the forwarded ones" \
    "$(col load --data-dir "$TMP/d" --force | tr '\n' ' ')" \
    "$TMP/col/load.py --bronze-dir $TMP/d --force "
check "an unset ENV_PREFIX comes from NAME" \
    "$(COL_DATA_DIR="$TMP/e" col load | tr '\n' ' ')" "$TMP/col/load.py --bronze-dir $TMP/e "
check "a bare login prints the notice" "$(col login)" "col: no-op."
col login >/dev/null; check "a bare login exits 0" "$?" 0
check "login --check runs the probe" \
    "$(col login --check --secrets-dir "$TMP/s" | tr '\n' ' ')" \
    "$TMP/col/probe.py --key $TMP/s/k --check "
printf '#!/bin/sh\necho "colors=${PYTHON_COLORS-unset}"\n' > "$TMP/col/.venv/bin/python"
check "host_run turns Python's color off, whatever the caller set" \
    "$(PYTHON_COLORS=1 FORCE_COLOR=1 col load)" "colors=0"

echo "a collector with no .venv:"
# The interpreter is the one ./configure recorded: a stub that prints
# the folder it would import the shared library from, then its argv.
rm -rf "$TMP/col/.venv"
printf '#!/bin/sh\necho "path=$PYTHONPATH"\nprintf "%%s\\n" "$@"\n' > "$TMP/py"
chmod +x "$TMP/py"
printf 'ENGINE=native\nPYTHON=%s\n' "$TMP/py" > "$TMP/native.mk"
ROOT="$(cd "$HERE/../../.." && pwd)"
printf '# the tests\npytest>=8,<9\n' > "$TMP/col/requirements.txt"
out="$(WEALTHDB_BUILD_CONFIG="$TMP/native.mk" PYTHONPATH= col load --data-dir "$TMP/d" | tr '\n' ' ')"
check "one that needs the standard library alone runs on the recorded Python, with the shared library found" \
    "$out" "path=$ROOT/shared/collectorkit $TMP/col/load.py --bronze-dir $TMP/d "
out="$(WEALTHDB_BUILD_CONFIG="$TMP/native.mk" PYTHONPATH=/mine col load --data-dir "$TMP/d" | sed -n '1p')"
check "a PYTHONPATH that is set comes after the shared library" "$out" "path=$ROOT/shared/collectorkit:/mine"
printf 'pytest>=8,<9\nparamiko>=4.0\n' > "$TMP/col/requirements.txt"
out="$(WEALTHDB_BUILD_CONFIG="$TMP/native.mk" col load --data-dir "$TMP/d")"
check "one that needs a package says how to build it" "$out" \
    "col: its Python packages are not installed. In a checkout, run: make build-col"
WEALTHDB_BUILD_CONFIG="$TMP/native.mk" col load >/dev/null; check "and exits 2" "$?" 2
rm -f "$TMP/col/requirements.txt"
out="$(WEALTHDB_BUILD_CONFIG="$TMP/native.mk" col load --data-dir "$TMP/d" | sed -n '2p')"
check "one with no requirements file runs" "$out" "$TMP/col/load.py"

echo "an installed copy of a collector that needs packages:"
# The same wrapper on helpers in a tree with no Makefile. Its Python is
# a stub: -c prints the target STUB_TARGET names, -m venv DIR makes DIR
# with a Python whose pip logs its arguments, takes a second to install
# on STUB_PIP_SLOW and fails on STUB_PIP_FAIL or STUB_CHECK_FAIL, and
# which prints its PYTHONPATH and argv when it runs a script. Nothing is
# fetched.
mkdir -p "$TMP/copy/shared/wrappers" "$TMP/copy/collectors/col"
cp "$HERE"/../*.sh "$TMP/copy/shared/wrappers/"
cp "$TMP/col/load.py" "$TMP/copy/collectors/col/" 2>/dev/null || : > "$TMP/copy/collectors/col/load.py"
sed "s#$HERE/../host-lib.sh#$TMP/copy/shared/wrappers/host-lib.sh#" "$TMP/col/col" > "$TMP/copy/collectors/col/col"
chmod +x "$TMP/copy/collectors/col/col"
printf 'pytest>=8,<9\nparamiko>=4.0\n' > "$TMP/copy/collectors/col/requirements.txt"
LOG="$TMP/stub.log"
cat > "$TMP/env-python" <<'EOF'
#!/bin/sh
if [ "$1" = -m ] && [ "$2" = pip ]; then
    shift 2
    echo "pip $*" >> "$STUB_LOG"
    case "$1" in
        install) [ -z "${STUB_PIP_SLOW:-}" ] || sleep 1; [ -z "${STUB_PIP_FAIL:-}" ] ;;
        check) [ -z "${STUB_CHECK_FAIL:-}" ] ;;
    esac
    exit $?
fi
[ "$1" = -c ] && exit 0
echo "env path=$PYTHONPATH"
printf '%s\n' "$@"
EOF
cat > "$TMP/base-python" <<EOF
#!/bin/sh
case "\$1" in
    -c) echo "\${STUB_TARGET:-macos-arm64-cp313}" ;;
    -m) echo "venv \$3" >> "\$STUB_LOG"; mkdir -p "\$3/bin"; cp "$TMP/env-python" "\$3/bin/python" ;;
esac
EOF
chmod +x "$TMP/env-python" "$TMP/base-python"
printf 'ENGINE=native\nPYTHON=%s\n' "$TMP/base-python" > "$TMP/copy.mk"
H="sha256:$(printf 'a%.0s' $(seq 64))"
G="sha256:$(printf 'b%.0s' $(seq 64))"
# lock HASH: the copy's lock, its paramiko of HASH.
lock() {
    printf '# a lock\n\n[macos-arm64-cp313] 3 MB\nparamiko==4.0.0 --hash=%s\nbcrypt==5.0.0 --hash=%s\n\n[linux-x86_64-cp312] 4 MB\nparamiko==4.0.0 --hash=%s\n' \
        "$1" "$G" "$G" > "$TMP/copy/collectors/col/requirements.lock"
}
copy() { STUB_LOG="$LOG" WEALTHDB_BUILD_CONFIG="$TMP/copy.mk" "$TMP/copy/collectors/col/col" "$@"; }
ENV="$XDG_CACHE_HOME/wealthdb/venv/col"

out="$(copy load --data-dir "$TMP/d" 2>&1)"; rc=$?
check "with no requirements.lock it names the checkout" "$out" \
    "col: its Python packages are not installed, and this copy has no requirements.lock for them. Run this collector from a checkout."
check "and exits 2" "$rc" 2

lock "$H"
out="$(STUB_TARGET=linux-arm64-cp312 copy load --data-dir "$TMP/d" 2>&1)"; rc=$?
check "a computer the lock has no section for is named, with the sections there are" "$out" \
    "col: its Python packages are locked for macos-arm64-cp313, linux-x86_64-cp312, and this computer is linux-arm64-cp312. Run this collector from a checkout."
check "and exits 2" "$rc" 2
[[ -e "$ENV" ]] && bad "it made an environment" || ok "it makes no environment"

: > "$LOG"
err="$(copy load --data-dir "$TMP/d" 2>&1 >/dev/null)"
out="$(copy load --data-dir "$TMP/d" 2>/dev/null | tr '\n' ' ')"
check "the first run says what it fetches, and how much" "$err" "col: fetching its Python packages (3 MB), once."
check "it makes the environment from the recorded Python, then installs and checks the wheels" "$(cat "$LOG")" \
"venv $ENV
pip install --quiet --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes -r $ENV/requirements.txt
pip check"
check "pip takes the section of this computer, its header left out" "$(cat "$ENV/requirements.txt")" \
"paramiko==4.0.0 --hash=$H
bcrypt==5.0.0 --hash=$G"
check "the next run starts on the environment, with the shared library, and fetches nothing" "$out" \
    "env path=$TMP/copy/shared/collectorkit $TMP/copy/collectors/col/load.py --bronze-dir $TMP/d "
check "...nor makes anything" "$(wc -l < "$LOG" | tr -d ' ')" 3

: > "$LOG"
lock "$G"
err="$(copy load --data-dir "$TMP/d" 2>&1 >/dev/null)"
check "a lock whose section for this computer changed makes the environment again" "$err" \
    "col: fetching its Python packages (3 MB), once."
check "...from the start" "$(head -n 1 "$LOG")" "venv $ENV"

: > "$LOG"
printf '\n[linux-arm64-cp312] 4 MB\nparamiko==4.0.0 --hash=%s\n' "$H" >> "$TMP/copy/collectors/col/requirements.lock"
err="$(copy load --data-dir "$TMP/d" 2>&1 >/dev/null)"
check "a lock that changed only elsewhere keeps the environment" "$err$(cat "$LOG")" ""

: > "$LOG"
printf '#!/bin/sh\nexit 1\n' > "$ENV/bin/python"
err="$(copy load --data-dir "$TMP/d" 2>&1 >/dev/null)"
check "an environment whose Python no longer starts is made again" "$err" \
    "col: fetching its Python packages (3 MB), once."
check "...from the start" "$(head -n 1 "$LOG")" "venv $ENV"

rm -rf "$ENV"; : > "$LOG"
STUB_PIP_SLOW=1 copy load --data-dir "$TMP/d" > "$TMP/run1" 2>&1 &
p1=$!
STUB_PIP_SLOW=1 copy load --data-dir "$TMP/d" > "$TMP/run2" 2>&1 &
p2=$!
wait "$p1"; rc1=$?
wait "$p2"; rc2=$?
check "two runs at once both run" "$rc1 $rc2" "0 0"
check "...and make the environment once: the second waits for the first" \
    "$(grep -c '^venv ' "$LOG") $(cat "$TMP/run1" "$TMP/run2" | grep -c 'fetching')" "1 1"

rm -rf "$ENV"; : > "$LOG"
lock "$H"
out="$(STUB_PIP_FAIL=1 copy load --data-dir "$TMP/d" 2>&1)"; rc=$?
check "a failed fetch says to check the network" "$(tail -n 1 <<<"$out")" \
    "col: its Python packages could not be fetched. Check the network, then run this again."
check "and exits 2" "$rc" 2
err="$(copy load --data-dir "$TMP/d" 2>&1 >/dev/null)"
check "the next run makes it again" "$err" "col: fetching its Python packages (3 MB), once."

rm -rf "$ENV"
out="$(STUB_CHECK_FAIL=1 copy load --data-dir "$TMP/d" 2>&1)"; rc=$?
check "wheels that do not fit together stop the verb" "$(tail -n 1 <<<"$out")" \
    "col: the packages of $TMP/copy/collectors/col/requirements.lock do not fit together on macos-arm64-cp313."
check "and exit 2" "$rc" 2
[[ -e "$ENV/.stamp" ]] && bad "it counted the environment as made" || ok "it does not count the environment as made"

echo "host_env_status:"
status() {
    (
        # shellcheck disable=SC1091
        source "$TMP/copy/shared/wrappers/host-lib.sh"
        STUB_LOG="$LOG" WEALTHDB_BUILD_CONFIG="$TMP/copy.mk" host_env_status
    )
}
mkdir -p "$TMP/copy/collectors/other"
printf '# a lock\n\n[linux-x86_64-cp312] 4 MB\nxlrd==2.0.2 --hash=%s\n' "$G" > "$TMP/copy/collectors/other/requirements.lock"
check "it lists each locked collector: made, or none for this computer" "$(status)" \
"Python packages, fetched once at a collector's first run:
  col            not yet
  other          none for macos-arm64-cp313"
copy load --data-dir "$TMP/d" >/dev/null 2>&1
check "a collector whose environment is made is fetched" "$(status | sed -n 2p)" "  col            fetched"
touch "$TMP/copy/Makefile"
check "a checkout lists nothing" "$(status)" ""

summary "host helper tests"
