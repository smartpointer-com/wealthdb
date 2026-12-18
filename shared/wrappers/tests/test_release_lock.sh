#!/usr/bin/env bash
# Behavior test of shared/release/lock.py, against a fake registry on
# this computer: it serves an index per repository and tag, asks for a
# token the way GHCR does, and answers 404 for anything else.
#   - the lock pins each collector's image by the digest of its index's
#     own bytes, one line per collector, sorted, under one header line;
#   - a request without a token is answered 401, and the lock fetches one
#     from the realm the answer names, with GHCR_TOKEN when it is set;
#   - two runs over the same images write the same bytes;
#   - a tag the registry lacks, an index without both platforms, a
#     single image instead of an index, and a package not public with no
#     token each stop the lock with status 1 and print no lock;
#   - so do a token service that answers no JSON and an answer cut off,
#     each with a line and no traceback;
#   - a bad version or owner is a usage error, status 2.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"
LOCK="$HERE/../../release/lock.py"
PY="${PYTHON:-python3}"

TMP="$(mktemp -d)"
SERVER=
trap '[[ -n "$SERVER" ]] && kill "$SERVER" 2>/dev/null; rm -rf "$TMP"' EXIT

cat > "$TMP/registry.py" <<'PY'
import base64, json, socketserver, sys
from http.server import BaseHTTPRequestHandler

INDEX = "application/vnd.oci.image.index.v1+json"
def index(*platforms):
    return json.dumps({"schemaVersion": 2, "mediaType": INDEX, "manifests": [
        {"mediaType": "application/vnd.oci.image.manifest.v1+json",
         "digest": "sha256:" + str(i) * 64, "size": 1,
         "platform": {"os": "linux", "architecture": a}} for i, a in enumerate(platforms)]}).encode()
BODIES = {
    "/v2/owner/wealthdb-alpha/manifests/1.2.3": index("amd64", "arm64"),
    "/v2/owner/wealthdb-beta/manifests/1.2.3": index("arm64", "amd64", "unknown"),
    "/v2/owner/wealthdb-onearch/manifests/1.2.3": index("arm64"),
    "/v2/owner/wealthdb-single/manifests/1.2.3": json.dumps(
        {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json"}).encode(),
}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):
        port = self.server.server_address[1]
        if self.path.startswith("/token?"):
            auth = self.headers.get("Authorization", "")
            if "private" in self.path and not auth:
                self.send_response(401); self.end_headers(); return
            with open(sys.argv[2], "a") as f:
                f.write((base64.b64decode(auth[6:]).decode() if auth.startswith("Basic ") else "anonymous") + "\n")
            body = json.dumps({"token": "t0ken"}).encode()
            if "wealthdb-html" in self.path:
                body = b"<html><body>A proxy's page.</body></html>"
        elif self.headers.get("Authorization") != "Bearer t0ken":
            self.send_response(401)
            self.send_header("WWW-Authenticate",
                f'Bearer realm="http://127.0.0.1:{port}/token",service="fake",'
                f'scope="repository:{self.path.split("/manifests/")[0][4:]}:pull"')
            self.end_headers()
            return
        elif self.path == "/v2/owner/wealthdb-cut/manifests/1.2.3":
            # An answer that ends before the length it states.
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b'{"schemaVersion": 2')
            return
        elif self.path in BODIES:
            body = BODIES[self.path]
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Type", INDEX)
        self.end_headers()
        self.wfile.write(body)

# socketserver's server: http.server's looks up the host's name first,
# which takes seconds on some Macs.
srv = socketserver.TCPServer(("127.0.0.1", 0), H)
open(sys.argv[1], "w").write(str(srv.server_address[1]))
srv.serve_forever()
PY
"$PY" -I "$TMP/registry.py" "$TMP/port" "$TMP/tokens" & SERVER=$!
disown "$SERVER"
for _ in $(seq 300); do [[ -s "$TMP/port" ]] && break; sleep 0.1; done
[[ -s "$TMP/port" ]] || { echo "the fake registry did not start" >&2; exit 1; }
PORT="$(cat "$TMP/port")"
export WEALTHDB_REGISTRY="http://127.0.0.1:$PORT"

