#!/bin/sh
# images.sh TAG NAME... — build the release image of each named
# collector, wealthdb/NAME:TAG-release, from its image wealthdb/NAME:TAG
# and its folder collectors/NAME (release.Dockerfile), then run its
# tests inside it with nothing mounted and no network, which shows the
# image is whole. A hybrid (a .host-venv marker) tests on its host
# venv, so its release image is built and not tested here. Run from
# the tree's root; `make release-images` does, after building each
# collector's image. Nothing here pushes.
#
# Each image is labeled with the commit it was built from, when this is
# a git checkout, and with WEALTHDB_RELEASE_SOURCE, the repository's web
# address, when that is set: GHCR links a package to the repository its
# image names (the release check sets it).
set -eu
tag="$1"
shift
commit="$(git rev-parse HEAD 2>/dev/null || true)"
labels=
if [ -n "$commit" ]; then labels="org.opencontainers.image.revision=$commit"; fi
for name in "$@"; do
    dir="collectors/$name"
    echo "==> release image wealthdb/$name:$tag-release"
    docker build --provenance=false -f shared/release/release.Dockerfile \
        ${labels:+--label "$labels"} \
        ${WEALTHDB_RELEASE_SOURCE:+--label "org.opencontainers.image.source=$WEALTHDB_RELEASE_SOURCE"} \
        --build-arg "IMAGE=wealthdb/$name:$tag" -t "wealthdb/$name:$tag-release" "$dir"
    if [ -f "$dir/.host-venv" ] || [ ! -d "$dir/tests" ]; then
        continue
    fi
    echo "==> test inside wealthdb/$name:$tag-release"
    docker run --rm --pull=never --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \
        --entrypoint /app/entrypoint.sh "wealthdb/$name:$tag-release" \
        sh -c 'cd /app && pytest -q -p no:cacheprovider'
done
