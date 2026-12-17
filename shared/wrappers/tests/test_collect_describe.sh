#!/usr/bin/env bash
# `wealthdb collect describe`: each named collector's declaration
# (collectorkit.spec), one JSON object per line, read with the host's
# Python and no venv; an unknown or malformed name is a usage error.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"
WC="$ROOT/bin/wealthdb-collect"

out="$("$WC" describe fidelity-web refdata svb 2>&1)"
rc=$?
[ "$rc" = 0 ] && ok "describe answers" || bad "describe: exit $rc: $out"
fields="$(printf '%s\n' "$out" | python3 -c '
import json, sys
for line in sys.stdin:
    s = json.loads(line)
    print(s["name"], s["unattended"], s["trusted_device"], s["window"], s["reads_gold"],
          s["session"], s["first_run_minutes"] > 0, s["first_run"], s["files"])')"
want="fidelity-web False True bounded False profile True ['vnc-login --mode none'] []
refdata True False full True key False [] []
svb False False None False none False [] ['bronze']"
[ "$fields" = "$want" ] && ok "one line per collector, in the order named, with what refresh reads" ||
    bad "describe's fields: $fields"

out="$("$WC" describe amex ../wealthdb 2>&1)"
rc=$?
[ "$rc" = 2 ] && ok "a name that is a path is refused" || bad "describe ../wealthdb: exit $rc"
has "...as an unknown source" "unknown source '../wealthdb'" "$out"
"$WC" describe nosuch >/dev/null 2>&1
rc=$?
[ "$rc" = 2 ] && ok "an unknown collector is refused" || bad "describe nosuch: exit $rc"
"$WC" describe >/dev/null 2>&1
rc=$?
[ "$rc" = 2 ] && ok "no name is a usage error" || bad "describe with no name: exit $rc"

summary "collect describe tests"
