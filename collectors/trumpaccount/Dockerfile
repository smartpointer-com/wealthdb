# Headed-browser (Camoufox) collector for a Trump account (an IRC §530A
# savings account for a minor) at trumpaccount.com. Builds on the shared
# base-camoufox image, which provides Firefox/Xvfb/x11vnc OS deps,
# camoufox + the matching Playwright pin, the pre-fetched Firefox bundle at
# /opt/camoufox-cache, and the collectorkit shared package.
#
# The sign-in carries a reCAPTCHA Enterprise token that only a browser
# mints (DESIGN.md §A), so Camoufox drives it.
ARG WEALTHDB_IMAGE_TAG=latest
FROM wealthdb/base-camoufox:${WEALTHDB_IMAGE_TAG}

WORKDIR /app

# poppler-utils provides `pdftotext`, which reads the monthly statements
# (statement_parser.py).
RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/*

# Install per-collector deps only — camoufox/playwright/collectorkit are
# already in the base.
COPY requirements.txt /app/
RUN pip install -r requirements.txt

# No source. The wrapper mounts the checkout over /app on every verb
# (shared/wrappers/wrapper-lib.sh), and the Makefile's test rule copies it
# there, entrypoint.sh included. So the image holds only what the code
# runs on.

# Image default user is root. The wrapper runs the container with
# `--user $(id -u):$(id -g)` so files written to mounted volumes have
# host-correct ownership.

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["help"]
