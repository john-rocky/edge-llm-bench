#!/usr/bin/env bash
# Build ExecuTorch's runners for android arm64-v8a at a pinned tag: llama_main
# (examples/models/llama, Qwen 3) and gemma4_e2e_runner (examples/models/gemma4, Gemma 4), and on
# request (ET_RUNNERS) et_native_bench, our forced-count benchmark over the same tag's runner
# components (scripts/executorch/native_bench/: task native-benchmark-<P>x<D>, Qwen 3 exports).
#
# ExecuTorch releases ship no Android runner binary (v1.5.1 GitHub release assets:
# PyTorch.ExecuTorch.1.5.1.pack and PyTorch.ExecuTorch.pdsc only, read 2026-10-07), so the
# Android arm is a per-release source build that follows the tag's own recipe:
# examples/models/llama/README.md "Step 4: Run benchmark on Android phone" = two CMake
# stages (ExecuTorch built and installed into cmake-out-android, then examples/models/llama
# built against that install). The flags below are that README's; ET_BACKEND=vulkan adds
# EXECUTORCH_BUILD_VULKAN=ON and builds into its own directory.
#
# gemma4_e2e_runner is a third stage against the same install: the tag's
# examples/models/gemma4/CMakeLists.txt compiles e2e_runner.cpp only and stops at
# "'stb_image_resize.h' file not found", so the runner (e2e_runner.cpp +
# runner/gemma4_runner.cpp, unchanged) is built from scripts/executorch/gemma4_runner/, the
# CMake glue the Mac build uses, with the NDK toolchain. It links the XNNPACK build's
# libraries only (no vulkan_backend), so it is built for ET_BACKEND=xnnpack.
#
# et_native_bench is a fourth stage against the same install: scripts/executorch/native_bench/
# (et_native_bench.cpp + its CMake glue, linking what llama_main links), with the NDK toolchain. et_native_warm = the same build
# under the name the pins have for the source that knows --warmup.
# Like gemma4_e2e_runner it is built for ET_BACKEND=xnnpack.
#
# et_llama_passes and et_gemma4_passes (android/executorch/, on request too) run one prompt several times in one process:
# llama_main's and gemma4_e2e_runner's own main() with a loop. They come out of the same two CMake projects as the maker's
# program beside them (android/executorch/passes.cmake: its sources, options and libraries, our main()), so their stage is
# that program's stage. ET_BACKEND=xnnpack only.
#
# A runner already in the output directory is replaced only by identical bytes or with
# ET_REPLACE=1: the pin registry holds its sha256, and a rebuild that differs would stamp
# every later record 'unknown'. BUILD_INFO.json keeps one entry per runner (runners.<name>)
# and the rebuilds that kept it.
#
# No preset file is passed (the README passes none), so EXECUTORCH_PAL_DEFAULT stays posix
# and ET_LOG lines (backend registration, threadpool size, Stats report) go to stderr. The
# android-arm64-v8a preset would set the android PAL, which sends them to logcat instead.
#
# Prerequisites (owner machine, one-time):
#   - an ExecuTorch checkout at the tag with the build's submodules, in a directory named
#     exactly `executorch` (the tag's CMakeLists.txt refuses any other name, pytorch/executorch#6475)
#   - Android NDK r28c (the README's tested NDK; Android Studio SDK manager)
#   - a python whose torch wheel matches the tag's torch_pin.py (kernel codegen imports
#     torchgen and reads its native_functions.yaml) and has pyyaml
#   - vulkan only: a glslc that supports GL_EXT_integer_dot_product (brew install shaderc);
#     the NDK's shader-tools glslc does not
#
# Env:
#   ET_TAG          tag to build (default: v1.6.0)
#   ET_BACKEND      xnnpack | vulkan (default: xnnpack)
#   ET_SRC          checkout dir, basename `executorch`
#                   (default: ~/.cache/apple-silicon-llm-bench/executorch-<tag>/executorch)
#   ANDROID_NDK     NDK path (default: ~/Library/Android/sdk/ndk/28.2.13676358, else the newest there)
#   ET_PYTHON       python for the codegen (default: python3)
#   GLSLC           vulkan only (default: glslc on PATH)
#   ET_JOBS         parallel build jobs (default: 16, as in the README)
#   ET_RUNNERS      runners to build (default: "llama_main gemma4_e2e_runner" for xnnpack,
#                   "llama_main" for vulkan; et_native_bench, et_llama_passes and et_gemma4_passes on
#                   request, xnnpack only)
#   ET_STAGE1_EXTRA extra stage-1 CMake flags, space-separated (recorded in stage1_flags), e.g.
#                   -DKLEIDIAI_SOURCE_DIR=<a KleidiAI source of the same XNNPACK pin>: XNNPACK
#                   otherwise downloads KleidiAI into every new build directory, slowly
#   ET_CFLAGS       flags for every C and C++ file, e.g. -ffile-prefix-map=<build root>=.
#   ET_REPLACE      1 = replace a runner in the output directory whose sha256 differs
#                   (default: keep it and report the rebuild's sha256)
#   BENCH_BIN_ROOT  where engine binaries live (default: <repo>/android/bin)
#
# Output: <BENCH_BIN_ROOT>/executorch-<tag>/ (xnnpack) or executorch-<tag>-vulkan/: the runners,
# SHA256SUMS (every runner in the directory), BUILD_INFO.json (per runner: requested tag,
# observed describe, the flags of its stages, toolchain). The pin registry
# (android/engine-pins.json) is not written here; the witness entry is printed for whoever
# registers it. Beside it executorch-<tag>[-vulkan]-symbols/: the function names of each runner,
# which the runners themselves are linked without (runner_symbols.sh).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TAG="${ET_TAG:-v1.6.0}"
BACKEND="${ET_BACKEND:-xnnpack}"
SRC="${ET_SRC:-$HOME/.cache/apple-silicon-llm-bench/executorch-$TAG/executorch}"
PY="${ET_PYTHON:-python3}"
JOBS="${ET_JOBS:-16}"
BIN_ROOT="${BENCH_BIN_ROOT:-$REPO_ROOT/android/bin}"

