# Single-stage image for wealthdb: development, testing, and production
# all run in this image. See docs/DESIGN.md §12 for the rationale.
# The tag names the Go release line, the digest one image of it, so
# every machine builds the engine with the same Go. `make update` moves
# the digest (shared/update/pin-go.py) and writes the image's Go into
# go.mod's toolchain line.
FROM golang:1.27-bookworm@sha256:ce59b41415e2524ae99926fe1f37ce48ba8c194dcbd2a56a65436cdcefa2bd34

WORKDIR /src

# Cache module downloads in a separate layer so source-only changes
# don't invalidate them.
COPY go.mod go.sum* ./
RUN go mod download

COPY . .

# The version stamp `./wealthdb build` reads from git (internal/version).
# It changes with every commit, so the Go build cache lives in a cache
# mount: a new stamp relinks the binary instead of recompiling it.
# -trimpath, as in the native build: the program names its source by
# module path, not by the folders of the build.
ARG WEALTHDB_TAG=
ARG WEALTHDB_BASE=
ARG WEALTHDB_COMMIT=
RUN --mount=type=cache,target=/root/.cache/go-build \
    v=github.com/smartpointer-com/wealthdb/wealthdb/internal/version && \
    go build -trimpath \
        -ldflags "-X $v.Tag=$WEALTHDB_TAG -X $v.Base=$WEALTHDB_BASE -X $v.Commit=$WEALTHDB_COMMIT" \
        -o /usr/local/bin/wealthdb ./cmd/wealthdb

# Default entrypoint is the production binary. wealthdb-go (and
# wealthdb-test over it) overrides it with --entrypoint go.
ENTRYPOINT ["/usr/local/bin/wealthdb"]
