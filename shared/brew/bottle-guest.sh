#!/bin/bash
# bottle-guest.sh VERSION — inside the macOS guest: build the Homebrew
# bottle of the release vVERSION. shared/brew/bottle.sh copies this file
# into ~/wealthdb-bottle with the release's formula (wealthdb.rb) and its
# images.lock, runs it, and takes ~/wealthdb-bottle/out back:
#   - the bottle, under the name Homebrew asks a release for;
#   - bottle.json, Homebrew's own description of it;
#   - facts, one "KEY VALUE" line each: the Go the engine was built
#     with, what `wealthdb version` prints, the macOS and the Homebrew.
#
# Homebrew and its formulas are brought up to date first, so the build
# uses the Go and the libraries a person's install gets today.
#
# The formula names images.lock on the release, which is not published
# while the bottle is built: a published release takes no more files, the
# bottle among them. So the lock goes where Homebrew keeps that URL's
# download, and Homebrew, which downloads nothing it holds, takes it from
# there and checks it against the formula's checksum as any download.
#
# A trial before the tag is pushed has no archive on GitHub either:
# bottle.sh then brings one as source.tar.gz, which goes into Homebrew's
# downloads the same way.
#
# The formula sits in a tap named as the real one, so the bottle's
# receipt names the tap a person installs from.
set -euo pipefail

VERSION="${1:?usage: bottle-guest.sh VERSION}"
WORK="$HOME/wealthdb-bottle"
TAP=smartpointer-com/tap
ROOT_URL="https://github.com/smartpointer-com/wealthdb/releases/download/v$VERSION"
fail() { echo "bottle-guest.sh: $*" >&2; exit 1; }
[[ "$VERSION" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || fail "'$VERSION' is no version such as 1.2.3"
# quiet LOG CMD...: run CMD with its output in LOG, shown when it fails.
quiet() {
    local log="$1"
    shift
    "$@" > "$WORK/$log" 2>&1 || { tail -n 30 "$WORK/$log" >&2; fail "$1 $2 failed (the lines above; all of it in the guest's ~/wealthdb-bottle/$log)"; }
}

eval "$(/opt/homebrew/bin/brew shellenv)"
export HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_ENV_HINTS=1 HOMEBREW_NO_INSTALL_CLEANUP=1
[ -f "$WORK/wealthdb.rb" ] && [ -f "$WORK/images.lock" ] || fail "no wealthdb.rb and images.lock in $WORK"
mkdir -p "$WORK/out"

echo "bottle-guest.sh: Homebrew brought up to date"
quiet update.log brew update
export HOMEBREW_NO_AUTO_UPDATE=1
quiet upgrade.log brew upgrade

brew tap-new --no-git "$TAP" > /dev/null 2>&1 || true
formulas="$(brew --repository "$TAP")/Formula"
mkdir -p "$formulas"
cp "$WORK/wealthdb.rb" "$formulas/wealthdb.rb"

lock_url="$(sed -n 's/^ *url "\(.*\/images\.lock\)"$/\1/p' "$WORK/wealthdb.rb")"
[ "$lock_url" = "$ROOT_URL/images.lock" ] || fail "the formula names no images.lock of v$VERSION"
# held URL FILE: FILE is the download of URL that Homebrew holds.
held() {
    local key
    key="$(printf '%s' "$1" | shasum -a 256 | cut -d' ' -f1)"
    mkdir -p "$(brew --cache)/downloads"
    cp "$2" "$(brew --cache)/downloads/$key--${1##*/}"
}
held "$lock_url" "$WORK/images.lock"
if [ -f "$WORK/source.tar.gz" ]; then
    held "https://github.com/smartpointer-com/wealthdb/archive/refs/tags/v$VERSION.tar.gz" "$WORK/source.tar.gz"
fi

echo "bottle-guest.sh: building wealthdb $VERSION"
brew uninstall --force wealthdb > /dev/null 2>&1 || true
quiet install.log brew install --build-bottle "$TAP/wealthdb"
(cd "$WORK/out" && quiet bottle.log brew bottle --json --root-url="$ROOT_URL" "$TAP/wealthdb")
quiet test.log brew test "$TAP/wealthdb"

# brew bottle writes NAME--VERSION...; a formula's download asks for
# NAME-VERSION... .
cd "$WORK/out"
set -- wealthdb--*.bottle.tar.gz
[ "$#" -eq 1 ] && [ -f "$1" ] || fail "brew bottle wrote no bottle, or several"
mv "$1" "wealthdb-${1#wealthdb--}"
set -- wealthdb--*.bottle.json
[ "$#" -eq 1 ] && [ -f "$1" ] || fail "brew bottle wrote no description of the bottle"
mv "$1" bottle.json

engine="$(brew --prefix wealthdb)/libexec/wealthdb/wealthdb/wealthdb-engine"
{
    echo "go $("$(brew --prefix go)/bin/go" version -m "$engine" | sed -n '1s/.*: //p')"
    echo "version $(wealthdb version)"
    echo "macos $(sw_vers -productVersion)"
    echo "homebrew $(brew --version | sed -n '1s/^Homebrew //p')"
} > facts
cat facts
