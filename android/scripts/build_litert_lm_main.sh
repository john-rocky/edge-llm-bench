#!/usr/bin/env bash
# Build litert_lm_main and litert_lm_advanced_main for android_arm64 at a tag or a git ref.
#
# LiteRT-LM releases ship no Android binary (verified v0.14.0/v0.15.0/v0.16.0/v0.17.0:
# assets are two xcframeworks + litert_lm_main.macos_arm64 only), so the Android
# arm is a per-release source build. The Maven litertlm-android AAR is the
# official artifact but exposes only the Kotlin API — no CLI — so using it would
# mean an instrumented APK harness (recorded as a phase-2 option in
# methodology/android.md).
#
# Prerequisites (owner machine, one-time):
#   - bazelisk (brew install bazelisk) — respects the checkout's .bazelversion
#   - Android NDK r28b+ (Android Studio SDK manager)
#   - git-lfs (the checkout's prebuilt/android_arm64/*.so are LFS objects)
#   - ~10-20 min and a few GB of bazel cache on first build per tag
#
# Env:
#   LITERTLM_TAG      tag to build (default: v0.17.0)
#   LITERTLM_REF      a git ref to build instead of a tag (not with LITERTLM_TAG): a commit sha
#                     (7-40 hex digits), a branch, or pr/<N> (the pull request's head). Its label
#                     names the output dir and the pins entry: main-<sha9> for a sha or the branch
#                     main, <branch with / as ->-<sha9> for another branch, pr<N>-<sha9> for a PR
#                     (sha9 = the first 9 hex digits of the commit git ls-remote resolves); a tag
#                     named here builds as LITERTLM_TAG does
#   LITERTLM_DRY_RUN  1: check the NDK and bazelisk, resolve the ref (git ls-remote; a short sha that
#                     is no ref's tip through the GitHub commits API), print label= / commit= / src= /
#                     out= and every command a build runs, then exit 0 having run none of them
#                     (nothing cloned, fetched, built or written)
#   ANDROID_NDK_HOME  NDK path (default: newest under ~/Library/Android/sdk/ndk)
#   LITERTLM_SRC      scratch clone dir (default: ~/.cache/apple-silicon-llm-bench/litert-lm-<label>)
#   LITERTLM_LOCAL_CHECKOUT  1: with LITERTLM_REF=<sha> and LITERTLM_SRC = an existing clone that holds the commit, no
#                     fetch and no lookup: the sha resolves in that clone (git rev-parse), the checkout runs with
#                     GIT_LFS_SKIP_SMUDGE=1 and git-lfs pulls prebuilt/android_arm64/* only; many commits built in one
#                     clone share one bazel output base (scripts/engine_bisect.py, text verdicts)
#   LITERTLM_GPU_ACCELERATOR  prebuilt: empty the Android branch of runtime/executor:default_static_gpu_accelerator
#                     in the checkout, so the binaries load the checkout's prebuilt libLiteRtGpuAccelerator.so at run
#                     time (log: "Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered"), the GPU
#                     path of the v0.18.0 build; the label gets -pregpu. Unset: as the checkout builds (main of
#                     2026-10-23 and v0.19.0 link a GPU accelerator and sampler built from source into an Android binary)
#                     After a build, read one GPU launch's log for the accelerator line: unless it says "Dynamically
#                     loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered", measure no GPU row on that build
#                     (scripts/session_check.py gpu-accelerator-static holds such rows: docs/session-check-v1.md)
#   LITERTLM_GPU_SAMPLER  with LITERTLM_GPU_ACCELERATOR=prebuilt only: prebuilt = empty the Android branch of
#                     runtime/components:default_static_gpu_samplers too, so the binaries load the checkout's prebuilt
#                     libLiteRtTopKOpenClSampler.so; static = keep the checkout's top-k sampler built from source. Default:
#                     prebuilt when the checkout ships libLiteRtTopKOpenClSampler.so (v0.18.x, main of 2026-10-23), static
#                     when it does not (main da28df6aa of 2026-10-27 and v0.19.0 ship none: emptied, the engine logs "GPU
#                     sampler unavailable" and samples on the CPU, decode 46.6 against 78 tok/s on the Galaxy S26; the
#                     main-da28df6aa-pregpu build of 2026-10-27 is that form, LITERTLM_GPU_SAMPLER=prebuilt rebuilds it)
#   LITERTLM_GPU_ACCELERATOR_SO  with LITERTLM_GPU_ACCELERATOR=prebuilt only: a Google-built GPU accelerator library to
#                     put beside the binaries, for a checkout whose prebuilt/android_arm64 ships none (v0.20.0: its
#                     litertlm-android AAR depends on com.google.ai.edge.litert:litert-gpu:2.4.0, whose
#                     jni/arm64-v8a/libLiteRtClGlAccelerator.so the engine loads at run time, log: "Dynamically loaded
#                     GPU accelerator(libLiteRtClGlAccelerator.so) registered"); needs LITERTLM_GPU_ACCELERATOR_SOURCE,
#                     the words naming where the file came from (BUILD_INFO, the pins note). Not with a checkout that
#                     ships a GPU accelerator library of its own (the engine would load that one first)
#   LITERTLM_BAZEL_BATCH  1: run bazel with --batch (no server outside this process tree), as a build under
#                     quiet_yield.py needs to be paused whole; the outputs are the same
#   LITERTLM_BAZEL_JOBS   N: bazel build --jobs=N (fewer actions side by side: less memory, a longer build); the
#                     outputs are the same
#   The BUILD files a prebuilt build empties are put back (git checkout) when the script exits, so the checkout
#   builds as the tag again; a checkout whose BUILD files are already changed is refused.
#
# Output: android/bin/<label>/ = both tools, every prebuilt/android_arm64/*.so of the checkout,
# SHA256SUMS (the tools and the .so files) and BUILD_INFO (requested ref, label, commit, describe,
# commit date and subject, remote, NDK and bazel versions, build time, host arch; no home path), and
# the entry litert-lm.<label> in android/engine-pins.json, written by android/scripts/pins_add.py.
# A DDP run uses a build that is not android_pins' tag with `bench matrix --ddp <id> --engine-build
# <label>` (android/README.md, "Build from head or a PR").
#
# NOTE: this intentionally does NOT build inside ios/BenchmarkApp/Vendored/LiteRT-LM.
# That checkout is the iOS pin; bazel output there would pollute the vendored state.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
REMOTE="https://github.com/google-ai-edge/LiteRT-LM.git"
DRY_RUN="${LITERTLM_DRY_RUN:-}"
[[ "$DRY_RUN" != "0" ]] || DRY_RUN=""
LABEL_RE='^[A-Za-z0-9][A-Za-z0-9._-]*$'
PR_RE='^pr/([0-9]+)$'
SHA_RE='^[0-9a-fA-F]{7,40}$'
FULL_RE='^[0-9a-f]{40}$'

