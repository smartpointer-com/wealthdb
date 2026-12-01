# Shared base for the camoufox-using collectors: Ubuntu, Python, the
# system libraries and fonts a browser needs, Xvfb/x11vnc, the shared
# entrypoint bootstrap (/opt/entrypoint-lib.sh) that each collector's
# entrypoint.sh sources, collectorkit, camoufox-pinned Playwright and,
# unless built with CAMOUFOX_BROWSER=none, the pinned Camoufox browser.
# Collectors FROM this skip their own camoufox setup; their
# requirements.txt only needs to add per-collector extras (pdfplumber,
# pypdfium2, pytest).
#
# It carries none of Playwright's browsers: the collectors on it run
# Camoufox, and cointracking installs the Firefox its own Playwright pin
# needs. What a site sees of the system is that of base-playwright: the
# same Ubuntu release, and the libraries and fonts Playwright installs
# for all three of its browsers, so a Camoufox launch finds the graphics
# and font stack of base-playwright.
#
# Build context is shared/ (so collectorkit/ is resolvable):
#   docker build -f images/base-camoufox.Dockerfile -t wealthdb/base-camoufox:latest .
#
# `make base-images` (or `make all`, or any `make build-<name>`) is the
# way in: it also passes the two inputs below that the command above
# leaves out, the browser mode and the local archive.
FROM ubuntu:24.04 AS base

