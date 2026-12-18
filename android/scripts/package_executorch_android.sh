#!/usr/bin/env bash
# Pack the ExecuTorch Android runners that build_executorch_llama_main.sh left in a build root into a release archive:
# the three XNNPACK runners, BUILD_INFO.json, SHA256SUMS, NOTICE.txt and the licence texts. Linux (GNU tar). Never publishes.
#
#   ET_RUNNERS="llama_main gemma4_e2e_runner et_native_bench" BENCH_BIN_ROOT=<build root>/bin ET_SRC=<build root>/src/executorch \
#     android/scripts/build_executorch_llama_main.sh
#   android/scripts/package_executorch_android.sh <build root> <ndk directory>      # writes <build root>/pkg-executorch-v1.5.1/
#
# Keep the build root at a path without a user name, such as /var/tmp/et-v1.5.1: the sources' __FILE__ strings end up in
# the runners, and this script stops when a packed file holds a home directory path.
# The licence texts are those nearest above each source or header in the compiler's .d files. A file of a third-party
# directory that has no licence text of its own stops the script.
set -euo pipefail
TAG=v1.5.1 COMMIT=3b60683923245cf472b7323426920e15623ba361
R=$(cd "${1:?build root}" && pwd -P); NDK=$(cd "${2:?ndk directory}" && pwd -P); SRC=$R/src/executorch; BIN=$R/bin/executorch-$TAG
N=executorch-$TAG-android-arm64-xnnpack; OUT=$R/pkg-executorch-$TAG
RUNNERS=(llama_main gemma4_e2e_runner et_native_bench)
[ "$(git -C "$SRC" rev-parse HEAD)" = "$COMMIT" ] || { echo "$SRC is not at $TAG" >&2; exit 1; }
[ -z "$(git -C "$SRC" status --porcelain --untracked-files=no)" ] || { echo "$SRC has local changes" >&2; exit 1; }
(cd "$BIN" && sha256sum --quiet -c SHA256SUMS)
python3 - "$BIN" "$COMMIT" "${RUNNERS[@]}" <<'PY'
import hashlib, json, sys
d, commit, names = sys.argv[1], sys.argv[2], sys.argv[3:]
info = json.load(open(f"{d}/BUILD_INFO.json"))
for n in names:
    r = info["runners"][n]
    sha = hashlib.sha256(open(f"{d}/{n}", "rb").read()).hexdigest()
    assert r[f"{n}_sha256"] == sha and r["commit"] == commit and r["backend"] == "xnnpack", f"{n}: BUILD_INFO.json is of another build"
PY
S=$(mktemp -d "$R/pack.XXXXXX"); trap 'rm -rf "$S"' EXIT; P=$S/$N; mkdir "$P"
for f in "${RUNNERS[@]}"; do install -m 755 "$BIN/$f" "$P/$f"; done
python3 - "$SRC" "$P" "$R" "$NDK" "$BIN/BUILD_INFO.json" <<'PY'
import glob, os, re, subprocess, sys
root, out, build, ndk, info = os.path.realpath(sys.argv[1]), *sys.argv[2:6]
names = ("LICENSE", "LICENSE.txt", "LICENSE.md", "LICENSE.MIT", "COPYING", "COPYING.txt", "LICENCE", "LICENSES")
files, deps = set(), 0
for d, _, fs in os.walk(os.path.join(root, "cmake-out-android")):
    for f in fs:
        if f.endswith(".d"):
            deps += 1
            text = open(os.path.join(d, f), errors="replace").read().replace("\\\n", " ")
            files.update(os.path.realpath(x) for x in text.split()[1:] if x.startswith("/"))
assert deps > 500, f"only {deps} .d files under cmake-out-android: not a full build tree"
torch = os.path.join(build, "venv")
hits, missing = set(), set()
def licence(f):
    """(the nearest licence file above f, f's innermost third-party directory): None for one not inside that directory."""
    hit, p = None, os.path.dirname(f)
    while p.startswith(build + "/") and not hit:
        hit = next((os.path.join(p, n) for n in names if os.path.exists(os.path.join(p, n))), None)
        p = os.path.dirname(p)
    own = re.match(r".*/(?:third-party|third_party|_deps)/[^/]+/", f)
    return (None if own and hit and not hit.startswith(own.group(0)) else hit), (own.group(0) if own else os.path.dirname(f))
