# shellcheck shell=bash
# ghcr-lib.sh — what the steps of the release check that talk to GHCR
# share (.github/workflows/release-check.yml). Sourced.
#
#   ghcr_retry CMD...  Run CMD, and again while it fails, five times at
#                      most, with a longer pause each time: the registry
#                      drops a connection now and then. The status is
#                      that of the last run.
#   ghcr_login         Sign Docker in to ghcr.io as $ACTOR with the token
#                      in $GHCR_TOKEN. The token reaches Docker on stdin,
#                      never as an argument.
#
# GHCR_RETRY_S is the first pause in seconds (10); the n-th is n times it.

ghcr_retry() {
    local n rc=0
    for n in 1 2 3 4 5; do
        rc=0
        "$@" || rc=$?
        [ "$rc" -ne 0 ] || return 0
        [ "$n" -lt 5 ] || break
        echo "ghcr: $1 failed (try $n of 5); again in $((n * ${GHCR_RETRY_S:-10})) s" >&2
        sleep $((n * ${GHCR_RETRY_S:-10}))
    done
    return "$rc"
}

_ghcr_login_once() { docker login ghcr.io -u "$ACTOR" --password-stdin <<<"$GHCR_TOKEN"; }
ghcr_login() { ghcr_retry _ghcr_login_once; }
