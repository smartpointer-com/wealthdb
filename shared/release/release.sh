#!/usr/bin/env bash
# release.sh VERSION [--wait] — walk the release of vVERSION, from the
# release check to the Homebrew formula and the apt repository. Each run
# checks every step in order and goes on from the first one not done. A
# step that needs a person stops the run with what to do; the next run
# goes on from there. It asks before each push, and pushes nothing else.
#
# The steps:
#   1. the commit: main as GitHub has it, nothing changed here, the notes
#      written, the version past the last tag;
#   2. the release check passed on that commit with the version
#      (.github/workflows/release-check.yml), started by a person, or by
#      this walk when it has a token;
#   3. each collector's image of the release is public on GHCR;
#   4. the signed tag vVERSION; before it, bottle.sh --go checks that
#      the guest's Homebrew builds with the tree's Go (skipped with
#      RELEASE_BOTTLE=no);
#   5. the Debian package and images.lock, both the release check's own
#      (shared/deb/release-deb.sh);
#   6. the tag on GitHub;
#   7. the Homebrew bottle, built in a macOS guest
#      (shared/brew/bottle.sh);
#   8. the release, published by a person with the notes and those
#      files;
#   9. the Homebrew formula (shared/brew/release-formula.sh), committed
#      signed in the tap and pushed; a tap that has a newer version's
#      stays as it is;
#  10. the apt repository: its index lists the package
#      (shared/apt/apt.py), signed with gpg by the key of its
#      wealthdb.asc, committed signed and pushed; then its site serves
#      that index.
#
# --wait waits for a release check that is running, instead of stopping,
# for GitHub's API when it cannot be read, and for the apt repository's
# site to serve the new index. With a token it also runs the failed jobs
# of a run's first attempt again by itself, once, when each failed
# outside its tests (github.py check): a runner that never came, a mirror
# or a registry that did not answer. A job that failed in a test is asked
# about, as without --wait.
#
# With a token the walk offers to start the release check itself and to
# run its failed jobs again, and saves the log of each job that failed
# to RELEASE_OUT/vVERSION/release-check. The token is a fine-grained one
# of the repository with "Actions: read and write" and no right to its
# contents: it cannot push, so each push stays with a person.
#
# The folders come from ${XDG_CONFIG_HOME:-~/.config}/wealthdb-release.cfg
# (WEALTHDB_RELEASE_CFG names another), bash with one assignment each:
#   RELEASE_NOTES=DIR   the notes of each release, DIR/vVERSION.md
#   RELEASE_OUT=DIR     each release's files, built into DIR/vVERSION,
#                       under the home folder, which Docker's VM shares
#   RELEASE_TAP=DIR     a checkout of the tap, smartpointer-com/homebrew-tap
#   RELEASE_APT=DIR     a checkout of the apt repository, smartpointer-com/apt;
#                       gpg here signs with the key of its wealthdb.asc,
#                       through the gpg-agent that holds the secret key
#   RELEASE_TOKEN=FILE  the token, alone in a file of mode 0600; optional
#   RELEASE_BOTTLE=no   build no bottle: Homebrew then builds the release
#                       from source on every Mac; optional
#
# Exit status: 0 when the release is out, or the run stopped at a step
# that needs a person; 1 when a step failed; 2 a usage error.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REPO=smartpointer-com/wealthdb
OWNER=smartpointer-com
# --wait asks every 5 minutes without a token: two requests each time,
# well within the 60 an hour GitHub's API grants an address without a
# sign-in. A token's 5,000 an hour allow every minute.
POLL_S="${WEALTHDB_RELEASE_POLL_S:-}"
# shellcheck source=../wrappers/envfile-lib.sh
. "$ROOT/shared/wrappers/envfile-lib.sh"

usage() { echo "usage: release.sh VERSION [--wait]" >&2; exit 2; }
fail() { echo "release.sh: $*" >&2; exit 1; }
step() { echo "==> $1"; }
done_() { echo "    done: $1"; }
# stop LINES...: the run ends here, at a step that needs a person.
stop() {
    printf '    %s\n' "$@"
    echo "    Then run this again: shared/release/release.sh $VERSION"
    exit 0
}
# no_guest: bottle.sh found no guest to build in (status 3).
no_guest() {
    stop "The bottle is built in a macOS guest, and none is there: the lines above say how to make it." \
        "Or set RELEASE_BOTTLE=no in $cfg: Homebrew then builds $TAG from source."
}
# ask QUESTION: yes when the answer is y or yes.
ask() {
    local answer=
    printf '    %s [y/N] ' "$1" >&2
    read -r answer || true
    [[ "$answer" == y || "$answer" == yes ]]
}
sha() { { sha256sum "$1" 2>/dev/null || shasum -a 256 "$1"; } | cut -d' ' -f1; }
py() { python3 -I "$@"; }

