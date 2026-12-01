#!/usr/bin/env python3
"""Fetch an exact, pinned Camoufox browser build into the local cache.

`python -m camoufox fetch` installs the newest GitHub release satisfying
camoufox-py's own constraint — which bounds only the `beta.N` release
suffix (`>=beta.19, <1`), not the Firefox major underneath. A routine
image rebuild can therefore silently swap the browser under every
camoufox collector at once — and a Firefox-major jump can crash
profile migration on first start, killing a login with nothing but a
masked TargetClosedError.

This fetches one reviewed build instead, so rebuilds are reproducible.
A build already in the cache, unpacked there from the local archive
(camoufox-archive.py), is kept; only the GeoLite2 database and an
add-on the cache lacks are then fetched.
Bumping the pin is a deliberate act: change the build arg in
base-camoufox.Dockerfile and re-validate the collectors against their
sources' bot detection (the browser build, camoufox-py, and Playwright
versions are a matched set — see the Dockerfile comments).

A download is checked before it is unpacked: the zip's SHA-256 must be
the one pinned for this architecture (GitHub lists it beside the
release's assets). A pin left empty stops a download.

Usage: fetch-camoufox.py <version>-<release> ZIP_SHA256
    e.g. fetch-camoufox.py 152.0.4-beta.26 1757d46f…
"""
from __future__ import annotations

import hashlib
import os
import sys
from importlib.metadata import version as dist_version

from camoufox.addons import DefaultAddons, get_addon_path, maybe_download_addons
from camoufox.locale import MMDB_FILE, MMDB_REPO, MaxMindDownloader, download_mmdb
from camoufox.pkgman import OS_NAME, CamoufoxFetcher, Version


def _stale(what: str) -> None:
    """Stop where camoufox-py no longer has a name this script replaces.
    Assigning a name the package no longer reads succeeds without a word
    and brings the GitHub API lookup back."""
    sys.exit(f"fetch-camoufox: camoufox-py {dist_version('camoufox')} has no "
             f"{what}; re-check this script's patches against that release")


def _patch(cls: type, name: str, fn) -> None:
    """Replace method cls.name with fn, or stop (_stale)."""
    if not callable(getattr(cls, name, None)):
        _stale(f"{cls.__name__}.{name}")
    setattr(cls, name, fn)


def _installed() -> str | None:
    """The build in the cache, or None when it holds none."""
    try:
        return Version.from_path().full_string
    except FileNotFoundError:
        return None


def _checked(extract, want: str):
    """extract_zip that unpacks only a zip whose SHA-256 is want."""
    def run(zip_file) -> None:
        zip_file.flush()
        zip_file.seek(0)
        h = hashlib.sha256()
        for chunk in iter(lambda: zip_file.read(1 << 20), b""):
            h.update(chunk)
        zip_file.seek(0)
        if h.hexdigest() != want:
            sys.exit(f"fetch-camoufox: the downloaded zip has SHA-256 "
                     f"{h.hexdigest()}, not the pinned {want}")
        extract(zip_file)
    return run


def _fetch(version: str, release: str, pin: str, zip_sum: str) -> None:
    # The fetcher's constructor looks up the newest supported release
    # through the GitHub API, which serves 60 unauthenticated calls an
    # hour per address; a shared CI runner can exhaust that. The pin makes
    # the lookup pointless, so the constructor skips it and the fetcher
    # points at the pinned asset straight away. The asset URL shape
    # matches CamoufoxFetcher.check_asset
    # (camoufox-<version>-<release>-<os>.<arch>.zip under the v<pin> tag).
    _patch(CamoufoxFetcher, "fetch_latest", lambda self: None)
    fetcher = CamoufoxFetcher()
    url = ("https://github.com/daijro/camoufox/releases/download/"
           f"v{pin}/camoufox-{pin}-{OS_NAME}.{fetcher.arch}.zip")
    fetcher._version_obj = Version(release=release, version=version)
    fetcher._url = url
    # install() reads the pin through these properties; one that no
    # longer reads the private names above would install another build.
    try:
        read = (fetcher.url, fetcher.version, fetcher.release)
    except (AttributeError, ValueError):
        read = None
    if read != (url, version, release):
        _stale("CamoufoxFetcher.url/version/release over _url and _version_obj")
    if not callable(getattr(fetcher, "extract_zip", None)):
        _stale("CamoufoxFetcher.extract_zip")
    fetcher.extract_zip = _checked(fetcher.extract_zip, zip_sum)
    fetcher.install()


def main(pin: str, zip_sum: str) -> int:
    version, sep, release = pin.partition("-")
    if not sep or not version or not release:
        print(f"fetch-camoufox: bad pin {pin!r}; expected "
              f"<version>-<release>, e.g. 152.0.4-beta.26",
              file=sys.stderr)
        return 2

    if _installed() != pin:
        if not zip_sum:
            print(f"fetch-camoufox: no zip checksum is pinned for this "
                  f"architecture, so {pin} is not downloaded",
                  file=sys.stderr)
            return 1
        _fetch(version, release, pin, zip_sum)

    installed = Version.from_path()
    if installed.full_string != pin:
        print(f"fetch-camoufox: installed {installed.full_string}, "
              f"wanted {pin}", file=sys.stderr)
        return 1

    # The CLI `python -m camoufox fetch` this script replaces also
    # downloads the GeoLite2 database and the default addons (uBlock
    # Origin); CamoufoxFetcher.install() covers only the browser. Bake
    # both here: at runtime the package dir and the staged /opt cache are
    # read-only to the container user, so a lazy first-use download can
    # only crash the launch (geoip) or silently drop UBO from the
    # fingerprint. maybe_download_addons swallows its own failures with a
    # printed message, hence the existence re-check. The GeoLite2 lookup
    # is a GitHub API call too; GitHub's fixed "latest" download link
    # serves the same file without one.
    _patch(MaxMindDownloader, "get_asset", lambda self: (
        f"https://github.com/{MMDB_REPO}/releases/latest/download/"
        "GeoLite2-City.mmdb"))
    download_mmdb()
    maybe_download_addons(list(DefaultAddons))
    missing = [a.name for a in DefaultAddons
               if not os.path.exists(get_addon_path(a.name))]
    if missing or not os.path.exists(str(MMDB_FILE)):
        print(f"fetch-camoufox: geoip/addon staging incomplete "
              f"(mmdb present={os.path.exists(str(MMDB_FILE))}, "
              f"missing addons={missing})", file=sys.stderr)
        return 1

    print(f"fetch-camoufox: installed {installed.full_string} "
          f"+ GeoLite2 + {[a.name for a in DefaultAddons]}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2]))
