#!/bin/sh
# formula.sh [VERSION SHA256 [LOCK_SHA256 [BOTTLE_TAG BOTTLE_SHA256]]] —
# print the Homebrew formula of this tree, for the tap
# smartpointer-com/homebrew-tap (Formula/wealthdb.rb).
#
# VERSION is a release tag without its v, and SHA256 the checksum of that
# release's source archive on GitHub, 64 hex digits. Both come together;
# release-formula.sh beside this file finds the checksum, after it has
# held the archive to the tag. Without them the formula installs from
# the main branch alone (brew install --HEAD). LOCK_SHA256 is the
# checksum of the release's images.lock (shared/release/lock.py), a file
# on the release, which the formula installs at the copy's root: its
# collectors that run in a container then run the release's images.
# BOTTLE_TAG and BOTTLE_SHA256 name the release's bottle
# (shared/brew/bottle.sh), another file on the release: the built
# engine for the macOS BOTTLE_TAG names (arm64_tahoe) and newer ones,
# which Homebrew installs with no build and no Go. Any other Mac builds
# from the source archive.
#
# The formula builds the native engine (wealthdb/docs/NATIVE.md) with
# ./configure, make and make install. It holds no Metabase: the
# dashboards download theirs the first time they start, at the versions
# and checksums web/Dockerfile pins (web/web).
#
# Everything a release's formula installs is held to a checksum: the
# source archive, the lock and the bottle by the formula, the Go modules
# by go.sum, which the build may not add to. So a release's formula has
# no `head`: nothing installs it from a branch. The build uses the Go
# that Homebrew installed and downloads no other.
set -eu

usage() { echo "usage: formula.sh [VERSION SHA256 [LOCK_SHA256 [BOTTLE_TAG BOTTLE_SHA256]]]" >&2; exit 2; }

VERSION="${1:-}" SHA256="${2:-}" LOCK_SHA256="${3:-}" BOTTLE_TAG="${4:-}" BOTTLE_SHA256="${5:-}"
hex64() {
    case "$1" in *[!0-9a-f]* | '') return 1 ;; esac
    [ "${#1}" -eq 64 ]
}
# is_version TEXT: TEXT is a release's version, three numbers such as 1.2.3.
is_version() {
    case "$1" in *[!0-9.]*) return 1 ;; esac
    printf '%s\n' "$1" | grep -Eqx '(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}'
}
case "$#" in
    0) ;;
    2 | 3 | 5)
        case "$VERSION" in v*) echo "formula.sh: the version is the tag without its v" >&2; exit 2 ;; esac
        is_version "$VERSION" || { echo "formula.sh: '$VERSION' is no version such as 1.2.3" >&2; usage; }
        if ! hex64 "$SHA256"; then
            echo "formula.sh: the checksum is not 64 hex digits" >&2
            usage
        fi
        if [ "$#" -ge 3 ] && ! hex64 "$LOCK_SHA256"; then
            echo "formula.sh: the lock's checksum is not 64 hex digits" >&2
            usage
        fi
        if [ "$#" -eq 5 ]; then
            case "$BOTTLE_TAG" in
                *[!a-z0-9_]* | '') echo "formula.sh: '$BOTTLE_TAG' is no bottle tag such as arm64_tahoe" >&2; usage ;;
            esac
            if ! hex64 "$BOTTLE_SHA256"; then
                echo "formula.sh: the bottle's checksum is not 64 hex digits" >&2
                usage
            fi
        fi
        ;;
    *) usage ;;
esac

cat <<RUBY
# Written by shared/brew/formula.sh of the wealthdb repository; edit it
# there, and write this file again.
class Wealthdb < Formula
  desc "Household finances from every bank and broker, in one local database"
  homepage "https://github.com/smartpointer-com/wealthdb"
RUBY
if [ -n "$VERSION" ]; then
    cat <<RUBY
  url "https://github.com/smartpointer-com/wealthdb/archive/refs/tags/v$VERSION.tar.gz"
  sha256 "$SHA256"
  license "MIT"
RUBY
    if [ -n "$BOTTLE_TAG" ]; then
        cat <<RUBY

  bottle do
    root_url "https://github.com/smartpointer-com/wealthdb/releases/download/v$VERSION"
    sha256 cellar: :any_skip_relocation, $BOTTLE_TAG: "$BOTTLE_SHA256"
  end
RUBY
    fi
else
    cat <<RUBY
  license "MIT"
  head "https://github.com/smartpointer-com/wealthdb.git", branch: "main"
RUBY
fi
if [ -n "$LOCK_SHA256" ]; then
    cat <<RUBY

  resource "images" do
    url "https://github.com/smartpointer-com/wealthdb/releases/download/v$VERSION/images.lock"
    sha256 "$LOCK_SHA256"
  end
RUBY
fi
cat <<RUBY

  depends_on "go" => :build
  depends_on arch: :arm64
  depends_on :macos
  depends_on "openjdk@21"
  depends_on "python@3.13"

  def install
    # The build downloads the Go modules go.sum names, each held to its
    # checksum there, and nothing else: no module go.sum lacks, and no
    # other Go toolchain than the one Homebrew installed.
    ENV["GOFLAGS"] = "-mod=readonly"
    ENV["GOTOOLCHAIN"] = "local"

    system "./configure", "--engine=native", "--prefix=#{prefix}",
           "GO=#{formula_opt_bin("go")}/go",
           "PYTHON=#{formula_opt_bin("python@3.13")}/python3.13",
           "JAVA=#{formula_opt_bin("openjdk@21")}/java"
    system "make", "build-wealthdb"
RUBY
if [ -n "$LOCK_SHA256" ]; then
    cat <<'RUBY'
    # The release's images.lock, at the root: make install copies it.
    resource("images").stage { buildpath.install "images.lock" }
RUBY
fi
cat <<RUBY
    system "make", "install"
  end

  def caveats
    <<~EOS
      To set up wealthdb, run:
        wealthdb config
      It asks a few questions, then collects the data of your banks.
      From then on, one command does the rest and fetches what is new:
        wealthdb refresh

      Most collectors that sign in to a bank run in a container. The
      first one asks before it installs what that needs:
        brew install colima docker
    EOS
  end

  test do
    assert_match "wealthdb", shell_output("#{bin}/wealthdb version")
    # No config yet: validate says so, and names the setup.
    assert_match "wealthdb config", shell_output("#{bin}/wealthdb config validate 2>&1", 2)
  end
end
RUBY