VERSION= WAIT=
for a in "$@"; do
    case "$a" in
        --wait) WAIT=1 ;;
        -h | --help) sed -n '2,/^set -euo/p' "$0" | sed -e '$d' -e 's/^# \{0,1\}//'; exit 0 ;;
        -*) usage ;;
        *) [[ -z "$VERSION" ]] || usage; VERSION="$a" ;;
    esac
done
[[ -n "$VERSION" ]] || usage
[[ "$VERSION" != v* ]] || { echo "release.sh: the version is the tag without its v" >&2; exit 2; }
[[ "$VERSION" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] ||
    { echo "release.sh: '$VERSION' is no version such as 1.2.3" >&2; exit 2; }
TAG="v$VERSION"

cfg="${WEALTHDB_RELEASE_CFG:-${XDG_CONFIG_HOME:-$HOME/.config}/wealthdb-release.cfg}"
[[ -f "$cfg" ]] || fail "no $cfg: it names RELEASE_NOTES, RELEASE_OUT, RELEASE_TAP and RELEASE_APT (release.sh --help)"
wealthdb_source_bash "$cfg" || fail "$cfg is no bash that parses"
for k in RELEASE_NOTES RELEASE_OUT RELEASE_TAP RELEASE_APT; do
    [[ -n "${!k:-}" ]] || fail "$cfg sets no $k"
done
# github.py and ci-sums.py send the token of this file: RELEASE_TOKEN's
# alone, never one the environment brings.
unset WEALTHDB_GITHUB_TOKEN_FILE
if [[ -n "${RELEASE_TOKEN:-}" ]]; then
    export WEALTHDB_GITHUB_TOKEN_FILE="$RELEASE_TOKEN"
    : "${POLL_S:=60}"
fi
: "${POLL_S:=300}"
NOTES="$RELEASE_NOTES/$TAG.md"
OUT="$RELEASE_OUT/$TAG"
DEB="$OUT/wealthdb_${VERSION}_amd64.deb"
LOCK="$OUT/images.lock"
g() { git -C "$ROOT" "$@"; }

step "1. the commit"
g fetch -q origin main || fail "git could not fetch main from origin"
[[ -z "$(g status --porcelain --untracked-files=no)" ]] || fail "this checkout has changes; the release is built from it"
if commit="$(g rev-parse -q --verify "refs/tags/$TAG^{commit}")"; then
    g merge-base --is-ancestor "$commit" origin/main || fail "$TAG is a commit that main on GitHub does not hold"
else
    commit="$(g rev-parse origin/main)"
    [[ "$(g rev-parse HEAD)" == "$commit" ]] ||
        fail "this checkout is not at main as GitHub has it ($(g rev-parse --short origin/main)); pull, or push first"
    last="$(g tag -l 'v[0-9]*' --sort=-v:refname | head -n 1)"
    if [[ -n "$last" && "$(printf '%s\n%s\n' "$last" "$TAG" | sort -V | tail -n 1)" != "$TAG" ]]; then
        fail "$TAG is not past the last tag, $last"
    fi
fi
[[ -s "$NOTES" ]] || fail "no notes at $NOTES"
done_ "$TAG is $(g rev-parse --short "$commit"); notes $NOTES"

step "2. the release check"
github() { py "$ROOT/shared/release/github.py" "$@"; }
# api_down: GitHub's API could not be read. With --wait the walk asks
# again after a pause; else it fails.
api_down() {
    [[ -n "$WAIT" ]] || fail "GitHub's API could not be read"
    echo "    GitHub's API could not be read; asking again in ${POLL_S} s"
    sleep "$POLL_S"
}
# start_check LINE...: the check is to be started. With a token the walk
# offers to, and returns once the run is there; else it stops with LINEs
# and where a person starts it.
start_check() {
    if [[ -z "${RELEASE_TOKEN:-}" ]]; then
        stop "$@" "Start it: https://github.com/$REPO/actions/workflows/release-check.yml" \
            "Run workflow, on main, with the version $VERSION."
    fi
    [[ $# -eq 0 ]] || printf '    %s\n' "$@"
    ask "Start the release check of $TAG on GitHub?" || stop "The release check is not started."
    started="$(github start "$commit" "$VERSION")" || fail "the release check could not be started"
    echo "    started: ${started#run }"
}
while :; do
    rc=0
    report="$(github check "$commit")" || rc=$?
    if [[ "$rc" == 4 ]]; then
        api_down
        continue
    fi
    [[ "$rc" == 0 ]] || fail "the release check could not be looked up"
    url="$(sed -n 's/^run //p' <<<"$report")"
    if [[ "$report" == none ]]; then
        start_check
        continue
    fi
    # A job's name may hold spaces ("images (amd64, ...)"): its state is
    # the line's last word.
    failed="$(sed -n 's/ failed$//p' <<<"$report" | paste -sd ';' -)"
    # A run that is not completed is running, whatever its jobs say so
    # far: GitHub lists a run before its jobs, and a job that failed
    # leaves the others running. GitHub runs failed jobs again only once
    # the run is completed.
    if [[ "$(sed -n 's/^run-state //p' <<<"$report")" != completed ]] || grep -q ' running$' <<<"$report"; then
        so_far="${failed:+ (failed so far: $failed)}"
        [[ -n "$WAIT" ]] || stop "It is running$so_far: $url" "Or run this with --wait."
        echo "    running$so_far; asking again in ${POLL_S} s"
        sleep "$POLL_S"
        continue
    fi
    if [[ -n "$failed" ]]; then
        [[ -n "${RELEASE_TOKEN:-}" ]] || fail "the release check failed ($failed): $url"
        echo "    failed ($failed): $url"
        github logs "$commit" "$OUT/release-check" | sed 's/^/    /' || true
        outside="$(sed -n 's/^outside-tests //p' <<<"$report" | paste -sd ';' -)"
        if [[ -n "$WAIT" && "$outside" == "$failed" && "$(sed -n 's/^run-attempt //p' <<<"$report")" == 1 ]]; then
            echo "    each failed outside its tests: running them again, once"
        else
            ask "Run the failed jobs again?" || fail "the release check failed ($failed): $url"
        fi
        github rerun "$commit" || fail "the failed jobs could not be run again"
        continue
    fi
    if grep -q ' skipped$' <<<"$report"; then
        start_check "It ran without the version $VERSION: $url"
        continue
    fi
    # The run passed. ci-sums.py says why on stderr when it finds no sums.
    rc=0
    ci="$(py "$ROOT/shared/deb/ci-sums.py" "$commit" "$VERSION")" || rc=$?
    case "$rc" in
        0) break ;;
        1) start_check "It ran without the version $VERSION: $url" ;;
        4) api_down ;;
        *) fail "the release check's sums could not be read" ;;
    esac