case "$BACKEND" in
  xnnpack) BUILD_DIR=cmake-out-android; OUT="$BIN_ROOT/executorch-$TAG"
           RUNNERS="${ET_RUNNERS:-llama_main gemma4_e2e_runner}" ;;
  vulkan)  BUILD_DIR=cmake-out-android-vulkan; OUT="$BIN_ROOT/executorch-$TAG-vulkan"
           RUNNERS="${ET_RUNNERS:-llama_main}" ;;
  *) echo "ERROR: ET_BACKEND must be xnnpack or vulkan (got '$BACKEND')" >&2; exit 2 ;;
esac
RUNNERS=(${RUNNERS//,/ })
[[ ${#RUNNERS[@]} -gt 0 ]] || { echo "ERROR: ET_RUNNERS is empty" >&2; exit 2; }
for runner in "${RUNNERS[@]}"; do
  case "$runner" in
    llama_main) ;;
    gemma4_e2e_runner)
      [[ "$BACKEND" == xnnpack ]] || {
        echo "ERROR: gemma4_e2e_runner links the XNNPACK build only (scripts/executorch/gemma4_runner)" >&2; exit 2; } ;;
    et_native_bench|et_native_warm)
      [[ "$BACKEND" == xnnpack ]] || {
        echo "ERROR: $runner links the XNNPACK build only (scripts/executorch/native_bench)" >&2; exit 2; } ;;
    et_llama_passes|et_gemma4_passes)
      [[ "$BACKEND" == xnnpack ]] || {
        echo "ERROR: $runner links the XNNPACK build only (android/executorch)" >&2; exit 2; } ;;
    *) echo "ERROR: ET_RUNNERS takes llama_main, gemma4_e2e_runner, et_native_bench, et_native_warm, et_llama_passes and" \
         "et_gemma4_passes (got '$runner')" >&2; exit 2 ;;
  esac
done
wants() { [[ " ${RUNNERS[*]} " == *" $1 "* ]]; }
GLUE="$REPO_ROOT/scripts/executorch/gemma4_runner"
NB_GLUE="$REPO_ROOT/scripts/executorch/native_bench"
PASSES="$REPO_ROOT/android/executorch"

if [[ ! -f "$SRC/CMakeLists.txt" ]]; then
  cat >&2 <<EOF