# what this script prints (and BUILD_INFO) carries the home dir as ~: a log or a record names no user
tilde() { printf '%s' "$*" | sed "s#$HOME#~#g"; }
no_home() { sed -E -e "s#$HOME#~#g" -e 's#/(Users|home)/[^/[:space:]]+#~#g'; }
# the words of a command as a shell would read them back (single quotes where needed)
quote_args() {
  local a out=""
  for a in "$@"; do
    case "$a" in
      "" | *[!A-Za-z0-9_./:=@%+,-]*) a="'$(printf '%s' "$a" | sed "s/'/'\\\\''/g")'" ;;
    esac
    out="$out $a"
  done
  printf '%s' "${out# }"
}
# a build step: printed, then run (a dry run prints it only)
run() {
  echo "+ $(tilde "$(quote_args "$@")")"
  [[ -n "$DRY_RUN" ]] || "$@"
}
run_in() {
  local dir="$1"; shift
  echo "+ (cd $(tilde "$(quote_args "$dir")") && $(tilde "$(quote_args "$@")"))"
  [[ -n "$DRY_RUN" ]] || (cd "$dir" && "$@")
}
# git ls-remote of the given refs (all refs with none), "<sha> <ref>" per line; a failure stops the script
ls_remote() {
  local out
  if ! out="$(git ls-remote "$REMOTE" "$@" 2>&1)"; then
    echo "ERROR: git ls-remote $REMOTE $*: $out" >&2
    return 1
  fi
  printf '%s\n' "$out"
}
# the commit of <ref> in ls-remote output: an annotated tag's peeled ^{} line first
sha_of() {
  printf '%s\n' "$1" | awk -v r="$2" '$2 == r "^{}" {p = $1} $2 == r {s = $1} END {print (p != "" ? p : s)}'
}
# the full sha GitHub's commits API gives for a short one (empty when it gives none)
github_commit() {
  local repo
  repo="$(printf '%s' "$REMOTE" | sed -n 's#^https://github\.com/\([^/]*/[^/]*\)\.git$#\1#p')"
  [[ -n "$repo" ]] || return 0
  curl -fsSL -H 'Accept: application/vnd.github+json' "https://api.github.com/repos/$repo/commits/$1" 2>/dev/null \
    | python3 -c 'import json, sys; print(json.load(sys.stdin).get("sha", ""))' 2>/dev/null || true
}