digest() {
    "$PY" -I - "$PORT" "$1" <<'PY'
import hashlib, sys, urllib.request
req = urllib.request.Request(f"http://127.0.0.1:{sys.argv[1]}/v2/owner/wealthdb-{sys.argv[2]}/manifests/1.2.3",
                             headers={"Authorization": "Bearer t0ken"})
print("sha256:" + hashlib.sha256(urllib.request.urlopen(req).read()).hexdigest())
PY
}

echo "release lock:"
out="$(unset GHCR_TOKEN; "$PY" -I "$LOCK" 1.2.3 owner beta alpha)"; rc=$?
want="# wealthdb v1.2.3: the image of each collector that runs in a container
alpha 127.0.0.1:$PORT/owner/wealthdb-alpha@$(digest alpha)
beta 127.0.0.1:$PORT/owner/wealthdb-beta@$(digest beta)"
[[ "$rc" == 0 && "$out" == "$want" ]] && ok "each image pinned by its index's digest, sorted by name" ||
    bad "rc=$rc: $out"
grep -qx anonymous "$TMP/tokens" && ok "...with a token fetched from the realm the 401 names" ||
    bad "no token was fetched: $(cat "$TMP/tokens")"
again="$(unset GHCR_TOKEN; "$PY" -I "$LOCK" 1.2.3 owner alpha beta)"
[[ "$again" == "$out" ]] && ok "two runs write the same bytes" || bad "a second run wrote: $again"
: > "$TMP/tokens"
GHCR_TOKEN=s3cret "$PY" -I "$LOCK" 1.2.3 owner alpha >/dev/null
grep -qx "token:s3cret" "$TMP/tokens" && ok "GHCR_TOKEN signs the token request" ||
    bad "the token request: $(cat "$TMP/tokens")"

refused() {
    local desc="$1" want="$2" out rc
    shift 2
    out="$("$PY" -I "$LOCK" "$@" 2>&1)"; rc=$?
    [[ "$rc" == 1 ]] && ok "$desc: exit 1" || bad "$desc: exit $rc"
    has "$desc: says why" "$want" "$out"
    lacks "$desc: prints no lock" "@sha256:" "$out"
}
refused "a tag the registry lacks" "owner/wealthdb-alpha:9.9.9: the registry answered HTTP 404" 9.9.9 owner alpha
refused "an index for one platform" "owner/wealthdb-onearch:1.2.3 holds no image for linux/amd64" 1.2.3 owner alpha onearch
refused "a single image" "owner/wealthdb-single:1.2.3 is no index of images for several platforms" 1.2.3 owner single
out="$(unset GHCR_TOKEN; "$PY" -I "$LOCK" 1.2.3 owner private 2>&1)"; rc=$?
[[ "$rc" == 1 ]] && ok "a package not public, without GHCR_TOKEN: exit 1" || bad "exit $rc: $out"
has "...saying so" "owner/wealthdb-private: the registry gives no token to read it (HTTP 401); a package that is not public needs GHCR_TOKEN" "$out"
refused "a token service that answers no JSON" "lock.py: the token service answered no JSON" 1.2.3 owner html
lacks "...with no traceback" "Traceback" "$("$PY" -I "$LOCK" 1.2.3 owner html 2>&1)"
refused "an answer cut off" "lock.py: IncompleteRead" 1.2.3 owner cut
lacks "...with no traceback" "Traceback" "$("$PY" -I "$LOCK" 1.2.3 owner cut 2>&1)"

"$PY" -I "$LOCK" v1.2.3 owner alpha >/dev/null 2>&1; rc=$?
[[ "$rc" == 2 ]] && ok "a version with its v is a usage error" || bad "v1.2.3 exits $rc"
"$PY" -I "$LOCK" 1.2 owner alpha >/dev/null 2>&1; rc=$?
[[ "$rc" == 2 ]] && ok "so is one of two parts" || bad "1.2 exits $rc"
"$PY" -I "$LOCK" 1.2.3 Owner alpha >/dev/null 2>&1; rc=$?
[[ "$rc" == 2 ]] && ok "an owner in capitals is a usage error" || bad "Owner exits $rc"

echo
summary "release lock tests"
