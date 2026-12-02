# The release image of a collector that runs in a container: its image,
# with the collector's folder copied in at /app. An installed copy runs
# it as its images.lock pins it, and mounts no code (a checkout mounts
# its own over /app). IMAGE is the image built from the collector's
# Dockerfile, and the context is the files git tracks in its folder:
# `make release-images` builds every one (shared/release/images.sh).
ARG IMAGE
FROM ${IMAGE}
COPY . /app/
