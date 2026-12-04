#!/usr/bin/env bash
# Behaviour test of the wheel locks of the host collectors
# (collectors/<name>/requirements.lock, shared/update/lock-wheels.py):
#   - a host collector whose requirements name a package beyond pytest
#     has a lock, made from its requirements.txt as it is now; one that
#     needs none has no lock, nor has one that runs in a container;
#     host-lib.sh, which reads a lock, and lock-wheels.py, which writes
#     it, agree on which collectors need packages;
#   - each lock has one section per target lock-wheels.py names, a
#     size on each, and every line pins a version and SHA-256 hashes;
#   - lock-wheels.py: a requirement's markers are read for the target,
#     not for the Python that runs the lock; a wheel's hash is kept when
#     the target takes one of its tags; a dependency the target's own
#     markers add, and that pip left out, is found missing; a wheel the
#     target's markers do not reach is left out; a version a requirement
#     excludes fails the lock.
# It reads the tree and writes only under a temporary folder; nothing
# is fetched.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

sha() { { sha256sum "$1" 2>/dev/null || shasum -a 256 "$1"; } | cut -d' ' -f1; }
sandbox_env "$TMP"
# shellcheck disable=SC1091
source "$ROOT/shared/wrappers/host-lib.sh"

echo "the locks of the tree:"
locked=0
for req in "$ROOT"/collectors/*/requirements.txt; do
    dir="$(dirname "$req")"
    name="$(basename "$dir")"
    lock="$dir/requirements.lock"
    # A collector in a container installs its requirements in its image.
    if [[ -f "$dir/Dockerfile" && ! -f "$dir/.host-venv" ]]; then
        [[ -e "$lock" ]] && bad "$name runs in a container, and has a lock"
        continue
    fi
    # The rule an installed copy reads, which lock-wheels.py is held to
    # below.
    if ! HERE="$dir" host_needs_packages; then
        printf '%s\t0\n' "$req" >> "$TMP/needs"
        [[ -e "$lock" ]] && bad "$name needs no package, and has a lock" || ok "$name needs no package, and has no lock"
        continue
    fi
    printf '%s\t1\n' "$req" >> "$TMP/needs"
    locked=$((locked + 1))
    if [[ ! -f "$lock" ]]; then
        bad "$name needs packages and has no requirements.lock: run make update-wheels"
        continue
    fi
    [[ "$(sed -n 's/^# requirements.txt sha256://p' "$lock")" == "$(sha "$req")" ]] &&
        ok "$name's lock is made from its requirements.txt as it is" ||
        bad "$name's requirements.txt changed since its lock was made: run make update-wheels"
    odd="$(grep -vE '^(#.*|\[[a-z0-9_-]+\] [0-9]+ MB|[A-Za-z0-9._-]+==[^ ]+( --hash=sha256:[0-9a-f]{64})+)?$' "$lock")"
    [[ -z "$odd" ]] && ok "...each line a section, or a version pinned with its hashes" || bad "...lines of another form: $odd"
    sections="$(grep -o '^\[[^]]*\]' "$lock" | tr -d '[]' | tr '\n' ' ')"
    printf '%s %s\n' "$name" "$sections" >> "$TMP/sections"
done
[[ "$locked" -gt 0 ]] && ok "the tree has collectors with a lock" || bad "no collector has a lock"

echo "lock-wheels.py:"
if ! python3 -c 'import pip._vendor.packaging' 2>/dev/null; then
    bad "python3 has no pip, which lock-wheels.py needs"
    summary "wheel lock tests"
    exit
fi
# The checks print OK or BAD lines, which count here.
py_checks() {
python3 - "$ROOT/shared/update/lock-wheels.py" "$TMP" <<'PY'
import importlib.util, os, sys, zipfile
spec = importlib.util.spec_from_file_location("lw", sys.argv[1])
lw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lw)
tmp = sys.argv[2]
from pip._vendor.packaging.requirements import Requirement

def ok(m): print(f"OK {m}")
def bad(m): print(f"BAD {m}")
def check(m, got, want): ok(m) if got == want else bad(f"{m}: got {got!r}, want {want!r}")

names = [t for t, _, _ in lw.TARGETS]
with open(os.path.join(tmp, "sections")) as f:
    for line in f:
        name, *have = line.split()
        check(f"{name}'s lock has a section for each target", have, names)
with open(os.path.join(tmp, "needs")) as f:
    rows = [line.rstrip("\n").rsplit("\t", 1) for line in f]
differ = [os.path.basename(os.path.dirname(req)) for req, need in rows
          if bool(lw.requirements(req)) != (need == "1")]
check("lock-wheels.py and host-lib.sh agree on which collectors need packages", differ, [])

mac, lin = lw.environment("macos", (3, 13)), lw.environment("linux", (3, 10))
darwin = Requirement('ocrmac>=1; sys_platform == "darwin"')
linux = Requirement('rapidocr>=3; sys_platform != "darwin"')
check("a darwin marker holds for a Mac target", (lw.applies(darwin, mac), lw.applies(darwin, lin)), (True, False))
check("...and its opposite for a Linux one", (lw.applies(linux, mac), lw.applies(linux, lin)), (False, True))
old = Requirement('tomli>=1; python_version < "3.11"')
check("a Python marker is read for the target's Python",
      (lw.applies(old, lin), lw.applies(old, lw.environment("linux", (3, 12)))), (True, False))
extra = Requirement('h2>=3; extra == "http2"')
check("an extra's dependency counts only with the extra",
      (lw.applies(extra, lin), lw.applies(extra, lin, ("http2",))), (False, True))

def f(fn, h): return {"filename": fn, "digests": {"sha256": h}}
files = [
    f("z-1.0-cp313-cp313-macosx_11_0_arm64.whl", "a"),
    f("z-1.0-cp313-cp313-macosx_14_0_arm64.whl", "b"),
    f("z-1.0-cp313-cp313-macosx_10_13_x86_64.whl", "c"),
    f("z-1.0-cp312-cp312-macosx_11_0_arm64.whl", "d"),
    f("z-1.0-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl", "e"),
    f("z-1.0-cp313-cp313-manylinux_2_39_x86_64.whl", "e2"),
    f("z-1.0-cp313-cp313-musllinux_1_2_x86_64.whl", "g"),
    f("z-1.0-cp39-abi3-macosx_11_0_arm64.whl", "h"),
    f("z-1.0-py3-none-any.whl", "i"),
    f("z-1.0.tar.gz", "j"),
]
check("a Mac target keeps its own wheels, any newer macOS, abi3 and pure ones",
      lw.fitting_hashes(files, lw.accepted_tags("macos", (3, 13))), ["a", "b", "h", "i"])
check("a Linux target keeps manylinux of any glibc and pure ones, and no sdist",
      lw.fitting_hashes(files, lw.accepted_tags("linux", (3, 13))), ["e", "e2", "i"])

def wheel(name, version, *requires):
    path = os.path.join(tmp, f"{name}-{version}-py3-none-any.whl")
    meta = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    meta += "".join(f"Requires-Dist: {r}\n" for r in requires) + "\nA description.\n"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(f"{name}-{version}.dist-info/METADATA", meta)
    return path

a = wheel("a", "1.0", "b>=2", 'c; python_version < "3.11"')
b = wheel("b", "2.1", "d[fast]")
d = wheel("d", "1.0", 'e; extra == "fast"')
e = wheel("e", "1.0")
top = [Requirement("a")]
lin12 = lw.environment("linux", (3, 12))
def missing(wheels, env): return [r.name for r in lw.closure(wheels, top, env)[0]]
check("on 3.10, a dependency only 3.10 needs is missing", missing([a, b, d, e], lin), ["c"])
check("on 3.12 nothing is", missing([a, b, d, e], lin12), [])
check("an extra a dependency names brings in what it adds", missing([a, b, d], lin12), ["e"])
c = wheel("c", "1.0")
check("every wheel the closure reaches is kept, in its order",
      lw.closure([a, b, c, d, e], top, lin)[1], [a, b, c, d, e])
check("...and one the target's markers do not reach is left out",
      lw.closure([a, b, c, d, e], top, lin12)[1], [a, b, d, e])
x = wheel("x", "1.0")
check("...as is one no requirement names", lw.closure([a, b, d, e, x], top, lin12)[1], [a, b, d, e])
k = wheel("k", "1.0", 'x; sys_platform == "linux"')
check("a dependency the computer's markers add, and the target's do not, is left out",
      lw.closure([k, x], [Requirement("k")], mac), ([], [k]))
try:
    lw.closure([a, wheel("b", "1.0"), d, e], top, lin12)
    bad("a version a requirement excludes passes")
except lw.Failure as err:
    check("a version a requirement excludes fails the lock", "b>=2 is needed, and 1.0 is resolved" in str(err), True)

text = lw.lock_text("col", "f" * 64, [["[linux-x86_64-cp312] 4 MB", "x==1 --hash=sha256:" + "0" * 64]])
check("the lock names the hash of its requirements.txt",
      "# requirements.txt sha256:" + "f" * 64 in text.splitlines(), True)
PY
}
while read -r word rest; do
    case "$word" in
        OK) ok "$rest" ;;
        BAD) bad "$rest" ;;
        *) bad "lock-wheels.py: $word $rest" ;;
    esac
done < <(py_checks 2>&1)
summary "wheel lock tests"
