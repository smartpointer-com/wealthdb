#!/usr/bin/env bash
# Behavior test of `wealthdb collect plaid setup`, the first collection
# of one bank, with the collector's scripts stood in for:
#   - a bank not linked yet: link, then download its whole history, then
#     load it, each by the wrapper's own verb;
#   - a bank linked already: no link (it would open in update mode), the
#     download and the load;
#   - a download that came back short (exit 4), as Plaid's often does
#     right after a link, is loaded all the same; a run of `wealthdb
#     refresh` is told (exit 4);
#   - a step that fails stops the run with its exit status, and the run
#     names the command that goes on from there;
#   - a run that ends well names the one command that follows it:
#     `wealthdb refresh`, or the setup when the config does not read the
#     bank; the steps name none, and neither does a run of `wealthdb
#     refresh` (WEALTHDB_SETUP_NEXT=0);
#   - the sandbox flags go to link and download, the folders to every
#     step; a bank linked in the Sandbox goes on there without the flag
#     and without the Production secret, in the download and the check of
#     a `wealthdb refresh` too; a download that names banks of both
#     environments runs once for each;
#   - no --item, or an argument it does not know, is refused; missing
#     app keys stop it before any step, as they stop link;
#   - --help prints its flags and runs nothing.
# The stand-in python records each script and its arguments, and a link
# writes the Item's token file as a real one does. Nothing leaves the
# host.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
TREE="$TMP/tree" SECRETS="$TMP/home/.secrets" DATA="$TMP/data"
mkdir -p "$TREE/collectors/plaid/.venv/bin" "$TREE/shared/wrappers" "$SECRETS" "$DATA"
cp -p "$REPO/collectors/plaid/plaid" "$REPO/collectors/plaid/setup.txt" "$TREE/collectors/plaid/"
cp -p "$REPO/shared/wrappers/"*.sh "$TREE/shared/wrappers/"
cat > "$TREE/collectors/plaid/.venv/bin/python" <<'STUB'
#!/bin/bash
script="$(basename "$1")"
shift
echo "$script $*" >> "$STUB_LOG"
item="" secrets="" environment=production
while [ "$#" -gt 0 ]; do
    case "$1" in
        --item) item="$2"; shift ;;
        --secrets-dir) secrets="$2"; shift ;;
        --sandbox) environment=sandbox ;;
    esac
    shift
done
if [ "$script" = "${STUB_FAIL:-}" ] && [[ "$environment" == "${STUB_IN:-$environment}" ]]; then exit "${STUB_RC:-3}"; fi
if [ "$script" = link.py ]; then
    printf '{\n  "environment": "%s"\n}\n' "$environment" > "$secrets/plaid-token-$item.json"
fi
exit 0
STUB
chmod +x "$TREE/collectors/plaid/.venv/bin/python"
printf "PLAID_CLIENT_ID='synthetic-client'\nPLAID_SECRET='synthetic-secret'\n" > "$SECRETS/plaid.env"
chmod 600 "$SECRETS/plaid.env"

