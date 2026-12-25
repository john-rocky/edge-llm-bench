#!/usr/bin/env bash
# Fetch the OFFICIAL llama.cpp Android binary at the same tag the Apple arm pins.
#
# b11721 (environment.lock.json -> arms."llama.cpp".tag, since 2026-10-19; b8999
# before) ships llama-<tag>-bin-android-arm64.tar.gz in its GitHub release — an
# official artifact (fairness rule: prefer the official runtime SDK), so no NDK
# build. That build is CPU-only (no OpenCL/Vulkan): the `llama.cpp` arm. Its
# llama-cli / llama-bench / llama-server (the text tasks' two passes,
# android/bench/llama_two_pass.sh) are 7 KB launchers (from b10903 on; b11721's are
# byte-identical to b10903's): the pin also records the libs they load
# (so_files: their DT_NEEDED closure in the tar + the CPU backend variants ggml
# picks from at run time), which the witness checks beside the tools on the
# device (run_cell.observed_engine).
#
# LLAMA_FLAVOR=snapdragon fetches the release's Snapdragon asset instead,
# llama-<tag>-bin-android-arm64-snapdragon.tar.gz: the same tools with the
# Hexagon (HTP) and Adreno OpenCL backends, laid out as bin/ (7 KB launchers)
# + lib/ (the engine). It unpacks to android/bin/llama-<tag>-snapdragon and is
# registered in android/engine-pins.json as <tag>-snapdragon, with the shared
# libs the witness checks on the device (so_files) — a side build for the
# llama.cpp-npu / llama.cpp-gpu arms (cells engine-build=<tag>-snapdragon;
# docs/dashboard-cells-v1.md "NPU and Android GPU rows"). Its pin also says what the
# release's own start script passes (script_settings: threads, GGML_HEXAGON_OPPOLL), read from
# scripts/snapdragon/run.py at the tag, which the asset does not hold; a build without it is not
# launched on the GPU or the NPU (run_cell.script_settings). The lock's pin does
# not move. An already-unpacked dir is not fetched again: the script then only
# hashes it and writes its pin when that differs. A release that brings Qualcomm's own kernels for the Adreno GPU
# (lib/libadreno-opencl-kernels.so, from b13400 on) gets that file into its pin too: without it the engine
# takes its built-in kernels, and its usual log does not say so.
#
# Env:
#   LLAMA_TAG     release tag (default: b13368 — keep in lockstep with the Apple arm)
#   LLAMA_FLAVOR  empty (the CPU-only asset) or snapdragon
#   LLAMA_SHA256  the asset's SHA-256, when it is known (./bench release-watch --json): another file is not unpacked
#   LLAMA_STALL_S a download that stands still this long is cut and tried again, three times (default: 60)
#   BENCH_BIN_ROOT   where engine binaries live (default: <repo>/android/bin)
#   LLAMA_PINS_FILE  the registry the pin is written to (default: <repo>/android/engine-pins.json);
#                    e.g. another harness's BENCH_EXTRA_PINS registry, so a label that is not on
#                    main never touches this repo's
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BIN_ROOT="${BENCH_BIN_ROOT:-$REPO_ROOT/android/bin}"
PINS_FILE="${LLAMA_PINS_FILE:-$REPO_ROOT/android/engine-pins.json}"
TAG="${LLAMA_TAG:-b13368}"
FLAVOR="${LLAMA_FLAVOR:-}"
case "$FLAVOR" in
  "")
    OUT="$BIN_ROOT/llama-$TAG"
    TAR="llama-$TAG-bin-android-arm64.tar.gz"
    PIN="$TAG"
    TOOLS="$OUT"
    ;;
  snapdragon)
    OUT="$BIN_ROOT/llama-$TAG-snapdragon"
    TAR="llama-$TAG-bin-android-arm64-snapdragon.tar.gz"
    PIN="$TAG-snapdragon"
    TOOLS="$OUT/bin"
    ;;
  *)
    echo "ERROR: LLAMA_FLAVOR=$FLAVOR (want empty or snapdragon)" >&2; exit 1 ;;
