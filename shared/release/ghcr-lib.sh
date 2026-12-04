# shellcheck shell=bash
# ghcr-lib.sh — what the steps of the release check that talk to GHCR
# share (.github/workflows/release-check.yml). Sourced.
#
#   ghcr_retry CMD...  Run CMD, and again while it fails, five times at
#                      most, with a longer pause each time: the registry
#                      drops a connection now and then (.github/retry.sh,
#                      whose function this is, under GHCR's numbers). The
#                      status is that of the last run.
#   ghcr_login         Sign Docker in to ghcr.io as $ACTOR with the token
#                      in $GHCR_TOKEN. The token reaches Docker on stdin,
#                      never as an argument.
#
# GHCR_RETRY_S is the first pause in seconds (10); the n-th is n times it.

# shellcheck source=../../.github/retry.sh
. "$(dirname "${BASH_SOURCE[0]}")/../../.github/retry.sh"

ghcr_retry() { RETRY_TRIES=5 RETRY_S="${GHCR_RETRY_S:-10}" RETRY_NAME=ghcr retry "$@"; }

# One sign-in. A failed one is logged by this name alone: the token
# goes on stdin.
ghcr_login_once() { docker login ghcr.io -u "$ACTOR" --password-stdin <<<"$GHCR_TOKEN"; }
ghcr_login() { ghcr_retry ghcr_login_once; }
