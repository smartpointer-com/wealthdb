#!/usr/bin/env bash
# Behavior test of shared/deb/build.sh against a stand-in docker, in a
# small git tree of its own:
#   - with no WEALTHDB_IMAGE_TAG, the build image is tagged latest and
#     built FROM the Go image wealthdb/Dockerfile names (as on a CI
#     runner, where nothing sets the tag);
#   - the build image is made with the newest base, and anew each day
#     (UTC), so two builds of one day take Ubuntu's archive of that day;
#   - a WEALTHDB_IMAGE_TAG names the build image's tag;
#   - the image and the build are x86-64 whatever Docker runs, and say
#     so where that is emulated; a build image that fails there names
#     what Docker needs;
#   - the build gets the commit's time as SOURCE_DATE_EPOCH;
#   - the package lands in the folder named, and its checksum prints;
#   - a release's images.lock reaches the build read-only; one that is
#     no file, or not under the home folder, stops it;
#   - a version of another shape than 1.2.3 stops it before Docker.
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

# The stand-in: `info` says STUB_ARCH (x86-64 by default), `build`
# records its arguments and fails when STUB_BUILD_FAILS is set, `run`
# records its arguments, reads the archive and leaves an empty package
# in the mounted folder.
cat > "$TMP/bin/docker" <<'STUB'
#!/bin/sh
case "$1" in
    info) echo "${STUB_ARCH:-x86_64}" ;;
    build)
        shift; printf '%s\n' "$@" > "$STUB_BUILD"; cat > /dev/null
        [ -z "${STUB_BUILD_FAILS:-}" ] ;;
    run)
        cat > /dev/null
        printf '%s\n' "$@" > "$STUB_RUN"
        out= deb=
        while [ "$#" -gt 0 ]; do
            case "$1" in
                -v) case "$2" in *:/out) out="${2%%:*}" ;; esac; shift ;;
                DEB=*) deb="${1#DEB=}" ;;
            esac
            shift
        done
        : > "$out/$deb" ;;
esac
STUB
chmod +x "$TMP/bin/docker"
export STUB_BUILD="$TMP/build-args" STUB_RUN="$TMP/run-args"
build() { env PATH="$TMP/bin:$PATH" HOME="$TMP" WEALTHDB_BUILD_CONFIG=/dev/null \
    "$T/shared/deb/build.sh" "$@"; }

echo "no image tag set:"
day="$(date -u +%F)"
out="$(unset WEALTHDB_IMAGE_TAG; build 0.0.0 "$TMP/out" 2>&1)"
rc=$?
[ "$rc" = 0 ] && ok "build.sh runs" || bad "build.sh: exit $rc: $out"
has_item "the build image is tagged latest" "wealthdb/deb-build:latest" "$(cat "$STUB_BUILD" 2>/dev/null)"
has_item "...built from the engine's Go image" "GO_IMAGE=golang:9.9-example" "$(cat "$STUB_BUILD" 2>/dev/null)"
has_item "...with the newest base" "--pull" "$(cat "$STUB_BUILD" 2>/dev/null)"
# The day may turn while the build runs.
grep -qxE "APT_DAY=($day|$(date -u +%F))" "$STUB_BUILD" 2>/dev/null &&
    ok "...and the day, for its apt layer" || bad "no APT_DAY of today: $(cat "$STUB_BUILD" 2>/dev/null)"
grep -q '^RUN .*APT_DAY' "$T/shared/images/deb-build.Dockerfile" &&
    ok "...which the apt layer's RUN names" || bad "deb-build.Dockerfile's apt RUN does not name APT_DAY"
[ -f "$TMP/out/wealthdb_0.0.0_amd64.deb" ] && ok "the package lands in the folder named" || bad "no package: $out"
has "...and its checksum prints" "build.sh: sha256 " "$out"

has_item "...for x86-64" "linux/amd64" "$(cat "$STUB_BUILD" 2>/dev/null)"
has_item "...and builds there" "linux/amd64" "$(cat "$STUB_RUN" 2>/dev/null)"
has_item "the package's dates are the commit's" \
    "SOURCE_DATE_EPOCH=$(git -C "$T" log -1 --format=%ct)" "$(cat "$STUB_RUN" 2>/dev/null)"
case "$out" in *emulation*) bad "a native build says emulation: $out" ;; *) ok "...not emulated" ;; esac

echo "an image tag set:"
out="$(WEALTHDB_IMAGE_TAG=t1 build 0.0.0 "$TMP/out" 2>&1)"
has_item "it tags the build image" "wealthdb/deb-build:t1" "$(cat "$STUB_BUILD" 2>/dev/null)"

echo "Docker on arm64:"
out="$(STUB_ARCH=aarch64 build 0.0.0 "$TMP/out" 2>&1)"
has_item "the build image is still x86-64" "linux/amd64" "$(cat "$STUB_BUILD" 2>/dev/null)"
has_item "...and so is the build" "linux/amd64" "$(cat "$STUB_RUN" 2>/dev/null)"
has "...under emulation, as it says" "x86-64, under emulation" "$out"
out="$(STUB_ARCH=aarch64 STUB_BUILD_FAILS=1 build 0.0.0 "$TMP/out" 2>&1)"
rc=$?
[ "$rc" = 1 ] && ok "a build image that fails stops it" || bad "exit $rc: $out"
has "...naming what Docker needs" "Docker must run x86-64 programs here" "$out"

echo "a release's images.lock:"
printf 'alpha registry.example/o/wealthdb-alpha@sha256:%s\n' "$(printf 'e%.0s' $(seq 64))" > "$TMP/images.lock"
out="$(build 0.0.0 "$TMP/out" HEAD "$TMP/images.lock" 2>&1)"; rc=$?
[ "$rc" = 0 ] && ok "build.sh runs with a lock" || bad "exit $rc: $out"
has_item "...which reaches the build read-only" "$TMP/images.lock:/images.lock:ro" "$(cat "$STUB_RUN" 2>/dev/null)"
build 0.0.0 "$TMP/out" >/dev/null 2>&1
lacks "a build without one mounts none" ":/images.lock:ro" "$(cat "$STUB_RUN" 2>/dev/null)"
out="$(build 0.0.0 "$TMP/out" HEAD "$TMP/none.lock" 2>&1)"; rc=$?
[ "$rc" = 1 ] && ok "a lock that is no file stops it" || bad "exit $rc: $out"
has "...saying so" "is no file" "$out"
# HOME is a folder of TMP here, so TMP itself is outside it.
outside="$TMP/outside.lock"
: > "$outside"
out="$(env PATH="$TMP/bin:$PATH" HOME="$TMP/home" WEALTHDB_BUILD_CONFIG=/dev/null \
    "$T/shared/deb/build.sh" 0.0.0 "$TMP/home/out" HEAD "$outside" 2>&1)"; rc=$?
[ "$rc" = 1 ] && ok "a lock outside the home folder stops it" || bad "exit $rc: $out"
has "...as Docker's VM shares only that" "LOCK must be under" "$out"

echo "the version:"
for v in v1.2.3 1.2 1.2.3.4 1.2.3-rc1 latest; do
    rm -f "$STUB_BUILD"
    out="$(build "$v" "$TMP/out" 2>&1)"; rc=$?
    [ "$rc" = 1 ] && [ ! -e "$STUB_BUILD" ] && ok "'$v' stops it before Docker" || bad "'$v': exit $rc: $out"
done
has "...saying what a version is" "'1.2' is no version such as 1.2.3" "$(build 1.2 "$TMP/out" 2>&1)"

summary "deb build tests"