if [[ -n "${LITERTLM_TAG:-}" && -n "${LITERTLM_REF:-}" ]]; then
  echo "ERROR: LITERTLM_TAG=$LITERTLM_TAG and LITERTLM_REF=$LITERTLM_REF are both set: give one" \
       "(LITERTLM_TAG=<tag>, or LITERTLM_REF=<sha | branch | pr/N>)" >&2
  exit 1
fi
TAG="${LITERTLM_TAG:-}"
REF="${LITERTLM_REF:-}"
REF="${REF#refs/heads/}"
LOCAL="${LITERTLM_LOCAL_CHECKOUT:-}"
[[ "$LOCAL" != "0" ]] || LOCAL=""
if [[ -n "$LOCAL" ]]; then
  [[ "$REF" =~ $SHA_RE ]] || {
    echo "ERROR: LITERTLM_LOCAL_CHECKOUT=1 builds a commit sha (LITERTLM_REF=<7-40 hex digits>), not" \
         "'${TAG:-$REF}'" >&2; exit 1; }
  [[ -n "${LITERTLM_SRC:-}" && -d "${LITERTLM_SRC:-}/.git" ]] || {
    echo "ERROR: LITERTLM_LOCAL_CHECKOUT=1 needs LITERTLM_SRC = an existing clone that holds the commit" >&2; exit 1; }
fi
[[ -n "$TAG$REF" ]] || TAG="v0.17.0"

if [[ -z "${ANDROID_NDK_HOME:-}" ]]; then
  ANDROID_NDK_HOME="$(ls -d "$HOME"/Library/Android/sdk/ndk/* 2>/dev/null | sort -V | tail -1 || true)"
fi
[[ -n "$ANDROID_NDK_HOME" && -d "$ANDROID_NDK_HOME" ]] || {
  echo "ERROR: ANDROID_NDK_HOME not set and no NDK under ~/Library/Android/sdk/ndk" >&2; exit 1; }
export ANDROID_NDK_HOME
echo "== NDK: $(tilde "$ANDROID_NDK_HOME")"

command -v bazelisk >/dev/null || { echo "ERROR: bazelisk not installed (brew install bazelisk)" >&2; exit 1; }
command -v git >/dev/null || { echo "ERROR: git not installed" >&2; exit 1; }
[[ -n "$DRY_RUN" ]] || command -v python3 >/dev/null || {
  echo "ERROR: python3 not found (android/scripts/pins_add.py writes the pins entry after the build)" >&2; exit 1; }

