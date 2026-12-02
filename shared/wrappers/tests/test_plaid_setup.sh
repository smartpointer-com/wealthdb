#!/usr/bin/env bash
# Behaviour test of `wealthdb-collect plaid setup`, the first collection
# of one bank, with the collector's scripts stood in for:
#   - a bank not linked yet: link, then download its whole history, then
#     load it, each by the wrapper's own verb;
#   - a bank linked already: no link (it would open in update mode), the
#     download and the load;
#   - a step that fails stops the run with its exit status;
#   - the sandbox flags go to link and download, the folders to every
#     step, and no step names the commands that follow it;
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
item="" secrets=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --item) item="$2"; shift ;;
        --secrets-dir) secrets="$2"; shift ;;
    esac
    shift
done
if [ "$script" = "${STUB_FAIL:-}" ]; then exit 3; fi
if [ "$script" = link.py ]; then echo '{}' > "$secrets/plaid-token-$item.json"; fi
exit 0
STUB
chmod +x "$TREE/collectors/plaid/.venv/bin/python"
printf "PLAID_CLIENT_ID='synthetic-client'\nPLAID_SECRET='synthetic-secret'\n" > "$SECRETS/plaid.env"
chmod 600 "$SECRETS/plaid.env"

# setup ARGS...: the verb, with stdout and stderr, then "rc=N"; the
# scripts it ran are in $TMP/log, one line each.
setup() {
    : > "$TMP/log"
    env -i PATH="/usr/bin:/bin" HOME="$TMP/home" LC_ALL=C TMPDIR="$TMP" \
        XDG_DATA_HOME="$TMP/xd" XDG_CACHE_HOME="$TMP/xc" XDG_CONFIG_HOME="$TMP/xcfg" \
        STUB_LOG="$TMP/log" STUB_FAIL="${STUB_FAIL:-}" WEALTHDB_SETUP_NEXT=1 \
        "$TREE/collectors/plaid/plaid" setup --data-dir "$DATA" "$@" < /dev/null 2>&1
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
lacks "no step names the commands that follow it" "1.  wealthdb-collect plaid" "$out"

echo "a bank linked already:"
out="$(setup --item bank1)"
check "no link, the download and the load" "$(scripts)" "download.py load.py "
has "...and it says so" "plaid: bank1 is linked already." "$out"

echo "a step that fails:"
rm -f "$SECRETS/plaid-token-bank2.json"
out="$(STUB_FAIL=link.py setup --item bank2)"
check "a failed link stops the run" "$(scripts)" "link.py "
has "...with its exit status" "rc=3" "$out"
out="$(STUB_FAIL=download.py setup --item bank1)"
check "a failed download loads nothing" "$(scripts)" "download.py "
has "...with its exit status" "rc=3" "$out"

echo "flags:"
out="$(setup --item sandbank --sandbox --sandbox-institution ins_1 --lookback 2y)"
has_item "link gets the sandbox flags" "link.py --secrets-dir $SECRETS --item sandbank --sandbox --sandbox-institution ins_1" "$(cat "$TMP/log")"
has_item "the download gets --sandbox and the window" "download.py --bronze-dir $DATA --secrets-dir $SECRETS --item sandbank --lookback 2y --sandbox" "$(cat "$TMP/log")"
has_item "the load gets neither" "load.py --bronze-dir $DATA --item sandbank" "$(cat "$TMP/log")"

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
    has "...with the flags of setup" "usage: wealthdb-collect plaid setup --item NAME" "$out"
    has "...and where link's flags are listed" "go to link: wealthdb-collect plaid link --help" "$out"
    check "...and nothing ran" "$(scripts)" ""
done

echo
summary "plaid setup tests"