ARG DEBIAN_FRONTEND=noninteractive
ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# Ubuntu's archives over HTTPS, as in base-playwright: port 80 to them is
# unreachable from some networks. Ubuntu's image has no CA certificates
# to check the archive's server with, so the first fetch checks it with
# the bundle of base-python's parent image, and installs Ubuntu's own
# ca-certificates, which then replaces that bundle.
COPY --from=python:3.12-slim-bookworm /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
RUN sed -i -E 's#http://(ports|archive|security)\.ubuntu\.com#https://\1.ubuntu.com#g' \
        /etc/apt/sources.list.d/ubuntu.sources && \
    apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates && \
    rm -rf /var/lib/apt/lists/*

# The browser build, camoufox-py, and Playwright are a matched set: the
# browser's juggler patches target a specific Playwright protocol, and a
# newer Playwright crashes camoufox-launched Firefox, so Playwright is
# pinned here for every collector built on this image. Bump
# CAMOUFOX_BUILD deliberately and re-validate the collectors against
# their sources' bot detection; camoufox-py's own fetch constraint spans
# Firefox majors, which is why the build is pinned explicitly below (see
# fetch-camoufox.py).
#
# `playwright install-deps` with no browser named installs the system
# packages of all three browsers and of Playwright's own tools (Xvfb and
# the fonts), as base-playwright's image has them. Camoufox may load some
# that Playwright lists for Chromium or WebKit only, such as the Mesa
# graphics stack, so none is left out. /ms-playwright stays empty here: a
# collector that runs Playwright's own Firefox installs it there
# (cointracking).
#
# Xvfb gives a browser a virtual display to run headed with no GPU or
# monitor; x11vnc serves that display over VNC for the explore harnesses
# and the vnc-login fallbacks. /tmp/.X11-unix is made world-writable and
# sticky at build time: Xvfb's own mkdir of it fails for the non-root
# user the containers run as.
RUN apt-get update && \
    apt-get install -y --no-install-recommends python3 python3-pip && \
    pip install 'camoufox[geoip]>=0.4.11,<0.5' 'playwright==1.49.0' && \
    playwright install-deps && \
    apt-get install -y --no-install-recommends xvfb x11vnc && \
    rm -rf /var/lib/apt/lists/* && \
    mkdir -p /ms-playwright /tmp/.X11-unix && \
    chmod 1777 /tmp/.X11-unix && \
    chmod 0777 /ms-playwright

WORKDIR /app

# Bake in the shared collector library.
COPY collectorkit /opt/collectorkit
RUN pip install /opt/collectorkit

# The entrypoint engine (verb dispatch, Xvfb / x11vnc and the
# browser-cache link), sourced by every collector's entrypoint.
COPY images/entrypoint-lib.sh /opt/entrypoint-lib.sh

# The directory of the local browser archive, as the named build context
# camoufox-archive (docker build --build-context camoufox-archive=DIR).
# Without one, this empty stage stands in, and the build downloads.
FROM scratch AS camoufox-archive

FROM base

# The pinned build and, per CPU architecture, two checksums: the one its
# local archive must have (camoufox-archive.py; empty: no archive of that
# architecture is known, and one present fails the build), and the
# SHA-256 of the release's zip, as GitHub lists it, which a download must
# have (fetch-camoufox.py).
ARG CAMOUFOX_BUILD=152.0.4-beta.26
ARG CAMOUFOX_SUM_ARM64=4f11de50b1ecc0cc4527a6d4af0b22f8ad33f494cd94d8b4049d62f830d440d4
ARG CAMOUFOX_SUM_AMD64=
ARG CAMOUFOX_ZIP_SUM_ARM64=1757d46f03f62ae01b48b8f2c288acd92652835dac3f5e2bfe046470336d76d4
ARG CAMOUFOX_ZIP_SUM_AMD64=a03872a221ab766f58d04fdaf0d7f3431c2662d5086844c67d2fc01154ebc1f8

# CAMOUFOX_BROWSER=bundle (the default) bakes in the browser; none
# leaves it out, for the images the unit tests run in, which never start
# one. The mode stays in the image's environment, and
# collectorkit.launch.require_browser stops a launch in a none image.
ARG CAMOUFOX_BROWSER=bundle
ARG TARGETARCH
ENV WEALTHDB_CAMOUFOX_BROWSER=${CAMOUFOX_BROWSER}

# Camoufox doesn't bundle the patched Firefox binary in the wheel, so
# the image carries the pinned build itself: self-contained,
# reproducible, and fast on first run. The build comes from the local
# archive camoufox-cache-<build>-lin.<arch>.tgz when the archive context
# holds it. The archive is checked against the pinned checksum and
# unpacked into the cache, and fetch-camoufox.py then keeps it. Without
# the archive, fetch-camoufox.py downloads the build and checks the zip
# against its pinned SHA-256 before unpacking it. Either way it
# lands under /root/.cache/camoufox/. The runtime user has HOME=/tmp,
# so a naive setup would force a 700MB re-download on every container
# start. The tree moves to a world-readable /opt/camoufox-cache, and
# /opt/entrypoint-lib.sh links it into the runtime user's cache path.
# A link from root's cache path keeps a run as root on the same tree.
COPY images/fetch-camoufox.py images/camoufox-archive.py /tmp/
RUN --mount=type=bind,from=camoufox-archive,target=/archive \
    set -e; \
    case "$CAMOUFOX_BROWSER" in \
    none) ;; \
    bundle) \
        archive="/archive/camoufox-cache-$CAMOUFOX_BUILD-lin.$TARGETARCH.tgz"; \
        case "$TARGETARCH" in \
            arm64) sum="$CAMOUFOX_SUM_ARM64"; zipsum="$CAMOUFOX_ZIP_SUM_ARM64" ;; \
            amd64) sum="$CAMOUFOX_SUM_AMD64"; zipsum="$CAMOUFOX_ZIP_SUM_AMD64" ;; \
            *) sum=; zipsum= ;; \
        esac; \
        mkdir -p /root/.cache; \
        if [ -e "$archive" ]; then \
            python3 /tmp/camoufox-archive.py unpack "$archive" "$sum" /root/.cache/camoufox; \
        fi; \
        python3 /tmp/fetch-camoufox.py "$CAMOUFOX_BUILD" "$zipsum"; \
        mv /root/.cache/camoufox /opt/camoufox-cache; \
        ln -s /opt/camoufox-cache /root/.cache/camoufox; \
        chmod -R go+rX /opt/camoufox-cache ;; \
    *) echo "base-camoufox: CAMOUFOX_BROWSER is bundle or none, not '$CAMOUFOX_BROWSER'" >&2; \
       exit 1 ;; \
    esac; \
    rm /tmp/fetch-camoufox.py /tmp/camoufox-archive.py
