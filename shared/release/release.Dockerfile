# The release image of a collector that runs in a container: its image,
# with the collector's folder copied in at /app. An installed copy runs
# it as its images.lock pins it, and mounts no code (a checkout mounts
# its own over /app). The context is the collector's folder, and IMAGE
# is the image built from its Dockerfile:
#   docker build -f shared/release/release.Dockerfile \
#       --build-arg IMAGE=wealthdb/chase:latest collectors/chase
# `make release-images` builds every one (shared/release/images.sh).
ARG IMAGE
FROM ${IMAGE}
COPY . /app/
