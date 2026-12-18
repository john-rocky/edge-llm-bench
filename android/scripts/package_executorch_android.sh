#!/usr/bin/env bash
# Package three XNNPACK runners, build metadata, checksums and notices. Linux (GNU tar). Never publishes.
#
#   ET_RUNNERS="llama_main gemma4_e2e_runner et_native_bench" BENCH_BIN_ROOT=<build root>/bin ET_SRC=<build root>/src/executorch \
#     android/scripts/build_executorch_llama_main.sh
#   android/scripts/package_executorch_android.sh <build root> <ndk directory>      # writes <build root>/pkg-executorch-v1.5.1/
#
# Use a neutral build root such as /var/tmp/et-v1.5.1 (__FILE__ paths end up in the runners) and build from a checkout
# of this repository at <build root>/bench.
set -euo pipefail
umask 022
export GIT_OPTIONAL_LOCKS=0
TAG=v1.5.1 COMMIT=3b60683923245cf472b7323426920e15623ba361
R=$(cd "${1:?build root}" && pwd -P); NDK=$(cd "${2:?ndk directory}" && pwd -P)
PINS=$(cd "$(dirname "$0")/.." && pwd -P)/engine-pins.json
N=executorch-$TAG-android-arm64-xnnpack; OUT=$R/pkg-executorch-$TAG
RUNNERS=(llama_main gemma4_e2e_runner et_native_bench)
(cd "$R/bin/executorch-$TAG" && sha256sum --strict --quiet -c SHA256SUMS)
S=$(mktemp -d "$R/pack.XXXXXX"); trap 'rm -rf "$S"' EXIT; P=$S/$N; install -d -m 755 "$P"
python3 -I - "$R" "$NDK" "$P" "$PINS" "$TAG" "$COMMIT" "${RUNNERS[@]}" <<'PY'
import hashlib, io, json, re, subprocess, sys, zipfile
from functools import cache
from pathlib import Path

build, ndk, out, registry = map(Path, sys.argv[1:5])
tag, commit, *runners = sys.argv[5:]
root, bench, binaries = build/"src/executorch", build/"bench", build/f"bin/executorch-{tag}"
made = root/"cmake-out-android"

def require(ok, message):
    if not ok:
        raise SystemExit(message)

pin = json.loads(registry.read_text())["executorch"][tag]
info = json.loads((binaries/"BUILD_INFO.json").read_text())
require(pin["commit"] == commit and pin["requested_tag"] == pin["observed"] == tag
        and info["engine"] == "executorch" and info["backend"] == "xnnpack" and info["requested_tag"] == tag
        and set(info["runners"]) == set(runners), "Wrong release or runner set")
for n in runners:
    p, r, key = binaries/n, info["runners"][n], n + "_sha256"
    require(p.is_file() and not p.is_symlink(), f"{p}: expected a regular file")
    data = p.read_bytes()
    require(hashlib.sha256(data).hexdigest() == pin[key] == r[key] and len(data) == r["size_bytes"]
            and r["commit"] == commit and r["requested_tag"] == r["observed"] == tag
            and r["engine"] == "executorch" and r["binary"] == n and r["backend"] == "xnnpack"
            and r["configured"]["EXECUTORCH_BUILD_VULKAN"] == "OFF", f"{n}: pin or metadata mismatch")
    (out/n).write_bytes(data)
    (out/n).chmod(0o755)

def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).rstrip()

