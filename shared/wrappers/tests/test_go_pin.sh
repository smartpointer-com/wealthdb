#!/usr/bin/env bash
# Behaviour test of shared/update/pin-go.py:
#   - in this checkout, wealthdb/Dockerfile builds FROM a golang tag
#     pinned by digest;
#   - --digest pins the digest given, in the FROM line alone, keeping
#     the file's mode; a line with no digest gets one; the digest
#     already pinned changes nothing;
#   - a malformed digest, or a Dockerfile with no golang FROM or two,
#     fails and leaves the file as it was;
#   - from the registry, the tag's digest is asked for with a token and
#     the image index's media types; an answer with no digest, or a
#     registry that cannot be reached, fails and changes nothing.
# Every write goes to a copy of the Dockerfile. The registry is a
# loopback server; nothing leaves the host.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"
PIN="$ROOT/shared/update/pin-go.py"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
D="$TMP/tree/wealthdb/Dockerfile"
A=sha256:$(printf 'a%.0s' $(seq 64))
B=sha256:$(printf 'b%.0s' $(seq 64))

# tree LINE: a Dockerfile in $TMP/tree whose FROM is LINE.
tree() {
    mkdir -p "$TMP/tree/wealthdb"
    printf '# the engine\n%s\n\nWORKDIR /src\n' "$1" > "$D"
    chmod 0640 "$D"
}
run() { python3 -I "$PIN" --root "$TMP/tree" "$@" 2>&1; }

echo "this checkout:"
grep -qE '^FROM golang:[A-Za-z0-9_.-]+@sha256:[0-9a-f]{64}$' "$ROOT/wealthdb/Dockerfile" &&
    ok "the engine's Go image is pinned by digest" ||
    bad "wealthdb/Dockerfile: $(grep '^FROM' "$ROOT/wealthdb/Dockerfile")"

echo "--digest:"
tree "FROM golang:1.26-bookworm@$A"
out="$(run --digest "$B")"
check() { if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1 (got '$2', want '$3')"; fi; }
check "it pins the digest given" "$(sed -n 2p "$D")" "FROM golang:1.26-bookworm@$B"
check "...and changes no other line" "$(sed -n '1p;3,$p' "$D" | tr '\n' '|')" "# the engine||WORKDIR /src|"
check "...nor the file's mode" "$(stat -c %a "$D" 2>/dev/null || stat -f %Lp "$D")" "640"
has "...and says what it moved" "pinned to $B (was $A)" "$out"
out="$(run --digest "$B")"
has "the digest already pinned changes nothing" "already pinned to $B" "$out"
tree "FROM golang:1.26-bookworm"
run --digest "$A" >/dev/null
check "a tag with no digest gets one" "$(sed -n 2p "$D")" "FROM golang:1.26-bookworm@$A"

echo "refusals:"
tree "FROM golang:1.26-bookworm@$A"
before="$(cat "$D")"
out="$(run --digest sha256:abc)"
has "a malformed digest fails" "is not sha256: and 64 hex digits" "$out"
check "...and changes nothing" "$(cat "$D")" "$before"
tree "FROM debian:bookworm"
out="$(run --digest "$B")"
has "no golang FROM fails" "0 lines 'FROM golang:TAG" "$out"
printf 'FROM golang:1.26-bookworm\nFROM golang:1.25-bookworm\n' > "$D"
before="$(cat "$D")"
out="$(run --digest "$B")"
has "two golang FROMs fail" "2 lines 'FROM golang:TAG" "$out"
check "...and change nothing" "$(cat "$D")" "$before"

echo "from the registry:"
tree "FROM golang:1.26-bookworm@$A"
out="$(python3 -I - "$PIN" "$TMP/tree" "$B" <<'PY' 2>&1
import http.server, importlib.util, json, sys, threading
spec = importlib.util.spec_from_file_location("pin", sys.argv[1])
pin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin)
root, digest, seen = sys.argv[2], sys.argv[3], []

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):  # the token
        body = json.dumps({"token": "t0k"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_HEAD(self):  # the manifest of the tag
        seen.append((self.path, self.headers.get("Authorization"), self.headers.get("Accept")))
        self.send_response(200)
        if not self.path.startswith("/bare/"):
            self.send_header("Docker-Content-Digest", digest)
        self.end_headers()

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
base = f"http://127.0.0.1:{srv.server_address[1]}"
threading.Thread(target=srv.serve_forever, daemon=True).start()
rc = pin.main(["--root", root, "--registry", base, "--auth", base + "/token"])
print("rc:", rc)
path, auth, accept = seen[0]
print("path:", path)
print("auth:", auth)
print("index asked:", "application/vnd.oci.image.index.v1+json" in accept)
before = open(root + "/wealthdb/Dockerfile").read()
print("bare rc:", pin.main(["--root", root, "--registry", base + "/bare", "--auth", ""]))
print("bare unchanged:", open(root + "/wealthdb/Dockerfile").read() == before)
srv.shutdown()
srv.server_close()
print("gone rc:", pin.main(["--root", root, "--registry", base, "--auth", ""]))
print("gone unchanged:", open(root + "/wealthdb/Dockerfile").read() == before)
PY
)"
has "the tag's digest is pinned" "rc: 0" "$out"
check "...read from the tag's manifest" "$(sed -n 2p "$D")" "FROM golang:1.26-bookworm@$B"
has "...asked for by its tag" "path: /v2/library/golang/manifests/1.26-bookworm" "$out"
has "...with the token" "auth: Bearer t0k" "$out"
has "...as an image index" "index asked: True" "$out"
has "an answer with no digest fails" "bare rc: 1" "$out"
has "...naming what was missing" "no digest in the answer" "$out"
has "...and changes nothing" "bare unchanged: True" "$out"
has "a registry that cannot be reached fails" "gone rc: 1" "$out"
has "...and changes nothing" "gone unchanged: True" "$out"

echo
summary "Go pin tests"
