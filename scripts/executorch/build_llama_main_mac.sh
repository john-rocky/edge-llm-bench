#!/usr/bin/env bash
# Build the ExecuTorch runners for macOS arm64 and Linux x86-64 (XNNPACK CPU, Release).
# Run the workflows from a tagged source tree:
#
#   cmake --workflow --preset llm-release                  # core + LLM libs -> cmake-out
#   (cd examples/models/llama && cmake --workflow --preset llama-release)
#   -> cmake-out/examples/models/llama/llama_main
# For v1.5.1 and v1.6.0, build Gemma 4 with the benchmark CMake wrapper.
#   -> cmake-out/examples/models/gemma4/gemma4_e2e_runner
# build_passes_mac.sh then makes the bench's programs that run several passes in one process, over the same libraries.
#   -> cmake-out-passes/et_llama_passes, et_gemma4_passes
#
# The llm preset (tools/cmake/preset/llm.cmake) turns on XNNPACK, the optimized,
# quantized and LLM kernels, the LLM runner and, on Darwin, Core ML and the
# torchao kernels. A Release build compiles ET_LOG out (EXECUTORCH_ENABLE_LOGGING
# defaults to the Debug flag, tools/cmake/preset/default.cmake), so that binary
# prints only the generated text and the PyTorchObserver stats line.
#
# --log-build adds a second binary from the same source and the same preset with
# EXECUTORCH_ENABLE_LOGGING=ON (level Info) in cmake-out-log/. It is a witness
# only: its log names the thread-pool size, the pte metadata the runner read and
# RSS after load. Numbers come from the stock binary.
#
# The source tree must sit in a directory named exactly `executorch`
# (CMakeLists.txt FATAL_ERROR, pytorch/executorch#6475). Python for the codegen
# steps (torchgen) comes from ET_VENV; for v1.6.0 that is not the export venv (v1.5.1's torch).
#
# Env:
#   ET_DIR      source tree at ET_TAG, needed
#   ET_TAG      tag the tree must describe as (default: v1.6.0)
#   ET_VENV     venv with torch for the codegen, the torch that ET_TAG's torch_pin.py names; needed
set -euo pipefail

ET_DIR="${ET_DIR:?set ET_DIR to the ExecuTorch source tree}"
ET_TAG="${ET_TAG:-v1.6.0}"
ET_VENV="${ET_VENV:?set ET_VENV to a venv with the torch of ET_TAG}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
LOG_BUILD=0
for arg in "$@"; do
  case "$arg" in
    --log-build) LOG_BUILD=1 ;;
    --log-only) LOG_BUILD=2 ;;
    *) echo "usage: $0 [--log-build | --log-only]" >&2; exit 2 ;;
  esac
done

[[ "$(basename "$ET_DIR")" == executorch ]] || {
  echo "ERROR: $ET_DIR: the directory must be named exactly 'executorch' (#6475)" >&2; exit 1; }
# A commit can carry other tags beside the release.
observed="$(git -C "$ET_DIR" describe --tags --exact-match --match "$ET_TAG" 2>/dev/null || git -C "$ET_DIR" describe --tags)"
[[ "$observed" == "$ET_TAG" ]] || {
  echo "ERROR: $ET_DIR describes as '$observed', expected '$ET_TAG'" >&2; exit 1; }
[[ -x "$ET_VENV/bin/python" ]] || { echo "ERROR: no python in $ET_VENV" >&2; exit 1; }
export VIRTUAL_ENV="$ET_VENV" PATH="$ET_VENV/bin:$PATH"
"$ET_VENV/bin/python" -c 'import torch, torchgen' || {
  echo "ERROR: $ET_VENV lacks torch (the codegen imports torchgen)" >&2; exit 1; }

echo "== source $ET_DIR ($observed, $(git -C "$ET_DIR" rev-parse HEAD))"
echo "== python $("$ET_VENV/bin/python" -c 'import sys, torch; print(sys.executable, "torch", torch.__version__)')"
if [[ ${ET_TARGET:-} == linux ]]; then
  echo "== cmake $(cmake --version | head -1); $(g++ --version | head -1)"
else
  echo "== cmake $(cmake --version | head -1); $(xcrun clang --version | head -1)"
fi
cd "$ET_DIR"