# the label and the commit: a tag is its own label; a ref resolves to a commit first (git ls-remote),
# and git fetch takes a full object name only, so a short sha is resolved before the fetch as well
COMMIT=""
FETCH=""
RESOLVED=""
if [[ -n "$REF" ]]; then
  REQUESTED="$REF"
  if [[ "$REF" =~ $PR_RE ]]; then
    N="${BASH_REMATCH[1]}"
    FETCH="refs/pull/$N/head"
    LS="$(ls_remote "$FETCH")"
    COMMIT="$(sha_of "$LS" "$FETCH")"
    [[ -n "$COMMIT" ]] || { echo "ERROR: LITERTLM_REF=$REF: $REMOTE has no $FETCH" >&2; exit 1; }
    LABEL="pr$N-${COMMIT:0:9}"
    RESOLVED="git ls-remote $REMOTE $FETCH"
  elif [[ "$REF" =~ $SHA_RE ]]; then
    HEX="$(printf '%s' "$REF" | tr 'A-F' 'a-f')"
    if [[ -n "$LOCAL" ]]; then
      COMMIT="$(git -C "$LITERTLM_SRC" rev-parse --verify --quiet "$HEX^{commit}" || true)"
      RESOLVED="git rev-parse in $(tilde "$LITERTLM_SRC") (LITERTLM_LOCAL_CHECKOUT=1)"
      [[ "$COMMIT" =~ $FULL_RE ]] || {
        echo "ERROR: LITERTLM_REF=$REF: no single commit of $(tilde "$LITERTLM_SRC") starts with it" >&2; exit 1; }
    elif [[ ${#HEX} -eq 40 ]]; then
      COMMIT="$HEX"
      RESOLVED="a full sha (no lookup)"
    else
      LS="$(ls_remote)"
      COMMIT="$(printf '%s\n' "$LS" | awk -v p="$HEX" 'index($1, p) == 1 && !seen[$1]++ {n++; s = $1} END {if (n == 1) print s}')"
      RESOLVED="the tip of a ref (git ls-remote $REMOTE)"
      if [[ -z "$COMMIT" ]]; then
        COMMIT="$(github_commit "$HEX")"
        RESOLVED="the GitHub commits API (commits/$HEX)"
      fi
      [[ "$COMMIT" =~ $FULL_RE && "$COMMIT" == "$HEX"* ]] || {
        echo "ERROR: LITERTLM_REF=$REF: no single commit of $REMOTE starts with it (no ref's tip, and the" \
             "GitHub commits API gave none): give the full 40-digit sha" >&2; exit 1; }
    fi
    FETCH="$COMMIT"
    LABEL="main-${COMMIT:0:9}"
  else
    LS="$(ls_remote "refs/heads/$REF" "refs/tags/$REF" "refs/tags/$REF^{}")"
    COMMIT="$(sha_of "$LS" "refs/heads/$REF")"
    if [[ -n "$COMMIT" ]]; then
      FETCH="refs/heads/$REF"
      SAFE="$(printf '%s' "$REF" | tr -c 'A-Za-z0-9._-' '-' | sed 's/^[^A-Za-z0-9]*//')"
      LABEL="$SAFE-${COMMIT:0:9}"
      RESOLVED="git ls-remote $REMOTE $FETCH"
    else
      COMMIT="$(sha_of "$LS" "refs/tags/$REF")"
      [[ -n "$COMMIT" ]] || {
        echo "ERROR: LITERTLM_REF=$REF: $REMOTE has no branch or tag of that name (a sha is 7-40 hex" \
             "digits, a pull request is pr/<N>)" >&2; exit 1; }
      TAG="$REF"
      REF=""
      RESOLVED="git ls-remote $REMOTE refs/tags/$TAG (a tag: built as LITERTLM_TAG=$TAG)"
    fi
  fi
fi
if [[ -n "$TAG" ]]; then
  REQUESTED="$TAG"
  LABEL="$TAG"
  if [[ -n "$DRY_RUN" && -z "$COMMIT" ]]; then
    LS="$(ls_remote "refs/tags/$TAG" "refs/tags/$TAG^{}")"
    COMMIT="$(sha_of "$LS" "refs/tags/$TAG")"
    [[ -n "$COMMIT" ]] || { echo "ERROR: LITERTLM_TAG=$TAG: $REMOTE has no such tag" >&2; exit 1; }
    RESOLVED="git ls-remote $REMOTE refs/tags/$TAG"
  fi
fi
GPU_ACCEL="${LITERTLM_GPU_ACCELERATOR:-}"
case "$GPU_ACCEL" in
  "") ;;
  prebuilt) LABEL="$LABEL-pregpu" ;;
  *) echo "ERROR: LITERTLM_GPU_ACCELERATOR=$GPU_ACCEL: only prebuilt (or unset)" >&2; exit 1 ;;
esac
GPU_SAMPLER="${LITERTLM_GPU_SAMPLER:-}"
case "$GPU_SAMPLER" in
  "") ;;
  prebuilt|static)
    [[ "$GPU_ACCEL" == "prebuilt" ]] || {
      echo "ERROR: LITERTLM_GPU_SAMPLER=$GPU_SAMPLER needs LITERTLM_GPU_ACCELERATOR=prebuilt" >&2; exit 1; } ;;
  *) echo "ERROR: LITERTLM_GPU_SAMPLER=$GPU_SAMPLER: prebuilt or static (or unset)" >&2; exit 1 ;;