def clean(repo, rev=None):
    require(git(repo, "rev-parse", "--show-toplevel") == str(repo), f"Wrong checkout: {repo}")
    head = git(repo, "rev-parse", "HEAD")
    changes = git(repo, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
    require(not changes, f"{repo} has local changes:\n{changes}")
    require(rev is None or head == rev, f"{repo}: expected {rev}, got {head}")

clean(bench)
clean(root, commit)
clean(made/"examples/models/gemma4_e2e_runner/_deps/stb-src", "f0569113c93ad095470c54bf34a17b36646bbbb5")
# Status checks all initialized submodules. Also require the build's gitlinks to be populated.
eigen = "kernels/optimized/third-party/eigen"
mods = git(root, "submodule", "status", "--recursive", "extension/llm/tokenizers", eigen,
           "backends/xnnpack/third-party", "third-party/flatbuffers", "third-party/flatcc",
           "third-party/gflags", "third-party/json", "third-party/pocketfft")
mods += "\n" + git(root, "submodule", "status", "third-party/ao")
require(all(line.startswith(" ") for line in mods.splitlines()), f"Missing or mismatched submodule:\n{mods}")
rev = git(root, "rev-parse", "HEAD:" + eigen)

# XNNPACK's DownloadKleidiAI.cmake pins the archive inside the ignored CMake tree.
kleidi = made/"kleidiai-source"
archive = (made/"kleidiai-download/kleidiai-prefix/src/kleidiai-b87ef9c94f45f11c81a6b1fdaed1b2b45ea58c0c.zip").read_bytes()
require(hashlib.sha256(archive).hexdigest() ==
        "b147799b94c51f5e57492930bfd9e5294fb7ffe44fee1dbcd3f8048adeedd5e3", "Wrong KleidiAI archive")
with zipfile.ZipFile(io.BytesIO(archive)) as z:
    entries = {kleidi/n.partition("/")[2]: n for n in z.namelist()}
    require(entries.keys() == {kleidi, *kleidi.rglob("*")} and all(
        not p.is_symlink() and (p.is_dir() if n.endswith("/") else p.is_file() and p.read_bytes() == z.read(n))
        for p, n in entries.items()), "Modified KleidiAI source")

# link.d lists binary objects. Compiler depfiles include extensionless headers too.
deps = [d for d in made.rglob("*.d") if d.name != "link.d"]
require(len(deps) > 500, f"Only {len(deps)} compiler dependency files: incomplete build")
paths = set()
for d in deps:
    rule = d.read_text().replace("\\\n", " ").partition(":")[2]
    paths.update(rule.replace("\\ ", "\0").split())
files = {(made/p.replace("\0", " ")).resolve(strict=True) for p in paths}
compiled = sorted(f.relative_to(bench) for f in files if bench in f.parents)
require({"stb_impl.c", "et_native_bench.cpp"} <= {p.name for p in compiled}, "Missing compiled bench inputs")
for f in compiled:
    require((bench/f).read_bytes() == subprocess.check_output(["git", "-C", bench, "show", f"HEAD:{f}"]),
            f"{f} differs from the committed bench source")

names = "LICENSE LICENSE.txt LICENSE.md LICENSE.MIT COPYING COPYING.txt LICENCE LICENSES".split()
tokens = root/"extension/llm/tokenizers/third-party"
llama = tokens/"llama.cpp-unicode/src/unicode.cpp"
@cache
def licence(folder):
    if folder == build:
        return None
    if folder == llama.parent.parent:
        return llama
    for name in names:
        if (folder/name).exists():
            return folder/name
    if folder.parent.name not in ("third-party", "third_party", "_deps"):
        return licence(folder.parent)

def heading(p):
    return str(p.relative_to(root if root in p.parents else build))

def normalized(s):
    return " ".join(re.sub(r"(?m)^[ \t/*]+", "", s).strip(" \n-* /").split())

fp16 = root/"backends/xnnpack/third-party/FP16/LICENSE"
hits, comments, notices = {fp16}, {}, {}
torch = {f for f in files if f.is_relative_to(build/"venv") and "/site-packages/torch/" in str(f)}
if torch:
    hits.add(next((build/"venv").glob("lib/python3*/site-packages/torch-*.dist-info/licenses/LICENSE")))
# Match block comments and runs of // lines anywhere, skipping quoted strings.
comment = re.compile(r'"(?:\\.|[^"\\\n])*"|(/\*[\s\S]*?\*/|//[^\n]*(?:\n[ \t]*//[^\n]*)*)')
terms = re.compile(r"permission (?:to (?:use|copy|modify|distribute)|(?:is )?(?:hereby )?granted)|"
                   r"redistribution (?:and use|is permitted)|unicode.*(?:terms of use|licen[sc]e|permission)|terms_of_use\.html", re.I)
for f in sorted(files - torch):
    if ndk in f.parents or Path("/usr") in f.parents:
        continue
    require(build in f.parents, f"Unexpected dependency: {f}")
    hit = licence(f.parent)
    if not hit and made in f.parents:
        hit = licence(root/f.parent.relative_to(made))
    require(hit, f"No licence of its own for {f}")
    hits.add(hit)
    for c in filter(None, comment.findall(f.read_text(errors="replace"))):
        key = normalized(c)
        if terms.search(key) or ("Licensed under the Apache License" in key and hit.parent == tokens.parent):
            # Compare the terms without generator banners or introductory notes before an MIT licence.
            key = re.sub(r"^clang-format off .*?(?=Copyright)|^.*?(?=MIT License Copyright)", "", key)
            comments.setdefault(f, []).append(c)
            notices.setdefault(key, (heading(f), c))

for path, marker in [("extension/llm/sampler/sampler.cpp", "Permission is hereby granted"),
                     ("re2/util/utf.h", "Lucent Technologies"),
                     ("XNNPACK/src/qs8-vprelu/gen/*.c", "2024 Intel Corporation"),
                     ("third-party/pocketfft/pocketfft_hdronly.h", "2010-2024"),
                     ("llama.cpp-unicode/src/unicode.cpp", "Permission is hereby granted")]:
    require(any(f.match(path) and marker in c for f in comments for c in comments[f]), f"Missing licence: {path}")

texts = {}
for h in sorted(hits):
    for p in (sorted(h.iterdir()) if h.is_dir() else [h]) + [h.parent/"LICENCE.md", h.parent/"NOTICE"]:
        if p.is_file():
            texts[heading(p)] = comments[p][0] if p == llama else p.read_text().strip()
require("Permission is hereby granted" in texts[heading(fp16)], "Missing FP16 licence")
texts["android-ndk/NOTICE"] = (ndk/"toolchains/llvm/prebuilt/linux-x86_64/NOTICE").read_text().strip()
platform = (ndk/"NOTICE").read_text().strip()
table = (tokens/"pcre2/maint/Unicode.tables/CaseFolding.txt").read_text()
header = re.search(r"(?ms)^# CaseFolding-.*?^# .*?terms_of_use\.html", table)
unicode = re.search(r"(?ms)^UNICODE LICENSE V3$.*?^authorization of the copyright holder\.", platform)
require(header and "©" in header[0] and unicode and "Permission is hereby granted" in unicode[0],
        "Missing Unicode data terms")
texts["Unicode data for RE2 and PCRE2"] = header[0] + "\n\n" + unicode[0]
texts["android-ndk/NOTICE (platform)"] = platform

# Longest first so a shorter copy of the same notice (e.g. RE2 rune.cc) is already covered.
included = normalized("\n".join(texts.values()))
for key in sorted(notices, key=len, reverse=True):
    if key not in included:
        name, body = notices[key]
        texts[name] = (texts.get(name, "") + "\n\n" + body).strip()
        included += "\n" + key

with (out/"THIRD_PARTY_LICENSES.txt").open("w") as o:
    seen = {}
    for name, body in texts.items():
        require(body, f"Empty licence: {name}")
        o.write("=" * 78 + f"\n{name}\n" + "=" * 78 + "\n" + (f"(the same text as {seen[body]})" if body in seen else body) + "\n\n")
        seen.setdefault(body, name)
(out/"NOTICE.txt").write_text(f"""The licence texts are in THIRD_PARTY_LICENSES.txt.

ExecuTorch {tag}: https://github.com/pytorch/executorch/tree/{commit}

Eigen is under the Mozilla Public License 2.0. Its source, unmodified, is at
https://gitlab.com/libeigen/eigen/-/tree/{rev}

KleidiAI: Copyright Arm Limited and/or its affiliates.

ExecuTorch's examples/models/llama directory carries the Llama 2 license: Llama 2 is licensed under the LLAMA 2
Community License, Copyright (c) Meta Platforms, Inc. All Rights Reserved. No model weights are in this archive.
""")
metadata = json.dumps(info, indent=2, ensure_ascii=False)
(out/"BUILD_INFO.json").write_text(metadata.replace(str(build), "$BUILD_ROOT").replace(str(ndk), f"$NDK_ROOT/{ndk.name}"))
for f in out.iterdir():
    require(not re.search(rb"/(home|users|root|mnt/[a-z]|volumes)/|[a-z]:\\+users\b", f.read_bytes(), re.I),
            f"{f.name} holds a home directory path")
print(len(texts), "licence texts")
PY
chmod 644 "$P"/*.json "$P"/*.txt
(cd "$P" && sha256sum BUILD_INFO.json NOTICE.txt THIRD_PARTY_LICENSES.txt "${RUNNERS[@]}" > SHA256SUMS && chmod 644 SHA256SUMS)
mkdir -p "$OUT"
unset TAR_OPTIONS GZIP
LC_ALL=C tar --format=gnu --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -C "$S" -cf - "$N" |
  gzip -n -6 > "$OUT/$N.tar.gz"
(cd "$OUT" && sha256sum "$N.tar.gz" | tee "$N.tar.gz.sha256")