if [[ "$LOG_BUILD" != 2 ]]; then
  if [[ ${ET_TARGET:-} == linux ]]; then
    # The steps of the two workflows, with linux.cmake in both projects. A toolchain file in the environment would also reach flatc.
    extra=(-DCMAKE_PROJECT_TOP_LEVEL_INCLUDES="$here/linux.cmake")
    echo "== [stock] cmake --preset llm-release  ($(date '+%H:%M:%S'))"
    cmake --preset llm-release "${extra[@]}"
    cmake --build cmake-out --config Release --target install -j "${JOBS:-8}"
    echo "== [stock] examples/models/llama: cmake --preset llama-release  ($(date '+%H:%M:%S'))"
    (cd examples/models/llama && cmake --preset llama-release "${extra[@]}")
    cmake --build cmake-out/examples/models/llama --target llama_main -j "${JOBS:-8}"
  else
    echo "== [stock] cmake --workflow --preset llm-release  ($(date '+%H:%M:%S'))"
    cmake --workflow --preset llm-release
    echo "== [stock] examples/models/llama: cmake --workflow --preset llama-release  ($(date '+%H:%M:%S'))"
    (cd examples/models/llama && cmake --workflow --preset llama-release)
  fi
  bin="$ET_DIR/cmake-out/examples/models/llama/llama_main"
  [[ -x "$bin" ]] || { echo "ERROR: $bin not built" >&2; exit 1; }
  echo "== [stock] built $bin"
  if [[ ${ET_TARGET:-} != linux && ( "$ET_TAG" == v1.5.1 || "$ET_TAG" == v1.6.0 || "${ET_PACKAGE:-}" == 1 ) ]]; then
    gemma_out="$ET_DIR/cmake-out/examples/models/gemma4"
    echo "== [stock] Gemma 4 build  ($(date '+%H:%M:%S'))"
    cmake -S "$here/gemma4_runner" -B "$gemma_out" -DCMAKE_BUILD_TYPE=Release \
      -DEXECUTORCH_ROOT="$ET_DIR" -DET_CMAKE_OUT="$ET_DIR/cmake-out"
    cmake --build "$gemma_out" --target gemma4_e2e_runner -j
    bin="$gemma_out/gemma4_e2e_runner"
    [[ -x "$bin" ]] || { echo "ERROR: $bin not built" >&2; exit 1; }
    echo "== [stock] built $bin"
  fi
  if [[ "${ET_PACKAGE:-}" != 1 ]]; then
    "$here/build_passes_mac.sh" "$ET_DIR/cmake-out" "$ET_DIR/cmake-out-passes"
  fi
fi

if [[ "$LOG_BUILD" != 0 ]]; then
  out="$ET_DIR/cmake-out-log"
  echo "== [log] llm-release + EXECUTORCH_ENABLE_LOGGING=ON -> $out  ($(date '+%H:%M:%S'))"
  cmake --preset llm-release -B "$out" -DCMAKE_INSTALL_PREFIX="$out" \
    -DEXECUTORCH_ENABLE_LOGGING=ON -DEXECUTORCH_LOG_LEVEL=Info
  cmake --build "$out" --config Release --target install -j
  cmake -S examples/models/llama -B "$out/examples/models/llama" \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_FIND_ROOT_PATH="$out"
  cmake --build "$out/examples/models/llama" --config Release --target llama_main -j
  [[ -x "$out/examples/models/llama/llama_main" ]] || { echo "ERROR: log build missing" >&2; exit 1; }
  echo "== [log] built $out/examples/models/llama/llama_main"
fi

echo "== cache options"
for d in cmake-out cmake-out-log; do
  [[ -f "$ET_DIR/$d/CMakeCache.txt" ]] || continue
  echo "-- $d/CMakeCache.txt"
  grep -E '^(CMAKE_BUILD_TYPE|EXECUTORCH_BUILD_(XNNPACK|KERNELS_QUANTIZED|KERNELS_LLM|KERNELS_OPTIMIZED|KERNELS_TORCHAO|COREML|EXTENSION_LLM_RUNNER)|EXECUTORCH_ENABLE_LOGGING|EXECUTORCH_LOG_LEVEL|EXECUTORCH_BUILD_PRESET_FILE|PYTHON_EXECUTABLE):' \
    "$ET_DIR/$d/CMakeCache.txt" | sort
done
echo "== binaries"
for b in "$ET_DIR"/cmake-out/examples/models/llama/llama_main \
  "$ET_DIR"/cmake-out/examples/models/gemma4/gemma4_e2e_runner \
  "$ET_DIR"/cmake-out-passes/et_llama_passes "$ET_DIR"/cmake-out-passes/et_gemma4_passes \
  "$ET_DIR"/cmake-out-log/examples/models/llama/llama_main; do
  [[ -x "$b" ]] || continue
  ls -l "$b"
  if [[ ${ET_TARGET:-} == linux ]]; then
    sha256sum "$b"
    readelf -h -d "$b"
  else
    file "$b"; shasum -a 256 "$b"
    otool -L "$b" | sed 1d
  fi
done
echo "== done $(date '+%H:%M:%S')"