done
done_ "passed: $url"

step "3. the images on GHCR"
# Each image is read as Homebrew and apt read it, without a sign-in:
# lock.py would send a GHCR_TOKEN of the environment.
unread=()
for f in "$ROOT"/collectors/*/Dockerfile; do
    name="$(basename "$(dirname "$f")")"
    if ! why="$(env -u GHCR_TOKEN python3 -I "$ROOT/shared/release/lock.py" "$VERSION" "$OWNER" "$name" 2>&1 >/dev/null)"; then
        unread+=("  https://github.com/orgs/$OWNER/packages/container/wealthdb-$name/settings"
            "    $(tail -n 1 <<<"$why")")
    fi
done
if [[ ${#unread[@]} -gt 0 ]]; then
    stop "These images of $TAG cannot be read without a sign-in, each for the reason under it:" \
        "${unread[@]}" \
        "One that is not public is made public at its link, once: Danger Zone, Change visibility, Public."
fi
done_ "every image of $TAG is public"

step "4. the tag"
if g rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
    done_ "$TAG is there"
else
    # A bottle is built with the Go the tree names. Homebrew's may have
    # moved since: better known now than once the tag is pushed.
    if [[ "${RELEASE_BOTTLE:-}" != no ]]; then
        rc=0
        same="$("$ROOT/shared/brew/bottle.sh" --go "$commit")" || rc=$?
        case "$rc" in
            0) echo "    $same" ;;
            3) no_guest ;;
            *) fail "no bottle could be built of $TAG (RELEASE_BOTTLE=no in $cfg releases without one)" ;;
        esac
    fi
    echo "    Signing $TAG: touch your key when it asks."
    g tag -s "$TAG" -m "wealthdb $TAG" "$commit" || fail "the tag could not be signed"
    done_ "$TAG signed"
fi

step "5. the Debian package and images.lock"
ci_package="$(sed -n 's/^package //p' <<<"$ci")"
ci_lock="$(sed -n 's/^lock //p' <<<"$ci")"
if [[ -f "$DEB" && -f "$LOCK" && "$(sha "$DEB")" == "$ci_package" && "$(sha "$LOCK")" == "$ci_lock" ]]; then
    done_ "$DEB and $LOCK are the release check's"
else
    "$ROOT/shared/deb/release-deb.sh" "$VERSION" "$OUT" || fail "the Debian package failed"
fi

step "6. the tag on GitHub"
local_tag="$(g rev-parse "refs/tags/$TAG")"
remote_tag="$(g ls-remote origin "refs/tags/$TAG" | cut -f1)" || fail "git could not read origin"
if [[ "$remote_tag" == "$local_tag" ]]; then
    done_ "GitHub has $TAG"
elif [[ -n "$remote_tag" ]]; then
    fail "GitHub's $TAG is another tag object than this checkout's"
elif ask "Push $TAG to GitHub?"; then
    g push -q origin "refs/tags/$TAG" || fail "the push failed"
    done_ "$TAG pushed"
else
    stop "$TAG is not pushed."
fi

step "7. the Homebrew bottle"
# The bottle is built from the release's formula without one, whose
# source is GitHub's archive of the tag: so after the tag's push. It is
# a file of the release, so before the publish.
tmp="$(mktemp)"
drop_tmp() { rm -f "$tmp" "$tmp".*; }
trap drop_tmp EXIT
BOTTLE=
bottles=("$OUT"/wealthdb-"$VERSION".*.bottle.tar.gz)
if [[ "${RELEASE_BOTTLE:-}" == no ]]; then
    done_ "none (RELEASE_BOTTLE=no): Homebrew builds $TAG from source"
elif [[ ${#bottles[@]} -eq 1 && -f "${bottles[0]}" ]]; then
    BOTTLE="${bottles[0]}"
    done_ "$BOTTLE is there"
elif [[ ${#bottles[@]} -gt 1 ]]; then
    # A new build need not be the bottle a release already has.
    fail "$OUT holds ${#bottles[@]} bottles of $TAG. Keep the one the release has, or else the newest."
else
    "$ROOT/shared/brew/release-formula.sh" "$VERSION" "" "$LOCK" > "$tmp" || fail "no formula of $TAG to build the bottle from"
    rc=0
    built="$("$ROOT/shared/brew/bottle.sh" "$VERSION" "$tmp" "$LOCK" "$OUT")" || rc=$?
    case "$rc" in
        0) BOTTLE="$(sed -n 's/^bottle //p' <<<"$built")"
            [[ -f "$BOTTLE" ]] || fail "bottle.sh named no bottle"
            done_ "$BOTTLE built" ;;
        3) no_guest ;;
        *) fail "the bottle failed" ;;
    esac
fi

step "8. the release"
files=("$DEB" "$LOCK")
[[ -z "$BOTTLE" ]] || files+=("$BOTTLE")
rc=0
diffs="$(py "$ROOT/shared/release/github.py" release "$TAG" "$NOTES" "${files[@]}")" || rc=$?
case "$rc" in
    0) done_ "published with the notes and its ${#files[@]} files" ;;
    3) stop "Publish it: https://github.com/$REPO/releases/new?tag=$TAG" \
            "  - the notes: $NOTES (pbcopy < $NOTES copies them on a Mac)" \
            "  - upload each file on the same page, in the box below the notes:" \
            "${files[@]/#/      }" \
            "  - wait until the page lists each of the ${#files[@]} files with its size" \
            "  - publish: a published release takes no more files, and its tag is" \
            "    never used again. One without its files is replaced by the next version." ;;
    # GitHub keeps a published release's files as they are, and its tag.
    # Its notes stay open to an edit.
    1) printf '    %s\n' "$diffs"
        fail "the release differs. Its notes can be edited on GitHub." \
            "Its files cannot change: with a file missing or wrong, the next version replaces the release" ;;
    *) fail "GitHub's API could not be read" ;;
esac

step "9. the Homebrew formula"
tap() { git -C "$RELEASE_TAP" "$@"; }
[[ -f "$RELEASE_TAP/Formula/wealthdb.rb" ]] || fail "$RELEASE_TAP holds no Formula/wealthdb.rb"
tap fetch -q origin main || fail "git could not fetch the tap"
[[ -z "$(tap status --porcelain --untracked-files=no)" ]] || fail "the tap has changes"
# The version of the tap's formula on GitHub, from its archive's URL.
# The tap holds one formula, the newest release's.
theirs="$(tap show origin/main:Formula/wealthdb.rb 2>/dev/null |
    sed -n 's|^ *url ".*/archive/refs/tags/v\([0-9.]*\)\.tar\.gz"$|\1|p')" || theirs=