ERROR: no ExecuTorch checkout at $SRC
  git clone --depth 1 --branch $TAG https://github.com/pytorch/executorch.git "$SRC"
  git -C "$SRC" submodule update --init --depth 1 third-party/flatbuffers third-party/flatcc \\
    third-party/gflags third-party/json third-party/pocketfft third-party/ao \\
    kernels/optimized/third-party/eigen backends/xnnpack/third-party \\
    backends/vulkan/third-party
  git -C "$SRC" submodule update --init --recursive --depth 1 extension/llm/tokenizers
EOF
  exit 1
fi
[[ "$(basename "$SRC")" == "executorch" ]] || {
  echo "ERROR: ET_SRC basename must be 'executorch' (the tag's CMakeLists.txt refuses '$(basename "$SRC")'); clone or link it as .../executorch" >&2; exit 1; }
# A commit can carry other tags beside the release.
OBSERVED="$(git -C "$SRC" describe --tags --exact-match --match "$TAG" 2>/dev/null || git -C "$SRC" describe --tags --always)"
COMMIT="$(git -C "$SRC" rev-parse HEAD)"
echo "== source: $SRC at $OBSERVED ($COMMIT)"
[[ "$OBSERVED" == "$TAG" ]] || echo "WARN: observed $OBSERVED != requested $TAG (recorded as-is in BUILD_INFO.json)"

if [[ -z "${ANDROID_NDK:-}" ]]; then
  if [[ -d "$HOME/Library/Android/sdk/ndk/28.2.13676358" ]]; then
    ANDROID_NDK="$HOME/Library/Android/sdk/ndk/28.2.13676358"
  elif [[ -n "${ANDROID_NDK_HOME:-}" ]]; then
    ANDROID_NDK="$ANDROID_NDK_HOME"
  else
    ANDROID_NDK="$(ls -d "$HOME"/Library/Android/sdk/ndk/* 2>/dev/null | sort -V | tail -1 || true)"
  fi
fi
[[ -n "$ANDROID_NDK" && -f "$ANDROID_NDK/build/cmake/android.toolchain.cmake" ]] || {
  echo "ERROR: no NDK (set ANDROID_NDK; the README tested r28c)" >&2; exit 1; }
export ANDROID_NDK
NDK_REV="$(sed -n 's/^Pkg.Revision *= *//p' "$ANDROID_NDK/source.properties")"
NDK_NAME="$(sed -n 's/^Pkg.ReleaseName *= *//p' "$ANDROID_NDK/source.properties")"
echo "== NDK: $ANDROID_NDK ($NDK_NAME, $NDK_REV)"
[[ "$NDK_NAME" == "r28c" ]] || echo "WARN: NDK $NDK_NAME, the tag's README tested r28c"

TORCH_PIN="$(sed -n 's/^TORCH_VERSION *= *"\(.*\)"/\1/p' "$SRC/torch_pin.py" 2>/dev/null || true)"
TORCH_SEEN="$("$PY" -c 'import torchgen, yaml, importlib.metadata as m; print(m.version("torch"))' 2>/dev/null)" || {
  echo "ERROR: $PY cannot import torchgen and yaml (pip install torch==${TORCH_PIN:-<torch_pin.py>} pyyaml)" >&2; exit 1; }
echo "== codegen python: $PY (torch $TORCH_SEEN; the tag pins ${TORCH_PIN:-?})"
[[ -z "$TORCH_PIN" || "$TORCH_SEEN" == "$TORCH_PIN"* ]] || echo "WARN: torch $TORCH_SEEN != the tag's pin $TORCH_PIN"