esac
URL="https://github.com/ggml-org/llama.cpp/releases/download/$TAG/$TAR"

mkdir -p "$OUT"
if [[ ! -x "$TOOLS/llama-bench" || ! -x "$TOOLS/llama-server" ]]; then
  command -v curl >/dev/null || {
    echo "ERROR: curl is not installed: install its package curl (Ubuntu, Debian: sudo apt install curl), then run the command again" >&2; exit 1; }
  echo "== fetching $URL"
  curl -fL --retry 3 --connect-timeout 30 --speed-limit 1000 --speed-time "${LLAMA_STALL_S:-60}" -o "$OUT/$TAR" "$URL"
  if [[ -n "${LLAMA_SHA256:-}" ]] && ! echo "$LLAMA_SHA256  $OUT/$TAR" | shasum -a 256 -c - >/dev/null 2>&1; then
    rm -f "${OUT:?}/${TAR:?}"
    echo "ERROR: $TAR: its SHA-256 is not $LLAMA_SHA256" >&2; exit 1
  fi
  tar -xzf "$OUT/$TAR" -C "$OUT" --strip-components=1
  rm -f "$OUT/$TAR"
fi
MISSING=
for tool in llama-bench llama-cli llama-server; do [[ -x "$TOOLS/$tool" ]] || MISSING="$MISSING $tool"; done
[[ -z "$MISSING" ]] || { echo "ERROR: $TAR holds no$MISSING — inspect $OUT" >&2; exit 1; }

if [[ -z "$FLAVOR" ]]; then
  (cd "$OUT" && shasum -a 256 llama-bench llama-cli llama-server | tee SHA256SUMS)
else
  # the witness libs (run_cell.observed_engine): the backends, the CPU backend, the
  # llama core and the tools' implementations, and the GPU's kernel library where there is one
  KERNELS=lib/libadreno-opencl-kernels.so
  if [[ ! -f "$OUT/$KERNELS" ]]; then
    echo "note: $TAR has no $KERNELS (Qualcomm's kernels for the Adreno GPU, in llama.cpp's releases from b13400 on): a GPU row reads the prompt with the built-in kernels"
    KERNELS=
  fi
  (cd "$OUT" && shasum -a 256 bin/llama-bench bin/llama-cli bin/llama-server lib/libggml-hexagon.so \
     lib/libggml-htp-v81.so lib/libggml-opencl.so lib/libggml-cpu.so lib/libllama.so \
     lib/libllama-cli-impl.so lib/libllama-server-impl.so lib/libllama-bench-impl.so $KERNELS | tee SHA256SUMS)
  curl -fsSL --retry 3 --connect-timeout 30 --max-time 60 -o "$OUT/run.py" \
    "https://raw.githubusercontent.com/ggml-org/llama.cpp/$TAG/scripts/snapdragon/run.py" || rm -f "$OUT/run.py"
fi

python3 - "$PINS_FILE" "$TAG" "$OUT" "$TAR" "$PIN" "$TOOLS" "$FLAVOR" <<'PY'
import json, os, re, sys, hashlib, struct
pins_path, tag, out, tar, pin, tools, flavor = sys.argv[1:8]
pins = json.load(open(pins_path)) if os.path.exists(pins_path) else {}
def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()
def script_settings(p):
    # what the release's scripts/snapdragon/run.py passes on every run; None when it is not there or says it in another form
    if not os.path.isfile(p):
        return None
    text = open(p, encoding="utf-8", errors="replace").read()
    threads = re.findall(r'cmd_args \+= \["-t", "(\d+)"\]', text)
    poll = re.findall(r'"--hex-oppoll", default=(?:None|"(\d+)")', text)
    if len(threads) != 1 or len(poll) != 1 or 'set_env("GGML_HEXAGON_OPPOLL", args.hex_oppoll)' not in text:
        return None
    return {"threads": int(threads[0]), "GGML_HEXAGON_OPPOLL": poll[0] or None}