# setup ARGS...: the verb, with stdout and stderr, then "rc=N"; the
# scripts it ran are in $TMP/log, one line each. verb VERB ARGS... runs
# another one so.
setup() { verb setup "$@"; }
verb() {
    local verb="$1"
    shift
    : > "$TMP/log"
    env -i PATH="/usr/bin:/bin" HOME="$TMP/home" LC_ALL=C TMPDIR="$TMP" \
        XDG_DATA_HOME="$TMP/xd" XDG_CACHE_HOME="$TMP/xc" XDG_CONFIG_HOME="$TMP/xcfg" \
        STUB_LOG="$TMP/log" STUB_FAIL="${STUB_FAIL:-}" STUB_RC="${STUB_RC:-}" STUB_IN="${STUB_IN:-}" \
        WEALTHDB_SETUP_NEXT="${NEXT:-1}" \
        "$TREE/collectors/plaid/plaid" "$verb" ${DATA:+--data-dir "$DATA"} "$@" < /dev/null 2>&1
    echo "rc=$?"
}
scripts() { awk '{print $1}' "$TMP/log" | tr '\n' ' '; }
check() { if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1 (got '$2', want '$3')"; fi; }

echo "a bank not linked yet:"
out="$(setup --item bank1)"
has "it ends well" "rc=0" "$out"
check "link, download, load, in that order" "$(scripts)" "link.py download.py load.py "
has_item "link names the bank and the secrets folder" "link.py --secrets-dir $SECRETS --item bank1" "$(cat "$TMP/log")"
has_item "the download reads the whole history" "download.py --bronze-dir $DATA --secrets-dir $SECRETS --item bank1 --lookback all" "$(cat "$TMP/log")"
has_item "the load reads the bank's runs" "load.py --bronze-dir $DATA --item bank1" "$(cat "$TMP/log")"
lacks "no step names the commands that follow it" "wealthdb collect plaid" "$out"
has "the run ends with the one command that follows it: the setup, with no config yet" "Next: wealthdb config
" "$out"

echo "a bank linked already:"
out="$(setup --item bank1)"
check "no link, the download and the load" "$(scripts)" "download.py load.py "
has "...and it says so" "plaid: bank1 is linked already." "$out"

echo "what follows:"
mkdir -p "$TMP/xcfg"
cat > "$TMP/xcfg/wealthdb.cfg" <<'CFG'
{"silver_sources": [{"id": "bank1", "kind": "plaid", "path": "${WEALTHDB_DATA_ROOT}/plaid/bank1/bank1.db"}]}
CFG
out="$(setup --item bank1)"
has "a bank the config reads" "Next: wealthdb refresh
" "$out"
out="$(setup --item=bank1)"
has "...named as --item=NAME too" "Next: wealthdb refresh" "$out"
out="$(setup --item bank)"
has "a bank whose name only starts like it is added first" "Next: wealthdb config banks
" "$out"
out="$(NEXT=0 setup --item bank1)"
has "as a step of wealthdb refresh the run ends well" "rc=0" "$out"
lacks "...and names nothing" "Next:" "$out"
rm -f "$TMP/xcfg/wealthdb.cfg" "$SECRETS/plaid-token-bank.json"

echo "a download that came back short:"
out="$(STUB_FAIL=download.py STUB_RC=4 setup --item bank1)"
check "what it read is loaded" "$(scripts)" "download.py load.py "
has "...and the run ends well" "rc=0" "$out"
has "...with what follows" "Next: " "$out"
out="$(NEXT=0 STUB_FAIL=download.py STUB_RC=4 setup --item bank1)"
check "as a step of wealthdb refresh it is loaded too" "$(scripts)" "download.py load.py "
has "...and the run says it came back short" "rc=4" "$out"
out="$(NEXT=0 STUB_FAIL=load.py setup --item bank1)"
has "...but a failed load is the load's" "rc=3" "$out"

echo "a step that fails:"
rm -f "$SECRETS/plaid-token-bank2.json"
out="$(STUB_FAIL=link.py setup --item bank2)"
check "a failed link stops the run" "$(scripts)" "link.py "
has "...with its exit status" "rc=3" "$out"
has "...and the command that goes on" "plaid: the setup stopped. To go on from where it stopped, run:
  wealthdb collect plaid setup --item bank2" "$out"
lacks "...and nothing that would follow a full run" "Next:" "$out"
out="$(NEXT=0 STUB_FAIL=link.py setup --item bank2)"
lacks "as a step of wealthdb refresh, which names the command itself, it does not" "To go on" "$out"
out="$(STUB_FAIL=download.py setup --item bank1)"
check "a failed download loads nothing" "$(scripts)" "download.py "
has "...with its exit status" "rc=3" "$out"
out="$(STUB_FAIL=load.py setup --item bank1 --lookback 2y)"
has "a failed load: its exit status" "rc=3" "$out"
has "...and the command as it ran" "  wealthdb collect plaid setup --item bank1 --lookback 2y" "$out"

echo "flags:"
out="$(setup --item sandbank --sandbox --sandbox-institution ins_1 --lookback 2y)"
has_item "link gets the sandbox flags" "link.py --secrets-dir $SECRETS --item sandbank --sandbox --sandbox-institution ins_1" "$(cat "$TMP/log")"
has_item "the download gets --sandbox and the window" "download.py --bronze-dir $DATA --secrets-dir $SECRETS --item sandbank --lookback 2y --sandbox" "$(cat "$TMP/log")"
has_item "the load gets neither" "load.py --bronze-dir $DATA --item sandbank" "$(cat "$TMP/log")"

echo "a bank linked in the Sandbox, without the flag:"
cp -p "$SECRETS/plaid.env" "$TMP/plaid.env.both"
printf "PLAID_CLIENT_ID='synthetic-client'\nPLAID_SANDBOX_SECRET='synthetic-secret'\n" > "$SECRETS/plaid.env"
out="$(setup --item sandbank)"
has "it goes on, with no Production secret" "rc=0" "$out"
check "...with no second link" "$(scripts)" "download.py load.py "
has_item "...and reads it in the Sandbox" "download.py --bronze-dir $DATA --secrets-dir $SECRETS --item sandbank --lookback all --sandbox" "$(cat "$TMP/log")"
verb download --item sandbank > /dev/null
has "a download of it reads the Sandbox too" "--item sandbank --sandbox" "$(cat "$TMP/log")"
verb login --check --item sandbank > /dev/null
has_item "...and so does its check" "login.py --secrets-dir $SECRETS --check --item sandbank --sandbox" "$(cat "$TMP/log")"
verb download --item bank1 > /dev/null
lacks "...not the one of a Production bank" "--sandbox" "$(cat "$TMP/log")"
verb download > /dev/null
lacks "...nor a download of every bank, while one is in Production" "--sandbox" "$(cat "$TMP/log")"

echo "a download that names banks of both environments:"
both() { verb download --lookback 1y --item sandbank "$@" --item=bank1; }
out="$(both)"
has "it ends well" "rc=0" "$out"
check "each environment is read once, with its own banks" \
    "$(sed "s|^.*--secrets-dir $SECRETS ||" "$TMP/log")" "--lookback 1y --item bank1
--lookback 1y --item sandbank --sandbox"
out="$(STUB_FAIL=download.py STUB_IN=production both)"
check "a failure in one does not stop the other" "$(scripts)" "download.py download.py "
has "...and is the status of both" "rc=3" "$out"
has "...the other way round too" "rc=3" "$(STUB_FAIL=download.py STUB_IN=sandbox both)"
has "a short one makes it 4" "rc=4" "$(STUB_FAIL=download.py STUB_RC=4 STUB_IN=production both)"
has "...the other way round too" "rc=4" "$(STUB_FAIL=download.py STUB_RC=4 STUB_IN=sandbox both)"
out="$(both --sandbox)"
check "with --sandbox given, one run, as it is written" \
    "$(sed "s|^.*--secrets-dir $SECRETS ||" "$TMP/log")" "--lookback 1y --item sandbank --sandbox --item=bank1"

mkdir "$TMP/other"
mv "$SECRETS/plaid-token-bank1.json" "$TMP/other/"
verb download > /dev/null
has "with Sandbox banks alone, every bank is read there" "--secrets-dir $SECRETS --sandbox" "$(cat "$TMP/log")"
verb login --check > /dev/null
lacks "...and a check of the keys stays in Production" "--sandbox" "$(cat "$TMP/log")"
mv "$TMP/other/plaid-token-bank1.json" "$SECRETS/"
mv "$SECRETS" "$TMP/elsewhere"
out="$(setup --secrets-dir "$TMP/elsewhere" --item=sandbank)"
has "its token is looked for in the secrets folder of the run" "rc=0" "$out"
mv "$TMP/elsewhere" "$SECRETS"
out="$(setup --item bank1)"
has "a Production bank still asks for its secret" "rc=78" "$out"
lacks "...and the setup check names the command alone" "the setup stopped" "$out"
mv "$TMP/plaid.env.both" "$SECRETS/plaid.env"
out="$(setup --item bank1)"
lacks "...and never runs in the Sandbox" "--sandbox" "$(cat "$TMP/log")"

echo "refusals:"
out="$(setup)"
has "no --item" "name the bank with --item NAME" "$out"
has "...exit 2" "rc=2" "$out"
out="$(setup --item b --wat)"
has "an argument it does not know" "plaid setup: unknown argument --wat" "$out"
check "...and nothing ran" "$(scripts)" ""
mv "$SECRETS/plaid.env" "$TMP/plaid.env.away"
out="$(setup --item bank3)"
has "missing app keys stop it, as they stop link" "rc=78" "$out"
check "...before any step" "$(scripts)" ""
mv "$TMP/plaid.env.away" "$SECRETS/plaid.env"

echo "help:"
for flag in --help -h; do
    out="$(setup --item b "$flag")"
    has "$flag: exit 0" "rc=0" "$out"
    has "...with the flags of setup" "usage: wealthdb collect plaid setup --item NAME" "$out"
    has "...and where link's flags are listed" "go to link: wealthdb collect plaid link --help" "$out"
    check "...and nothing ran" "$(scripts)" ""
done

echo
summary "plaid setup tests"