STAGE1_EXTRA=()
GLSLC_VERSION=""
if [[ "$BACKEND" == vulkan ]]; then
  GLSLC="${GLSLC:-$(command -v glslc || true)}"
  [[ -n "$GLSLC" && -x "$GLSLC" ]] || { echo "ERROR: no glslc (brew install shaderc, or set GLSLC)" >&2; exit 1; }
  [[ "$GLSLC" != "$ANDROID_NDK"/* ]] || {
    echo "ERROR: $GLSLC is the NDK's glslc, which lacks GL_EXT_integer_dot_product (brew install shaderc)" >&2; exit 1; }
  GLSLC_VERSION="$("$GLSLC" --version | head -1)"
  echo "== glslc: $GLSLC ($GLSLC_VERSION)"
  STAGE1_EXTRA=(-DEXECUTORCH_BUILD_VULKAN=ON "-DGLSLC_PATH=$GLSLC")
fi
if [[ -n "${ET_STAGE1_EXTRA:-}" ]]; then
  STAGE1_EXTRA+=(${ET_STAGE1_EXTRA})
fi

TOOLCHAIN=(-DCMAKE_TOOLCHAIN_FILE="$ANDROID_NDK/build/cmake/android.toolchain.cmake"
           -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-23
           -DCMAKE_INSTALL_PREFIX="$BUILD_DIR" -DCMAKE_BUILD_TYPE=Release)
if [[ -n "${ET_CFLAGS:-}" ]]; then      # the NDK's toolchain file does not read CFLAGS
  TOOLCHAIN+=("-DCMAKE_C_FLAGS=$ET_CFLAGS" "-DCMAKE_CXX_FLAGS=$ET_CFLAGS")
fi
STAGE1=(-DEXECUTORCH_BUILD_EXTENSION_DATA_LOADER=ON -DEXECUTORCH_BUILD_EXTENSION_FLAT_TENSOR=ON
        -DEXECUTORCH_BUILD_EXTENSION_MODULE=ON -DEXECUTORCH_BUILD_EXTENSION_TENSOR=ON
        -DEXECUTORCH_BUILD_EXTENSION_NAMED_DATA_MAP=ON -DEXECUTORCH_BUILD_EXTENSION_LLM=ON
        -DEXECUTORCH_BUILD_EXTENSION_LLM_RUNNER=ON -DEXECUTORCH_ENABLE_LOGGING=1
        -DPYTHON_EXECUTABLE="$PY" -DEXECUTORCH_BUILD_XNNPACK=ON
        -DEXECUTORCH_BUILD_KERNELS_OPTIMIZED=ON -DEXECUTORCH_BUILD_KERNELS_QUANTIZED=ON
        -DEXECUTORCH_BUILD_KERNELS_LLM=ON ${STAGE1_EXTRA[@]+"${STAGE1_EXTRA[@]}"})
STAGE2=(-DPYTHON_EXECUTABLE="$PY" -DEXECUTORCH_BUILD_XNNPACK=ON
        -DEXECUTORCH_BUILD_KERNELS_OPTIMIZED=ON -DEXECUTORCH_BUILD_KERNELS_QUANTIZED=ON
        -DEXECUTORCH_BUILD_KERNELS_LLM=ON -DSUPPORT_REGEX_LOOKAHEAD=ON)
# stage 3 (gemma4_e2e_runner): the glue's own cache entries; it finds gflags and the install
# as examples/models/llama does (<install>/third-party/gflags, CMAKE_FIND_ROOT_PATH)
STAGE3=(-DEXECUTORCH_ROOT="$SRC" -DET_CMAKE_OUT="$SRC/$BUILD_DIR")

STAGE2_PASSES=(-DCMAKE_PROJECT_llama_runner_INCLUDE="$PASSES/passes.cmake")
STAGE3_PASSES=(-DCMAKE_PROJECT_gemma4_e2e_runner_INCLUDE="$PASSES/passes.cmake")

G4_DIR="$BUILD_DIR/examples/models/gemma4_e2e_runner"
NB_DIR="$BUILD_DIR/examples/models/et_native_bench"
# per runner (bash 3.2 has no associative arrays): the built binary, its stage's flags, the recipe
runner_bin() {
  case "$1" in
    llama_main) echo "$SRC/$BUILD_DIR/examples/models/llama/llama_main" ;;
    gemma4_e2e_runner) echo "$SRC/$G4_DIR/gemma4_e2e_runner" ;;
    et_native_bench|et_native_warm) echo "$SRC/$NB_DIR/et_native_bench" ;;
    et_llama_passes) echo "$SRC/$BUILD_DIR/examples/models/llama/et_llama_passes" ;;
    et_gemma4_passes) echo "$SRC/$G4_DIR/et_gemma4_passes" ;;
  esac
}
runner_flags() {
  case "$1" in
    llama_main) printf '%s\n' "${TOOLCHAIN[@]}" "${STAGE2[@]}" ;;
    et_llama_passes) printf '%s\n' "${TOOLCHAIN[@]}" "${STAGE2[@]}" "${STAGE2_PASSES[@]}" ;;
    et_gemma4_passes) printf '%s\n' "${TOOLCHAIN[@]}" "${STAGE3[@]}" "${STAGE3_PASSES[@]}" ;;
    gemma4_e2e_runner|et_native_bench|et_native_warm) printf '%s\n' "${TOOLCHAIN[@]}" "${STAGE3[@]}" ;;
  esac
}
runner_recipe() {
  case "$1" in
    llama_main) echo "examples/models/llama/README.md Step 4 (two CMake stages)" ;;
    gemma4_e2e_runner)
      echo "README Step 4 stage 1, then scripts/executorch/gemma4_runner/CMakeLists.txt (sha256" \
           "$(shasum -a 256 "$GLUE/CMakeLists.txt" | cut -d' ' -f1)) over the tag's examples/models/gemma4" \
           "e2e_runner.cpp + runner/gemma4_runner.cpp, unchanged; stb" \
           "$(sed -n 's/^ *GIT_TAG *//p' "$GLUE/CMakeLists.txt")" ;;
    et_native_bench|et_native_warm)
      echo "README Step 4 stage 1, then scripts/executorch/native_bench/CMakeLists.txt (sha256" \
           "$(shasum -a 256 "$NB_GLUE/CMakeLists.txt" | cut -d' ' -f1)) over et_native_bench.cpp (sha256" \
           "$(shasum -a 256 "$NB_GLUE/et_native_bench.cpp" | cut -d' ' -f1)): the tag's runner components, unchanged" ;;
    et_llama_passes|et_gemma4_passes)
      echo "README Step 4, the stage of $([[ $1 == et_llama_passes ]] && echo llama_main || echo gemma4_e2e_runner) with" \
           "android/executorch/passes.cmake (sha256 $(shasum -a 256 "$PASSES/passes.cmake" | cut -d' ' -f1)):" \
           "$1.cpp ($(shasum -a 256 "$PASSES/$1.cpp" | cut -d' ' -f1)) and passes.h" \
           "($(shasum -a 256 "$PASSES/passes.h" | cut -d' ' -f1)) in place of its main(), the tag's sources unchanged" ;;
  esac
}