made = os.path.join(root, "cmake-out-android") + "/"
# copied from llama.cpp with the MIT text only in the comment that opens this file
in_source = {os.path.join(root, "extension/llm/tokenizers/third-party/llama.cpp-unicode") + "/": "src/unicode.cpp"}
for f in files:
    if f.startswith(("/usr/", ndk + "/", torch + "/")):
        continue
    hit, where = licence(f)
    if not hit and f.startswith(made):   # a generated header: the directory it was generated for
        hit, where = licence(os.path.join(root, f[len(made):]))
    if hit or where in in_source:
        hits.add(hit or where + in_source[where])
    else:
        missing.add(where)
assert not missing, f"no licence text of their own: {sorted(missing)}"
texts = []
for h in sorted(hits):
    texts += [os.path.join(h, n) for n in sorted(os.listdir(h))] if os.path.isdir(h) else [h]
    texts += [x for n in ("LICENCE.md", "NOTICE") for x in [os.path.join(os.path.dirname(h), n)] if os.path.exists(x) and x not in texts]
if any(f.startswith(torch + "/") for f in files):   # the optimized kernels compile PyTorch headers
    found = glob.glob(os.path.join(torch, "lib/python3*/site-packages/torch-*.dist-info/**/LICENSE"), recursive=True)
    assert found, "no PyTorch licence text in the build environment"
    texts.append(min(found, key=len))
texts.append(next(p for p in (os.path.join(ndk, "toolchains/llvm/prebuilt/linux-x86_64/NOTICE"), os.path.join(ndk, "NOTICE")) if os.path.exists(p)))   # static libc++
with open(os.path.join(out, "THIRD_PARTY_LICENSES.txt"), "w") as o:
    seen = {}
    for t in texts:
        body = open(t, errors="replace").read().strip()
        if t.endswith(".cpp"):
            body = body[:body.index("*/") + 2]
            assert "Permission is hereby granted" in body, f"{t}: no licence text in its first comment"
        name = next((t[len(b) + 1:] for b in (root, build) if t.startswith(b + "/")), "android-ndk/" + os.path.basename(t))
        o.write("=" * 78 + f"\n{name}\n" + "=" * 78 + "\n" + (f"(the same text as {seen[body]})" if body in seen else body) + "\n\n")
        seen.setdefault(body, name)
eigen = os.path.join(root, "kernels/optimized/third-party/eigen")
rev = subprocess.check_output(["git", "-C", eigen, "rev-parse", "HEAD"], text=True).strip()
open(os.path.join(out, "NOTICE.txt"), "w").write(f"""The licence texts are in THIRD_PARTY_LICENSES.txt.

ExecuTorch v1.5.1: https://github.com/pytorch/executorch/tree/3b60683923245cf472b7323426920e15623ba361

Eigen is under the Mozilla Public License 2.0. Its source, unmodified, is at
https://gitlab.com/libeigen/eigen/-/tree/{rev}

KleidiAI: Copyright Arm Limited and/or its affiliates.

ExecuTorch's examples/models/llama directory carries the Llama 2 license: Llama 2 is licensed under the LLAMA 2
Community License, Copyright (c) Meta Platforms, Inc. All Rights Reserved. No model weights are in this archive.
""")
text = open(info).read().replace(build, "$BUILD_ROOT").replace(os.path.dirname(ndk), "$NDK_ROOT")
open(os.path.join(out, "BUILD_INFO.json"), "w").write(text)
print(len(texts), "licence texts")
PY
chmod 644 "$P"/*.json "$P"/*.txt
(cd "$P" && sha256sum BUILD_INFO.json NOTICE.txt THIRD_PARTY_LICENSES.txt "${RUNNERS[@]}" > SHA256SUMS && chmod 644 SHA256SUMS)
for f in "$P"/*; do
  rc=0; LC_ALL=C grep -a -q -E '/home/|/Users/' "$f" || rc=$?
  [ $rc = 1 ] || { echo "$f holds a home directory path, or could not be read" >&2; exit 1; }
done
mkdir -p "$OUT"
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -C "$S" -czf "$OUT/$N.tar.gz" "$N"
(cd "$OUT" && sha256sum "$N.tar.gz" | tee "$N.tar.gz.sha256")
