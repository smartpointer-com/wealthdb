# wealthdb/deb-build — where the Debian package is built
# (shared/deb/build.sh): an x86-64 Ubuntu 22.04, the oldest the package
# supports, with Ubuntu's own Java 21 and Python, so ./configure records
# them at the paths the package's dependencies install on every later
# release; Ubuntu's C compiler and C++ library for the engine's cgo; and
# the Go of GO_IMAGE, the image the engine builds FROM
# (wealthdb/Dockerfile), copied in. The engine links this release's
# glibc, the oldest, so it runs on the newer ones too. It holds no
# wealthdb code: a build copies a tree in.
#
# The Go is the one of the machine that builds (BUILDPLATFORM). Go's
# programs are static, so an arm64 Go runs natively in this image where
# Docker runs arm64 and the rest of the image under emulation; Go's own
# runtime faults under QEMU's. It builds for x86-64 either way, and Go's
# output does not depend on the machine it runs on.
#
# APT_DAY is the day (UTC) of the build, which build.sh passes: a new
# day makes the apt layer anew, so every build of one day installs from
# Ubuntu's archive of that day.
ARG GO_IMAGE
ARG UBUNTU=ubuntu:22.04
FROM --platform=$BUILDPLATFORM ${GO_IMAGE} AS go

FROM ${UBUNTU}
ARG APT_DAY
RUN echo "Ubuntu's archive of ${APT_DAY:?}" && \
    apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates curl dpkg-dev g++ gcc git libc6-dev make openjdk-21-jre-headless python3 && \
    rm -rf /var/lib/apt/lists/*
COPY --from=go /usr/local/go /usr/local/go
ENV PATH=/usr/local/go/bin:$PATH GOARCH=amd64 CGO_ENABLED=1
# A build is not root, and works here.
RUN mkdir -m 1777 /work
WORKDIR /work