esac
GPU_ACCEL_SO="${LITERTLM_GPU_ACCELERATOR_SO:-}"
GPU_ACCEL_SOURCE="${LITERTLM_GPU_ACCELERATOR_SOURCE:-}"
if [[ -n "$GPU_ACCEL_SO" || -n "$GPU_ACCEL_SOURCE" ]]; then
  [[ "$GPU_ACCEL" == "prebuilt" ]] || {
    echo "ERROR: LITERTLM_GPU_ACCELERATOR_SO / _SOURCE need LITERTLM_GPU_ACCELERATOR=prebuilt" >&2; exit 1; }
  [[ -n "$GPU_ACCEL_SO" && -n "$GPU_ACCEL_SOURCE" ]] || {
    echo "ERROR: LITERTLM_GPU_ACCELERATOR_SO and LITERTLM_GPU_ACCELERATOR_SOURCE go together" >&2; exit 1; }
  [[ "$(basename "$GPU_ACCEL_SO")" =~ ^libLiteRt[A-Za-z]+Accelerator\.so$ ]] || {
    echo "ERROR: LITERTLM_GPU_ACCELERATOR_SO=$GPU_ACCEL_SO: not a libLiteRt<name>Accelerator.so file name" >&2; exit 1; }
  [[ -f "$GPU_ACCEL_SO" ]] || { echo "ERROR: LITERTLM_GPU_ACCELERATOR_SO=$GPU_ACCEL_SO: no such file" >&2; exit 1; }
fi
BAZEL_STARTUP=()
[[ "${LITERTLM_BAZEL_BATCH:-}" != "1" ]] || BAZEL_STARTUP=(--batch)
BAZEL_ARGS=()
if [[ -n "${LITERTLM_BAZEL_JOBS:-}" ]]; then
  [[ "$LITERTLM_BAZEL_JOBS" =~ ^[1-9][0-9]*$ ]] || {
    echo "ERROR: LITERTLM_BAZEL_JOBS=$LITERTLM_BAZEL_JOBS: a whole number of actions" >&2; exit 1; }
  BAZEL_ARGS=(--jobs="$LITERTLM_BAZEL_JOBS")
fi
[[ "$LABEL" =~ $LABEL_RE ]] || {
  echo "ERROR: label '$LABEL' (from $REQUESTED) is not of the form $LABEL_RE" >&2; exit 1; }

SRC="${LITERTLM_SRC:-$HOME/.cache/apple-silicon-llm-bench/litert-lm-$LABEL}"
OUT="$REPO_ROOT/android/bin/$LABEL"
SO_SRC="$SRC/prebuilt/android_arm64"
echo "requested=$REQUESTED"
echo "label=$LABEL"
echo "commit=${COMMIT:-(the commit of the tag, read after the clone)}"
[[ -z "$RESOLVED" ]] || echo "resolved=$RESOLVED"
if [[ ! -d "$SRC/.git" ]]; then
  echo "src=$(tilde "$SRC")"
elif [[ -n "$TAG" ]]; then
  echo "src=$(tilde "$SRC") (exists: built as it is)"
elif [[ -n "$LOCAL" ]]; then
  echo "src=$(tilde "$SRC") (exists: checkout only, no fetch)"
else
  echo "src=$(tilde "$SRC") (exists: fetch + checkout only)"
fi
echo "out=$(tilde "$OUT")"

if [[ -n "$TAG" ]]; then
  if [[ ! -d "$SRC/.git" ]]; then
    echo "== cloning LiteRT-LM $TAG -> $(tilde "$SRC")"
    run mkdir -p "$(dirname "$SRC")"
    run git clone --depth 1 --branch "$TAG" "$REMOTE" "$SRC"
  fi
elif [[ -n "$LOCAL" ]]; then
  echo "== checking out LiteRT-LM $COMMIT in $(tilde "$SRC") (no fetch)"
  # a smudging checkout would pull every platform's prebuilt/ through git-lfs; the build needs android_arm64's
  run env GIT_LFS_SKIP_SMUDGE=1 git -C "$SRC" checkout -q --detach "$COMMIT"
  run git -C "$SRC" lfs pull -I 'prebuilt/android_arm64/*'
else
  echo "== fetching LiteRT-LM $REQUESTED ($COMMIT) -> $(tilde "$SRC")"
  if [[ ! -d "$SRC/.git" ]]; then
    run mkdir -p "$(dirname "$SRC")"
    run git init -q "$SRC"
    run git -C "$SRC" remote add origin "$REMOTE"
  fi
  # git-lfs (filter.lfs in the git config) smudges prebuilt/android_arm64/*.so at the checkout
  run git -C "$SRC" fetch --depth 1 origin "$FETCH"
  run git -C "$SRC" checkout -q --detach FETCH_HEAD
fi