cd "$SRC"
echo "== stage 1: ExecuTorch -> $SRC/$BUILD_DIR (install)"
cmake "${TOOLCHAIN[@]}" "${STAGE1[@]}" -B"$BUILD_DIR" .
cmake --build "$BUILD_DIR" -j"$JOBS" --target install --config Release
if wants llama_main || wants et_llama_passes; then
  echo "== stage 2: examples/models/llama -> $SRC/$BUILD_DIR/examples/models/llama"
  include=(-UCMAKE_PROJECT_llama_runner_INCLUDE)
  if wants et_llama_passes && [[ ${ET_PACKAGE:-} != 1 ]]; then include=("${STAGE2_PASSES[@]}"); fi
  cmake "${TOOLCHAIN[@]}" "${STAGE2[@]}" "${include[@]}" -B"$BUILD_DIR/examples/models/llama" examples/models/llama
  cmake --build "$BUILD_DIR/examples/models/llama" -j"$JOBS" --config Release
fi
if wants gemma4_e2e_runner || wants et_gemma4_passes; then
  echo "== stage 3: scripts/executorch/gemma4_runner (examples/models/gemma4) -> $SRC/$G4_DIR"
  include=(-UCMAKE_PROJECT_gemma4_e2e_runner_INCLUDE)
  if wants et_gemma4_passes && [[ ${ET_PACKAGE:-} != 1 ]]; then include=("${STAGE3_PASSES[@]}"); fi
  cmake "${TOOLCHAIN[@]}" "${STAGE3[@]}" "${include[@]}" -S "$GLUE" -B"$G4_DIR"
  for runner in gemma4_e2e_runner et_gemma4_passes; do
    [[ ${ET_PACKAGE:-} == 1 && $runner == et_gemma4_passes ]] && continue
    wants "$runner" && cmake --build "$G4_DIR" --target "$runner" -j"$JOBS" --config Release
  done
fi
if wants et_native_bench || wants et_native_warm; then
  echo "== stage 4: scripts/executorch/native_bench -> $SRC/$NB_DIR"
  cmake "${TOOLCHAIN[@]}" "${STAGE3[@]}" -S "$NB_GLUE" -B"$NB_DIR"
  cmake --build "$NB_DIR" --target et_native_bench -j"$JOBS" --config Release
fi

