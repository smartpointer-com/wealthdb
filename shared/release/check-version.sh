#!/usr/bin/env bash
# check-version.sh VERSION REPO — whether the release check may run with
# VERSION, the first thing it asks (.github/workflows/release-check.yml).
# REPO is the repository as git reads it, a URL or a path.
#
# An empty VERSION passes: the check then builds no image. A VERSION of
# another shape than 1.2.3 stops the run before an image is built. So
# does one that REPO has the tag of: the images of a release do not
# change, and a run with its version would push others under its name.
#
# Exit status: 0 it may run; 1 it may not, with the reason as an error
# annotation of GitHub Actions; 2 a usage error.
set -euo pipefail

[[ $# -eq 2 ]] || { echo "usage: check-version.sh VERSION REPO" >&2; exit 2; }
VERSION="$1" REPO="$2"
refuse() { echo "::error::$*"; exit 1; }

[[ -n "$VERSION" ]] || exit 0
[[ "$VERSION" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] ||
    refuse "'$VERSION' is no version such as 1.2.3"
tag="$(git ls-remote --tags "$REPO" "refs/tags/v$VERSION")" || refuse "the tags of $REPO could not be read"
[[ -z "$tag" ]] || refuse "v$VERSION is released: the images of a release do not change"
