#!/usr/bin/env bash
# Behaviour test of shared/deb/build.sh against a stand-in docker, in a
# small git tree of its own:
#   - with no WEALTHDB_IMAGE_TAG, the build image is tagged latest and
#     built FROM the Go image wealthdb/Dockerfile names (as on a CI
#     runner, where nothing sets the tag);
#   - a WEALTHDB_IMAGE_TAG names the build image's tag;
#   - the package lands in the folder named, and its checksum prints.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
T="$TMP/tree"
mkdir -p "$T/shared/deb" "$T/shared/wrappers" "$T/shared/images" "$T/wealthdb" "$TMP/bin"
cp "$ROOT/shared/deb/build.sh" "$T/shared/deb/"
cp "$ROOT/shared/wrappers/image-tag.sh" "$T/shared/wrappers/"
cp "$ROOT/shared/images/deb-build.Dockerfile" "$T/shared/images/"
printf 'FROM golang:9.9-example\n' > "$T/wealthdb/Dockerfile"
export GIT_CONFIG_GLOBAL=/dev/null GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid \
    GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid
git -C "$T" init -q && git -C "$T" add -A && git -C "$T" commit -q -m tree || { bad "a git tree"; summary "deb build tests"; exit 1; }

# The stand-in: `info` says x86-64, `build` records its arguments, `run`
# reads the archive and leaves an empty package in the mounted folder.
cat > "$TMP/bin/docker" <<'STUB'
#!/bin/sh
case "$1" in
    info) echo x86_64 ;;
    build) shift; printf '%s\n' "$@" > "$STUB_BUILD"; cat > /dev/null ;;
    run)
        cat > /dev/null
        out= deb=
        while [ "$#" -gt 0 ]; do
            case "$1" in
                -v) out="${2%%:*}"; shift ;;
                DEB=*) deb="${1#DEB=}" ;;
            esac
            shift
        done
        : > "$out/$deb" ;;
esac
STUB
chmod +x "$TMP/bin/docker"
export STUB_BUILD="$TMP/build-args"
build() { env PATH="$TMP/bin:$PATH" HOME="$TMP" WEALTHDB_BUILD_CONFIG=/dev/null \
    WEALTHDB_DEB_MAINTAINER="Example Maintainer <12345+example@users.noreply.github.com>" \
    "$T/shared/deb/build.sh" "$@"; }

echo "no image tag set:"
out="$(unset WEALTHDB_IMAGE_TAG; build 0.0.0 "$TMP/out" 2>&1)"
rc=$?
[ "$rc" = 0 ] && ok "build.sh runs" || bad "build.sh: exit $rc: $out"
has_item "the build image is tagged latest" "wealthdb/deb-build:latest" "$(cat "$STUB_BUILD" 2>/dev/null)"
has_item "...built from the engine's Go image" "GO_IMAGE=golang:9.9-example" "$(cat "$STUB_BUILD" 2>/dev/null)"
[ -f "$TMP/out/wealthdb_0.0.0_amd64.deb" ] && ok "the package lands in the folder named" || bad "no package: $out"
has "...and its checksum prints" "build.sh: sha256 " "$out"

echo "an image tag set:"
out="$(WEALTHDB_IMAGE_TAG=t1 build 0.0.0 "$TMP/out" 2>&1)"
has_item "it tags the build image" "wealthdb/deb-build:t1" "$(cat "$STUB_BUILD" 2>/dev/null)"

summary "deb build tests"