# Finish the release's three programs first. Add each pass target to its own
# configured project so a change to one runner's API costs only that target.
if [[ ${ET_PACKAGE:-} == 1 ]]; then
  built=()
  for runner in "${RUNNERS[@]}"; do
    case "$runner" in
      et_llama_passes) dir="$BUILD_DIR/examples/models/llama"; hook="${STAGE2_PASSES[0]}" ;;
      et_gemma4_passes) dir="$G4_DIR"; hook="${STAGE3_PASSES[0]}" ;;
      *) built+=("$runner"); continue ;;
    esac
    if cmake "$hook" "$dir" && cmake --build "$dir" --target "$runner" -j"$JOBS" --config Release; then
      built+=("$runner")
    else
      echo "WARN: omitted $runner after a build failure"
    fi
  done
  RUNNERS=("${built[@]}")
fi

READELF="$(ls "$ANDROID_NDK"/toolchains/llvm/prebuilt/*/bin/llvm-readelf | head -1)"
mkdir -p "$OUT"
for runner in "${RUNNERS[@]}"; do
  BIN="$(runner_bin "$runner")"
  [[ -x "$BIN" ]] || { echo "ERROR: $BIN not built" >&2; exit 1; }
  NEEDED="$("$READELF" -d "$BIN" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p' | sort | tr '\n' ' ')"
  echo "== $runner NEEDED: $NEEDED"
  for lib in $NEEDED; do
    case "$lib" in
      libc.so|libm.so|libdl.so|liblog.so|libandroid.so) ;;
      *) echo "WARN: $lib is not an Android system library: push it beside $runner" ;;
    esac
  done
  # backend registration names compiled in (v1.5.1 logs no registration line on the device)
  for name in XnnpackBackend VulkanBackend; do
    echo "== $name in $runner: $(LC_ALL=C grep -c -a "$name" "$BIN" || true) match(es)"
  done
  if [[ "$BACKEND" == vulkan ]] && ! LC_ALL=C grep -q -a VulkanBackend "$BIN"; then
    echo "ERROR: vulkan build without VulkanBackend in $runner" >&2; exit 1
  fi
  NEW_SHA="$(shasum -a 256 "$BIN" | cut -d' ' -f1)"
  if [[ -f "$OUT/$runner" ]]; then
    OLD_SHA="$(shasum -a 256 "$OUT/$runner" | cut -d' ' -f1)"
  else
    OLD_SHA=""
  fi
  if [[ -z "$OLD_SHA" ]]; then
    ACTION=new
  elif [[ "$OLD_SHA" == "$NEW_SHA" ]]; then
    ACTION=reproduced
  elif [[ "${ET_REPLACE:-0}" == 1 ]]; then
    ACTION=replaced
  else
    ACTION=kept
    echo "WARN: $runner rebuilt as $NEW_SHA, $OUT/$runner is $OLD_SHA: kept (ET_REPLACE=1 replaces it)"
  fi
  if [[ "$ACTION" == new || "$ACTION" == replaced ]]; then
    cp -f "$BIN" "$OUT/$runner"
    chmod +x "$OUT/$runner"
  fi
  echo "== $runner: $ACTION (build $NEW_SHA)"
  file "$OUT/$runner"
  ls -l "$OUT/$runner"
  python3 - "$OUT" "$runner" "$ACTION" "$BIN" "$NEW_SHA" "$OLD_SHA" "$TAG" "$OBSERVED" "$COMMIT" \
    "$BACKEND" "$ANDROID_NDK" "$NDK_NAME" "$NDK_REV" "$PY" "$TORCH_SEEN" "$TORCH_PIN" "$GLSLC_VERSION" \
    "$NEEDED" "$SRC/$BUILD_DIR" "$(runner_recipe "$runner")" \
    "$(printf '%s\n' "${TOOLCHAIN[@]}" "${STAGE1[@]}")" "$(runner_flags "$runner")" <<'PY'
import json, os, platform, subprocess, sys, time
(out, runner, action, built, sha, old_sha, tag, observed, commit, backend, ndk, ndk_name, ndk_rev,
 py, torch_seen, torch_pin, glslc, needed, build_dir, recipe, stage1, stage_flags) = sys.argv[1:23]
def cache(key):  # the value stage 1 configured, as CMakeCache.txt holds it
    for line in open(os.path.join(build_dir, "CMakeCache.txt"), errors="replace"):
        if line.startswith(key + ":"):
            return line.split("=", 1)[1].strip()
    return None
