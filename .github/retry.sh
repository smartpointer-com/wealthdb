#!/usr/bin/env bash
# retry.sh CMD... — run CMD, and again while it fails, three times at
# most, with a longer pause before each new try. For a workflow step
# that downloads: a mirror lists a package it does not hold yet, a
# registry drops a connection. What Docker has built it keeps, so a new
# try of an image build repeats only the layer that failed.
#
# Never for a test. A test that fails once and passes on a second run
# is a bug to find, so the workflows build under retry.sh and test
# without it.
#
# RETRY_TRIES is the number of tries (3). RETRY_S is the first pause in
# seconds (30); the n-th is n times it. RETRY_NAME starts each line this
# prints (retry). Each line names the whole command, so a command run
# under retry.sh takes no secret as an argument. The exit status is the
# last try's.
#
# Sourced, the file defines the function `retry` and runs nothing: a
# step that retries a shell function of its own sources it
# (shared/release/ghcr-lib.sh).

retry() {
    local tries="${RETRY_TRIES:-3}" pause="${RETRY_S:-30}" n=1 rc=0
    while :; do
        rc=0
        "$@" || rc=$?
        [ "$rc" -ne 0 ] || return 0
        [ "$n" -lt "$tries" ] || return "$rc"
        echo "${RETRY_NAME:-retry}: $* failed (try $n of $tries); again in $((n * pause)) s" >&2
        sleep $((n * pause))
        n=$((n + 1))
    done
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    [[ $# -gt 0 ]] || { echo "usage: retry.sh CMD..." >&2; exit 2; }
    retry "$@"
fi