if [[ -n "$theirs" && "$theirs" != "$VERSION" &&
    "$(printf '%s\n%s\n' "$theirs" "$VERSION" | sort -V | tail -n 1)" == "$theirs" ]]; then
    done_ "the tap has a newer formula, v$theirs"
else
    # The archive and the lock are downloaded, as Homebrew will; the
    # bottle is the file step 8 held the release's to.
    formula_args=("$VERSION")
    [[ -z "$BOTTLE" ]] || formula_args+=("" "" "$BOTTLE")
    "$ROOT/shared/brew/release-formula.sh" "${formula_args[@]}" > "$tmp" || fail "no formula of $TAG"
    if ! cmp -s "$tmp" "$RELEASE_TAP/Formula/wealthdb.rb"; then
        [[ "$(tap rev-parse HEAD)" == "$(tap rev-parse origin/main)" ]] ||
            fail "the tap is not at main as GitHub has it"
        # An exit before the commit takes the formula back: the next run
        # finds the tap clean, and writes it again.
        trap 'tap checkout -q HEAD -- Formula/wealthdb.rb || true; drop_tmp' EXIT
        cp "$tmp" "$RELEASE_TAP/Formula/wealthdb.rb"
        tap add Formula/wealthdb.rb
        echo "    Signing the tap's commit: touch your key when it asks."
        tap commit -q -S -m "wealthdb $VERSION: the formula of the release" || fail "the tap's commit could not be signed"
        trap drop_tmp EXIT
    fi
    if [[ "$(tap rev-parse HEAD)" == "$(tap rev-parse origin/main)" ]]; then
        done_ "the tap has the formula of $TAG"
    elif ask "Push the tap's formula of $TAG to GitHub?"; then
        tap push -q origin HEAD:main || fail "the push failed"
        done_ "the tap's formula pushed"
    else
        stop "The tap's commit is not pushed."
    fi