path = os.path.join(out, "BUILD_INFO.json")
old = json.load(open(path)) if os.path.exists(path) else {}
# a directory written before runners.<name> holds one runner's flat entry (2026-10-07: llama_main)
runners = old.get("runners") or ({old["binary"]: old} if old.get("binary") else {})
info = {"engine": "executorch", "backend": backend, "requested_tag": tag, "runners": runners}
entry = {
    "engine": "executorch", "binary": runner, "backend": backend,
    "requested_tag": tag, "observed": observed, "commit": commit, f"{runner}_sha256": sha,
    "size_bytes": os.path.getsize(built), "needed": needed.split(), "recipe": recipe,
    "stage1_flags": stage1.split("\n"),
    {"llama_main": "stage2_flags", "gemma4_e2e_runner": "stage3_flags", "et_llama_passes": "stage2_flags",
     "et_gemma4_passes": "stage3_flags"}.get(runner, "stage4_flags"):
        stage_flags.split("\n"),
    "configured": {k: cache(k) for k in (
        "EXECUTORCH_PAL_DEFAULT", "EXECUTORCH_ENABLE_LOGGING", "EXECUTORCH_LOG_LEVEL",
        "EXECUTORCH_XNNPACK_ENABLE_KLEIDI", "EXECUTORCH_XNNPACK_SHARED_WORKSPACE",
        "EXECUTORCH_XNNPACK_ENABLE_WEIGHT_CACHE", "EXECUTORCH_BUILD_VULKAN",
        "EXECUTORCH_BUILD_KERNELS_TORCHAO", "ANDROID_STL", "CMAKE_BUILD_TYPE")},
    "ndk": {"path": ndk, "release": ndk_name, "revision": ndk_rev},
    "cmake": subprocess.run(["cmake", "--version"], capture_output=True, text=True).stdout.splitlines()[0],
    "codegen_python": {"path": py, "torch": torch_seen, "tag_torch_pin": torch_pin},
    "glslc": glslc or None,
    "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "host": platform.platform(),
}
if action in ("new", "replaced"):
    previous = runners.get(runner)
    runners[runner] = entry
    if previous:
        entry["replaced"] = {k: previous.get(k) for k in (f"{runner}_sha256", "built_at")}
else:  # reproduced or kept: the binary in the directory and its entry stay
    runners.setdefault(runner, {"binary": runner, f"{runner}_sha256": old_sha,
                                "note": "in the directory before BUILD_INFO.json recorded it"})
    runners[runner].setdefault("rebuilds", []).append(
        {f"{runner}_sha256": sha, "built_at": entry["built_at"], "action": action,
         "codegen_python": entry["codegen_python"]})
json.dump(info, open(path, "w"), indent=2)
PY
done
# every runner in the directory, built now or before
(cd "$OUT" && shasum -a 256 $(ls | grep -v -e '^SHA256SUMS$' -e '^BUILD_INFO.json$' | sort) | tee SHA256SUMS)

python3 - "$OUT" "$TAG" "$OBSERVED" "$BACKEND" <<'PY'
import json, os, sys
out, tag, observed, backend = sys.argv[1:5]
runners = json.load(open(os.path.join(out, "BUILD_INFO.json")))["runners"]
key = tag if backend == "xnnpack" else f"{tag}-{backend}"
suffix = "" if backend == "xnnpack" else f"_{backend}"
print("witness entry (android/engine-pins.json, not written here):")
print(json.dumps({"executorch": {key: {"requested_tag": tag, "observed": observed,
                                        **{f"{name}{suffix}_sha256": entry[f"{name}_sha256"]
                                           for name, entry in sorted(runners.items())}}}}, indent=2))
PY

for runner in "${RUNNERS[@]}"; do
  BIN="$(runner_bin "$runner")"
  if cmp -s "$BIN" "$OUT/$runner"; then
    "$REPO_ROOT/android/scripts/runner_symbols.sh" "$(dirname "$BIN")" "$(basename "$BIN")" "$(dirname "$READELF")" "$OUT-symbols/$runner.symbols.txt.gz"
  else
    echo "WARN: $OUT/$runner is another build than this one: no function names written for it"
  fi
done

echo "== done: $OUT"
