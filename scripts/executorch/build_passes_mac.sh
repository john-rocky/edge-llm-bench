#!/usr/bin/env bash
# Build the bench's several-pass programs (android/executorch/) for macOS or Linux against an ExecuTorch build that is already there:
# its installed libraries, its options. Nothing is written into that build.
#
#   scripts/executorch/build_passes_mac.sh <build> <out>
#
# <build> = the cmake-out of build_llama_main_mac.sh or the cmake-out-mlx of build_llama_main_mac_mlx.sh, in its source tree.
# <out> gets et_llama_passes, and et_gemma4_passes where <build> holds gemma4_e2e_runner. The maker's program is built once more
# beside each: when it has the sha256 of the one in <build>, compiler, options and libraries are the same as then.
#
# Env: JOBS = compile jobs (default 8).
set -euo pipefail

[[ $# == 2 && -f "$1/lib/cmake/ExecuTorch/executorch-config.cmake" ]] || {
  echo "usage: $0 <cmake-out or cmake-out-mlx of a finished ExecuTorch build> <out>" >&2; exit 2; }
build="$(cd "$1" && pwd -P)"
tree="$(dirname "$build")"
mkdir -p "$2"
out="$(cd "$2" && pwd -P)"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
passes="$(cd "$here/../../android/executorch" && pwd -P)/passes.cmake"
work="$out/build"

# The maker's project looks for gflags three folders above its own build folder.
mkdir -p "$work"
ln -sfn "$build/third-party" "$work/third-party"
options=(-DCMAKE_BUILD_TYPE=Release -DCMAKE_FIND_ROOT_PATH="$build" -DCMAKE_PROJECT_llama_runner_INCLUDE="$passes")
if grep -q '^EXECUTORCH_BUILD_MLX:[A-Z]*=ON' "$build/CMakeCache.txt"; then
  options+=(-DEXECUTORCH_BUILD_MLX=ON)
fi
if [[ ${ET_TARGET:-} == linux ]]; then
  options+=(-DCMAKE_PROJECT_TOP_LEVEL_INCLUDES="$here/linux.cmake")
fi
# A release tries the two projects separately.
if [[ ${ET_PACKAGE:-} != 1 || $ET_RUNNERS == et_llama_passes ]]; then
  cmake -S "$tree/examples/models/llama" -B "$work/examples/models/llama" "${options[@]}"
  cmake --build "$work/examples/models/llama" --target llama_main et_llama_passes -j "${JOBS:-8}"
  cp -p "$work/examples/models/llama/et_llama_passes" "$out/"
fi

gemma="$build/examples/models/gemma4"
if [[ -x "$gemma/gemma4_e2e_runner" && ( ${ET_PACKAGE:-} != 1 || $ET_RUNNERS == et_gemma4_passes ) ]]; then
  options=(-DCMAKE_BUILD_TYPE=Release -DEXECUTORCH_ROOT="$tree" -DET_CMAKE_OUT="$build"
           -DCMAKE_PROJECT_gemma4_e2e_runner_INCLUDE="$passes")
  # stb as that build fetched it, so that this one needs no network
  [[ -d "$gemma/_deps/stb-src" ]] && options+=(-DFETCHCONTENT_SOURCE_DIR_STB="$gemma/_deps/stb-src")
  cmake -S "$here/gemma4_runner" -B "$work/examples/models/gemma4" "${options[@]}"
  cmake --build "$work/examples/models/gemma4" --target gemma4_e2e_runner et_gemma4_passes -j "${JOBS:-8}"
  cp -p "$work/examples/models/gemma4/et_gemma4_passes" "$out/"
fi

checksum=(shasum -a 256)
if [[ ${ET_TARGET:-} == linux ]]; then checksum=(sha256sum); fi
sum() { "${checksum[@]}" "$1" | cut -d' ' -f1; }
echo "== the maker's program, built here and in $build"
for name in llama/llama_main gemma4/gemma4_e2e_runner; do
  [[ -x "$work/examples/models/$name" ]] || continue
  one="$(sum "$work/examples/models/$name")" two="$(sum "$build/examples/models/$name")"
  if [[ "$one" == "$two" ]]; then echo "same      $name $one"; else echo "DIFFERENT $name $one, there $two"; fi
done
echo "== built in $out"
for name in et_llama_passes et_gemma4_passes; do
  if [[ -x "$out/$name" ]]; then echo "$(sum "$out/$name")  $name"; fi
done