def dt_needed(p):
    # the DT_NEEDED names of an ELF64 little-endian file (PT_DYNAMIC, its string table
    # mapped through the PT_LOAD segments)
    data = open(p, "rb").read()
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return []
    phoff, = struct.unpack_from("<Q", data, 0x20)
    phentsize, phnum = struct.unpack_from("<HH", data, 0x36)
    loads, dyn = [], None
    for i in range(phnum):
        p_type, _, off, vaddr, _, filesz, _, _ = struct.unpack_from("<IIQQQQQQ", data, phoff + i * phentsize)
        if p_type == 1:
            loads.append((vaddr, off, filesz))
        elif p_type == 2:
            dyn = (off, filesz)
    if not dyn:
        return []
    needed, strtab = [], None
    for at in range(dyn[0], dyn[0] + dyn[1], 16):
        d_tag, val = struct.unpack_from("<qQ", data, at)
        if d_tag == 0:
            break
        if d_tag == 1:
            needed.append(val)
        elif d_tag == 5:
            strtab = val
    base = next(strtab - va + off for va, off, size in loads if va <= strtab < va + size)
    return [data[base + n:data.index(b"\0", base + n)].decode() for n in needed]
entry = {
    "artifact": tar,
    "llama_bench_sha256": sha(os.path.join(tools, "llama-bench")),
    "llama_cli_sha256": sha(os.path.join(tools, "llama-cli")),
    "llama_server_sha256": sha(os.path.join(tools, "llama-server")),
}
if flavor == "snapdragon":
    settings = script_settings(os.path.join(out, "run.py")) or pins.get("llama.cpp", {}).get(pin, {}).get("script_settings")
    if settings:
        entry["script_settings"] = settings
    else:
        print(f"NOTE: {pin} is not launched on the GPU or the NPU before its pin has script_settings: scripts/snapdragon/run.py "
              f"at {tag} was not read")
    libs = ["libggml-hexagon.so", "libggml-htp-v81.so", "libggml-opencl.so", "libggml-cpu.so",
            "libllama.so", "libllama-cli-impl.so", "libllama-server-impl.so", "libllama-bench-impl.so"]
    if os.path.isfile(os.path.join(out, "lib", "libadreno-opencl-kernels.so")):
        libs.append("libadreno-opencl-kernels.so")
    entry["so_files"] = {name: sha(os.path.join(out, "lib", name)) for name in libs}
else:
    # the libs the tools load from the flat dir: their DT_NEEDED closure inside the tar
    # (system libs are not in it) and every CPU backend variant (ggml dlopens the best one)
    libs, todo = [], ["llama-cli", "llama-bench", "llama-server"]
    while todo:
        for name in dt_needed(os.path.join(out, todo.pop(0))):
            if name not in libs and os.path.isfile(os.path.join(out, name)):
                libs.append(name)
                todo.append(name)
    libs += [f for f in os.listdir(out) if f.startswith("libggml-cpu") and f.endswith(".so")]
    entry["so_files"] = {name: sha(os.path.join(out, name)) for name in sorted(libs)}
    with open(os.path.join(out, "SHA256SUMS"), "a") as fh:
        for name, digest in entry["so_files"].items():
            fh.write(f"{digest}  {name}\n")
            print(f"{digest}  {name}")
if pins.get("llama.cpp", {}).get(pin) == entry:
    print(f"pins unchanged: {pins_path} has this llama.cpp {pin}")
else:
    pins.setdefault("llama.cpp", {})[pin] = entry
    with open(pins_path, "w") as fh:
        fh.write(json.dumps(pins, indent=2) + "\n")
    print(f"pins updated: {pins_path} (llama.cpp {pin})")
PY

echo "== done: $OUT"