if [[ -n "$DRY_RUN" ]]; then
  OBSERVED="<git describe --tags --always of the checkout>"
else
  HEAD_SHA="$(git -C "$SRC" rev-parse HEAD)"
  if [[ -n "$COMMIT" && "$HEAD_SHA" != "$COMMIT" ]]; then
    echo "ERROR: $(tilde "$SRC") is at $HEAD_SHA, not the $COMMIT that $REQUESTED named at git ls-remote" \
         "(it moved since?): run again" >&2
    exit 1
  fi
  COMMIT="$HEAD_SHA"
  OBSERVED="$(git -C "$SRC" describe --tags --always)"
  echo "== source at: $OBSERVED ($COMMIT)"
  [[ -z "$TAG" || "$OBSERVED" == "$TAG" ]] || echo "WARN: observed tag $OBSERVED != requested $TAG (recorded as-is in pins)"
  # GPU backend needs the accelerator .so set next to the binary on device (LD_LIBRARY_PATH=.);
  # checked before the build: pins_add.py refuses a build without it, and a git-lfs pointer
  shopt -s nullglob
  SOS=("$SO_SRC"/*.so)
  shopt -u nullglob
  [[ ${#SOS[@]} -gt 0 ]] || { echo "ERROR: no .so in $(tilde "$SO_SRC") (the GPU accelerator set): nothing to pin" >&2; exit 1; }
  for f in "${SOS[@]}"; do
    if [[ "$(head -c 23 "$f" | LC_ALL=C tr -d '\000')" == "version https://git-lfs" ]]; then
      echo "ERROR: $(tilde "$f") is a git-lfs pointer, not the library: git lfs install, then" \
           "git -C $(tilde "$SRC") lfs pull" >&2
      exit 1
    fi
  done
  if [[ "$GPU_ACCEL" == "prebuilt" ]]; then
    shopt -s nullglob
    OWN_ACCELS=("$SO_SRC"/libLiteRt*Accelerator.so)
    shopt -u nullglob
    if [[ -n "$GPU_ACCEL_SO" && ${#OWN_ACCELS[@]} -gt 0 ]]; then
      echo "ERROR: $(tilde "$SO_SRC") ships a GPU accelerator library of its own ($(basename "${OWN_ACCELS[0]}")):" \
           "the engine would load it before $(basename "$GPU_ACCEL_SO"); build without LITERTLM_GPU_ACCELERATOR_SO" >&2
      exit 1
    fi
    if [[ -z "$GPU_ACCEL_SO" && ! -f "$SO_SRC/libLiteRtGpuAccelerator.so" ]]; then
      echo "ERROR: $(tilde "$SO_SRC") ships no libLiteRtGpuAccelerator.so: name Google's GPU accelerator library" \
           "with LITERTLM_GPU_ACCELERATOR_SO and LITERTLM_GPU_ACCELERATOR_SOURCE (v0.20.0: the" \
           "libLiteRtClGlAccelerator.so of com.google.ai.edge.litert:litert-gpu:2.4.0)" >&2
      exit 1
    fi
  fi
fi
# the GPU accelerator library a prebuilt build puts beside the binaries, and the words for where it came from
if [[ -n "$GPU_ACCEL_SO" ]]; then
  ACCEL_NAME="$(basename "$GPU_ACCEL_SO")"
  ACCEL_FROM="$GPU_ACCEL_SOURCE"
else
  ACCEL_NAME="libLiteRtGpuAccelerator.so"
  ACCEL_FROM="the checkout's prebuilt/android_arm64/libLiteRtGpuAccelerator.so"
fi

echo "== bazel build (android_arm64) — first build takes 10-20 min"
# --enable_platform_specific_config: required on a macOS host — without it the
# rules_rust tool crates (thiserror etc.) fail with E0463 "can't find crate for
# thiserror_impl" because .bazelrc's `build:android` disables the host's
# build:macos config. Upstream: google-ai-edge/LiteRT-LM#3247.
# Both binaries: plain main runs prompt tasks (benchmark reporting is on by
# default); ONLY advanced_main consumes --benchmark_prefill_tokens /
# --benchmark_decode_tokens (verified in v0.16.0 sources — the plain main
# silently runs its default prompt instead), so synthetic PxD rows need it.
EDITED=()
put_back() {
  # the BUILD files a prebuilt build emptied, back to the checkout's (the checkout builds as the tag again)
  [[ -z "$DRY_RUN" && ${#EDITED[@]} -gt 0 ]] || return 0
  git -C "$SRC" checkout -- "${EDITED[@]}" && echo "== put back: ${EDITED[*]}"
}
if [[ "$GPU_ACCEL" == "prebuilt" ]]; then
  if [[ -z "$GPU_SAMPLER" ]]; then
    GPU_SAMPLER=static
    [[ ! -f "$SO_SRC/libLiteRtTopKOpenClSampler.so" ]] || GPU_SAMPLER=prebuilt
    [[ -z "$DRY_RUN" ]] || GPU_SAMPLER="prebuilt if the checkout ships libLiteRtTopKOpenClSampler.so, else static"
  fi
  echo "== GPU accelerator: prebuilt ($ACCEL_NAME: $(tilde "$ACCEL_FROM"), loaded at run time); top-k sampler: $GPU_SAMPLER"
  if [[ -z "$DRY_RUN" ]] && ! git -C "$SRC" diff --quiet -- runtime/executor/BUILD runtime/components/BUILD; then
    echo "ERROR: $(tilde "$SRC"): runtime/executor/BUILD or runtime/components/BUILD is already changed (an earlier" \
         "prebuilt build that did not put it back?): git -C $(tilde "$SRC") checkout -- runtime/executor/BUILD" \
         "runtime/components/BUILD, then run again" >&2
    exit 1
  fi
  trap put_back EXIT
  # the Android branch of the select in runtime/executor/BUILD -> no statically linked GPU accelerator; the
  # registry then dlopens libLiteRtGpuAccelerator.so, libLiteRtClGlAccelerator.so, ... next to the binary, the
  # first that loads (log: "Dynamically loaded GPU accelerator"). The branch's target: ml_drift_gpu_accelerator
  # (v0.19.0), ml_drift_cl_gl_accelerator (v0.20.0)
  EDITED+=(runtime/executor/BUILD)
  run perl -0pi -e 's#("\@platforms//os:android": \[)\s*"\@litert//litert/runtime/accelerators/gpu:ml_drift_(?:gpu|cl_gl)_accelerator",\s*(\],)#$1$2#' \
    "$SRC/runtime/executor/BUILD"
  if [[ "$GPU_SAMPLER" == "prebuilt" ]]; then
    # and the static OpenCL top-k sampler (runtime/components/BUILD: default_static_gpu_samplers), so the sampler is
    # the prebuilt libLiteRtTopKOpenClSampler.so as in the v0.18.0 build; a checkout without that file samples on the
    # CPU ("GPU sampler unavailable")
    EDITED+=(runtime/components/BUILD)
    run perl -0pi -e 's|("\@platforms//os:android": \[)":top_k_opencl_sampler_static"(\],)|$1$2|' \
      "$SRC/runtime/components/BUILD"
  fi
  for b in "${EDITED[@]}"; do
    [[ -n "$DRY_RUN" ]] || grep -q '"@platforms//os:android": \[\],' "$SRC/$b" || {
      echo "ERROR: $b: the Android static GPU line was not found to empty" >&2; exit 1; }
  done
fi
# --copt=-ULITERT_DISABLE_OPENCL_SUPPORT after it: on a Linux host the platform config is build:linux, whose
# -DLITERT_DISABLE_OPENCL_SUPPORT=1 then lands after build:android's -U and wins, so the engine leaves
# libLiteRtClGlAccelerator.so / libLiteRtOpenClAccelerator.so out of its GPU accelerator list and a -pregpu build
# finds no GPU ("No GPU accelerator is registered"; v0.20.1 built on Linux x86_64, Pixel 8a, 2026-12-09). On a
# macOS host nothing defines it, so the flag changes nothing there.
run_in "$SRC" bazelisk ${BAZEL_STARTUP[@]+"${BAZEL_STARTUP[@]}"} build --config=android_arm64 --enable_platform_specific_config \
  --copt=-ULITERT_DISABLE_OPENCL_SUPPORT \
  ${BAZEL_ARGS[@]+"${BAZEL_ARGS[@]}"} //runtime/engine:litert_lm_main //runtime/engine:litert_lm_advanced_main

run mkdir -p "$OUT"
run cp -f "$SRC/bazel-bin/runtime/engine/litert_lm_main" "$OUT/litert_lm_main"
run cp -f "$SRC/bazel-bin/runtime/engine/litert_lm_advanced_main" "$OUT/litert_lm_advanced_main"
run chmod +x "$OUT/litert_lm_main" "$OUT/litert_lm_advanced_main"
if [[ -n "$DRY_RUN" ]]; then
  echo "+ cp -f $(tilde "$SO_SRC")/*.so $(tilde "$OUT")/"
  [[ -z "$GPU_ACCEL_SO" ]] || echo "+ cp -f $(tilde "$GPU_ACCEL_SO") $(tilde "$OUT")/"
  echo "+ (cd $(tilde "$OUT") && shasum -a 256 litert_lm_main litert_lm_advanced_main *.so | tee SHA256SUMS)"
  echo "+ BUILD_INFO -> $(tilde "$OUT")/BUILD_INFO (requested label commit describe commit_date subject remote ndk bazel bazelisk built host_arch)"
else
  run cp -f "${SOS[@]}" "$OUT/"
  [[ -z "$GPU_ACCEL_SO" ]] || run cp -f "$GPU_ACCEL_SO" "$OUT/"
  (cd "$OUT" && shasum -a 256 litert_lm_main litert_lm_advanced_main *.so | tee SHA256SUMS)
  BAZEL_VERSION="$(cd "$SRC" && bazelisk version 2>/dev/null || true)"
  {
    echo "requested=$REQUESTED"
    echo "label=$LABEL"
    echo "commit=$COMMIT"
    echo "describe=$OBSERVED"
    echo "commit_date=$(git -C "$SRC" log -1 --format=%cI)"
    echo "subject=$(git -C "$SRC" log -1 --format=%s)"
    echo "remote=$REMOTE"
    echo "ndk=$(basename "$ANDROID_NDK_HOME")"
    echo "bazel=$(printf '%s\n' "$BAZEL_VERSION" | sed -n 's/^Build label: //p')"
    echo "bazelisk=$(printf '%s\n' "$BAZEL_VERSION" | sed -n 's/^Bazelisk version: v\{0,1\}//p')"
    echo "built=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "host_arch=$(uname -m)"
    echo "gpu_accelerator=${GPU_ACCEL:-as built (static from source on main of 2026-10-23)}"
    if [[ "$GPU_ACCEL" == "prebuilt" ]]; then
      echo "gpu_accelerator_file=$ACCEL_NAME sha256 $(shasum -a 256 "$OUT/$ACCEL_NAME" | cut -c1-64) ($ACCEL_FROM)"
      echo "gpu_sampler=$GPU_SAMPLER"
    fi
    echo "bazel_startup=${BAZEL_STARTUP[*]+${BAZEL_STARTUP[*]}}"
    echo "bazel_args=${BAZEL_ARGS[*]+${BAZEL_ARGS[*]}}"
  } | no_home > "$OUT/BUILD_INFO"
  cat "$OUT/BUILD_INFO"
fi

# Record the observed build (registry = requested tag or ref, witness = observed describe + sha256),
# same registry/witness convention as environment.lock.json engine_version_stamping; android_pins
# (the dashboard pin) is not touched: a pin bump is a person's decision (docs/OPERATIONS.md)
NOTE="android/scripts/build_litert_lm_main.sh at $LABEL (bazel source build, $(date +%Y-%m-%d); commit $COMMIT)"
PIN_EXTRA=()
if [[ "$GPU_ACCEL" == "prebuilt" ]]; then
  NOTE="$NOTE; LITERTLM_GPU_ACCELERATOR=prebuilt: runtime/executor:default_static_gpu_accelerator's Android branch emptied, the GPU accelerator = $ACCEL_NAME, $ACCEL_FROM (Google's build, in so_files), loaded at run time; top-k sampler: $GPU_SAMPLER"
  # a release tag's prebuilt-accelerator build is that release: its rows stamp the tag (run_cell.py engine_version),
  # and the build is told apart by engineArtifact (the tool's sha256) and a side build's conditions.engineBuild
  [[ -z "$TAG" ]] || PIN_EXTRA=(--engine-version "$TAG")
fi
run python3 "$REPO_ROOT/android/scripts/pins_add.py" "$LABEL" "$OUT" --requested "$REQUESTED" \
  --observed "$OBSERVED" --note "$NOTE" ${PIN_EXTRA[@]+"${PIN_EXTRA[@]}"} --replace

if [[ -n "$DRY_RUN" ]]; then
  echo "== dry run: nothing cloned, fetched, built or written"
else
  echo "== done: $(tilde "$OUT")"
fi
