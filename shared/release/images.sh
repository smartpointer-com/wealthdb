#!/bin/sh
# images.sh TAG NAME... — build the release image of each named
# collector, wealthdb/NAME:TAG-release, from its image wealthdb/NAME:TAG
# and its folder collectors/NAME (release.Dockerfile), then run its
# tests inside it with nothing mounted and no network, which shows the
# image is whole. A hybrid (a .host-venv marker) tests on its host
# venv, so its release image is built and not tested here.
# `make release-images` runs it, after building each collector's image.
# Nothing here pushes.
#
# The folder goes in as the files git tracks there, as the working tree
# has them: an edit not yet committed is in, and a file git does not
# track is not (a session, an env file, a download, a trace). A tracked
# file that the working tree lacks stops the build.
#
# Each image is labeled with the commit it was built from, and with
# WEALTHDB_RELEASE_SOURCE, the repository's web address, when that is
# set: GHCR links a package to the repository its image names (the
# release check sets it).
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
fail() { echo "images.sh: $*" >&2; exit 1; }
tag="$1"
shift
commit="$(git -C "$ROOT" rev-parse -q --verify HEAD)" ||
    fail "$ROOT is no git checkout: a release image holds the files git tracks"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
for name in "$@"; do
    dir="collectors/$name"
    gone="$(git -C "$ROOT" ls-files --deleted -- "$dir")"
    [ -z "$gone" ] || fail "git tracks files that $dir lacks here; restore each, or git rm it: $gone"
    git -C "$ROOT" ls-files -z -- "$dir" > "$tmp/files"
    [ -s "$tmp/files" ] || fail "git tracks no file in $dir"
    rm -rf "$tmp/context" && mkdir "$tmp/context"
    (cd "$ROOT" && tar -cf "$tmp/context.tar" --null -T "$tmp/files")
    tar -xpf "$tmp/context.tar" -C "$tmp/context"
    context="$tmp/context/$dir"
    echo "==> release image wealthdb/$name:$tag-release"
    docker build --provenance=false -f "$ROOT/shared/release/release.Dockerfile" \
        --label "org.opencontainers.image.revision=$commit" \
        ${WEALTHDB_RELEASE_SOURCE:+--label "org.opencontainers.image.source=$WEALTHDB_RELEASE_SOURCE"} \
        --build-arg "IMAGE=wealthdb/$name:$tag" -t "wealthdb/$name:$tag-release" "$context"
    if [ -f "$context/.host-venv" ] || [ ! -d "$context/tests" ]; then
        continue
    fi
    echo "==> test inside wealthdb/$name:$tag-release"
    docker run --rm --pull=never --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \
        --entrypoint /app/entrypoint.sh "wealthdb/$name:$tag-release" \
        sh -c 'cd /app && pytest -q -p no:cacheprovider'
done
