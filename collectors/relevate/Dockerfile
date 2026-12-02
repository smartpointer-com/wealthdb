# REST-only collector: build on the shared slim-Python base, which
# provides the Python/pip env settings and a pre-installed collectorkit.
ARG WEALTHDB_IMAGE_TAG=latest
FROM wealthdb/base-python:${WEALTHDB_IMAGE_TAG}

COPY requirements.txt /app/
RUN pip install -r requirements.txt

# No source: a checkout's run mounts it over /app, and its test copies
# it there, entrypoint.sh included. A release image adds it
# (shared/release/release.Dockerfile). So this image holds only what the
# code runs on.

# Image default user is root. The wrapper runs the container with
# `--user $(id -u):$(id -g)` so files written to mounted volumes
# have host-correct ownership. Single-tenant single-trusted-origin
# (pens-expert.ch only); no sandbox-side concerns to address.

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["help"]
