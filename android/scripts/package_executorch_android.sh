#!/usr/bin/env bash
# Pack the ExecuTorch Android runners that build_executorch_llama_main.sh left in a build root into a release archive:
# the runners, BUILD_INFO.json, SHA256SUMS and the licence texts. Never publishes.
#
#   android/scripts/package_executorch_android.sh <build root>
#
# <build root> holds src/executorch (the tag's tree, built) and bin/executorch-v1.5.1 (BENCH_BIN_ROOT=<build root>/bin).
# Keep it at a path without a user name, such as /var/tmp/et-v1.5.1: the sources' __FILE__ strings end up in the runners,
# and this script stops when a runner holds a home directory path.
# The licence texts are those above every source or header the compiler read (the .d files of cmake-out-android).
set -euo pipefail
R=$(cd "${1:?build root}" && pwd -P); SRC=$R/src/executorch; N=executorch-v1.5.1-android-arm64-xnnpack; P=$R/pkg/$N
rm -rf "$R/pkg"; mkdir -p "$P"
cp "$R"/bin/executorch-v1.5.1/{llama_main,gemma4_e2e_runner,et_native_bench} "$P/"
sed -E 's#/home/[^/"]+/android/ndk#$NDK_ROOT#g; s#'"$R"'#$BUILD_ROOT#g' "$R/bin/executorch-v1.5.1/BUILD_INFO.json" > "$P/BUILD_INFO.json"
python3 - "$SRC" "$P/THIRD_PARTY_LICENSES.txt" "$R" <<'PY'
import os, sys
root, out, build = os.path.realpath(sys.argv[1]), sys.argv[2], sys.argv[3]
files, names = set(), ("LICENSE", "LICENSE.txt", "LICENSE.md", "LICENSE.MIT", "COPYING", "LICENCE", "LICENSES")
for d, _, fs in os.walk(os.path.join(root, "cmake-out-android")):
    for f in fs:
        if f.endswith(".d"):
            t = open(os.path.join(d, f), errors="replace").read().replace("\\\n", " ")
            files.update(os.path.realpath(x) for x in t.split()[1:] if x.startswith("/"))
hits, none = set(), set()
for f in files:
    if f.startswith("/usr/") or "/ndk/" in f: continue
    p = os.path.dirname(f); hit = None
    while p.startswith(build) and not hit:
        hit = next((os.path.join(p, n) for n in names if os.path.exists(os.path.join(p, n))), None)
        p = os.path.dirname(p)
    (hits if hit else none).add(hit or os.path.dirname(f))
texts = []
if any("site-packages/torch/" in f for f in files):   # the optimized kernels compile PyTorch headers
    import glob
    texts += sorted(glob.glob(build + "/venv/lib/python3*/site-packages/torch-*.dist-info/**/LICENSE*", recursive=True))[:1]
for h in sorted(hits):
    if os.path.isdir(h): texts += [os.path.join(h, n) for n in sorted(os.listdir(h))]
    else:
        texts.append(h)
        full = os.path.join(os.path.dirname(h), "LICENCE.md")   # PCRE2's COPYING only points to it
        if os.path.basename(h) == "COPYING": texts += [x for x in (full, full[:-3]) if os.path.exists(x)][:1]
with open(out, "w") as o:
    seen = set()
    for t in texts:
        body = open(t, errors="replace").read().strip()
        rel = t.replace(root + "/", "").replace(build + "/", "")
        o.write("=" * 78 + "\n" + rel + "\n" + "=" * 78 + "\n")
        o.write("(same text as above)\n\n" if body in seen else body + "\n\n"); seen.add(body)
print(len(texts), "licence texts; compiled files under no licence file:", sorted(none)[:12])
PY
(cd "$P" && sha256sum BUILD_INFO.json THIRD_PARTY_LICENSES.txt et_native_bench gemma4_e2e_runner llama_main > SHA256SUMS)
if LC_ALL=C grep -a -l -E '/home/|/Users/' "$P"/*; then echo "a home directory path is in the files above" >&2; exit 1; fi
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -C "$R/pkg" -czf "$R/pkg/$N.tar.gz" "$N"
(cd "$R/pkg" && sha256sum "$N.tar.gz" | tee "$N.tar.gz.sha256"); ls -l "$P"