fi

step "10. the apt repository"
aptpy() { py "$ROOT/shared/apt/apt.py" "$@"; }
repo() { git -C "$RELEASE_APT" "$@"; }
PACKAGES=dists/stable/main/binary-amd64/Packages
INRELEASE=dists/stable/InRelease
debsum="$(sha "$DEB")"
# listed REV: the index at REV lists this release's package. With no
# REV, the index as it is added for the next commit.
listed() { repo show "$1:$PACKAGES" 2>/dev/null | grep -qx "SHA256: $debsum"; }
# kept: the index of this release is written, signed and added, and
# nothing else differs from HEAD. A run before this one signed it, and
# its commit failed.
kept() {
    listed "" &&
        [[ -z "$(repo status --porcelain --untracked-files=all | grep -v '^[AM]  ')" ]] &&
        [[ -z "$(repo diff --cached --name-only |
            grep -vx -e "$PACKAGES" -e "$INRELEASE" -e .github/workflows/pages.yml -e apt.py)" ]] &&
        aptpy verify "$RELEASE_APT" "$RELEASE_APT/$INRELEASE" >/dev/null 2>&1
}
# take_back drops what a write changed. The checkout was clean before it,
# so nothing else is lost.
take_back() { repo reset -q --hard && repo clean -fdq; }
commit_index() {
    echo "    Signing the apt repository's commit: touch your key when it asks."
    repo commit -q -S -m "wealthdb $VERSION: the index of the release" ||
        fail "the apt repository's commit could not be signed. The signed index is kept: run this again"
}
repo fetch -q origin main || fail "git could not fetch the apt repository"
if listed origin/main; then
    # The site is compared with this checkout's index below.
    [[ "$(repo rev-parse HEAD)" == "$(repo rev-parse origin/main)" ]] ||
        fail "the apt repository is not at main as GitHub has it"
    done_ "the apt index on GitHub lists $TAG"
else
    if listed HEAD; then
        :
    elif [[ "$(repo rev-parse HEAD)" != "$(repo rev-parse origin/main)" ]]; then
        fail "the apt repository is not at main as GitHub has it"
    elif kept; then
        commit_index
    else
        # Untracked files too: what the write adds is all there is to
        # commit, or to take back.
        [[ -z "$(repo status --porcelain)" ]] || fail "the apt repository has changes"
        command -v gpg >/dev/null || fail "no gpg here: the apt index is signed with it"
        fpr="$(aptpy fingerprint "$RELEASE_APT")" || fail "no key in $RELEASE_APT/wealthdb.asc"
        gpg --list-secret-keys "$fpr" >/dev/null 2>&1 ||
            fail "gpg here has no secret key of $fpr. Import $RELEASE_APT/wealthdb.asc (gpg --import)," \
                "and forward the gpg-agent that holds the secret key"
        # An exit before the index is signed and added, such as a
        # passphrase canceled, takes the write back: the next run finds
        # the checkout clean.
        trap 'take_back || true; drop_tmp' EXIT
        aptpy write "$DEB" "$RELEASE_APT" || fail "the apt index could not be written"
        if [[ -n "$(repo status --porcelain --untracked-files=all -- "$PACKAGES")" ]]; then
            aptpy release "$RELEASE_APT" > "$tmp.release" || fail "the apt index has no Release file"
            echo "    Signing the apt index with $fpr: gpg asks for the key's passphrase."
            gpg --yes --local-user "$fpr" --digest-algo SHA512 --output "$tmp.signed" \
                --clearsign "$tmp.release" || fail "the apt index could not be signed"
            aptpy verify "$RELEASE_APT" "$tmp.signed" || fail "the signature is not one wealthdb.asc checks"
            mv "$tmp.signed" "$RELEASE_APT/$INRELEASE"
            repo add -- dists .github/workflows/pages.yml apt.py
            trap drop_tmp EXIT
            commit_index
        else
            # The index keeps the newest versions alone: this one is older.
            take_back
            trap drop_tmp EXIT
            done_ "$TAG is older than every version the apt index keeps"
        fi
    fi
    if [[ "$(repo rev-parse HEAD)" == "$(repo rev-parse origin/main)" ]]; then
        :
    elif ask "Push the apt index of $TAG to GitHub?"; then
        repo push -q origin HEAD:main || fail "the push failed"
        done_ "the apt index pushed"
    else
        stop "The apt repository's commit is not pushed."
    fi
fi
# GitHub Pages publishes a push within minutes, and its cache holds the
# index it served before for a few more. A publish that failed shows on
# the page named here alone.
pages="GitHub Pages publishes the index: https://github.com/$OWNER/apt/actions"
while :; do
    rc=0
    aptpy served "$RELEASE_APT" 2>"$tmp.err" || rc=$?
    [[ "$rc" != 0 ]] || break
    why="$(tail -n 1 "$tmp.err")"
    why="${why#apt.py: }"
    if [[ -z "$WAIT" ]]; then
        [[ "$rc" == 1 ]] || fail "the apt site could not be read: $why"
        stop "$why" "$pages" "Or run this with --wait."
    fi
    [[ -z "$pages" ]] || echo "    $pages"
    pages=
    echo "    $why; asking again in ${POLL_S} s"
    sleep "$POLL_S"
done
done_ "the apt site serves the index"

echo
echo "$TAG is out. Homebrew offers it after: brew update"
echo "apt offers it after: sudo apt update"
echo "A checkout runs it after: make all, then wealthdb mcp restart"
