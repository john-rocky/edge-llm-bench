#!/usr/bin/env bash
# Fetch the binary + cloned dependencies the BenchmarkApp project needs:
#
#   1. Vendored/llama.xcframework  (llama.cpp Metal build, ~168 MB)
#  1b. Vendored/onnxruntime-genai.xcframework (ONNX Runtime GenAI release, ~54 MB zip;
#      scripts/fetch_ortgenai_xcframework.sh)
#   2. Vendored/Anemll             (cloned source for AnemllCore SwiftPM target)
#   3. Vendored/LiteRT-LM          (cloned source for the LiteRTLM SwiftPM target)
#   4. Vendored/CoreML-LLM         (cloned source for the CoreMLLLM SwiftPM target)
#   5. Vendored/coreai-models      (cloned source for the CoreAILM SwiftPM target)
#
# Optional: if `xcodegen` is installed and you've edited project.yml, this
# script also regenerates BenchmarkApp.xcodeproj. Most users do NOT need
# xcodegen — the .xcodeproj is committed.
set -euo pipefail

cd "$(dirname "$0")/.."

# = environment.lock.json arms.llama.cpp.mac.tag: the Mac yardstick's pin (b12359, the build the llama.cpp
# v1.0.0 release names; b11721 before, b8999 before that). The iPhone 18 Pro's weekly app links
# arms.llama.cpp.ios.tag (b11721) from the tree it was built from; an app built from this tree links this
# tag. An existing Vendored/llama.xcframework is kept: a bump replaces it and its .tag sidecar by hand
# (docs/OPERATIONS.md, 'An engine shipped a release').
LLAMA_TAG="${LLAMA_TAG:-b12359}"
LLAMA_ZIP_URL="https://github.com/ggml-org/llama.cpp/releases/download/${LLAMA_TAG}/llama-${LLAMA_TAG}-xcframework.zip"
VENDORED_DIR="Vendored"
LLAMA_FRAMEWORK="${VENDORED_DIR}/llama.xcframework"
ANEMLL_DIR="${VENDORED_DIR}/Anemll"
ANEMLL_PKG="${ANEMLL_DIR}/anemll-swift-cli/Package.swift"
LITERTLM_DIR="${VENDORED_DIR}/LiteRT-LM"
# Default = the newest capture pin in environment.lock.json, so a fresh clone
# vendors the engine behind the published rows (the old v0.13.1 default handed
# fresh users an engine three releases behind the leaderboard; 2026-08-26
# rehearsal). Bump this WITH the lock, per release, never casually.
LITERTLM_TAG="${LITERTLM_TAG:-v0.19.0}"

# A release build receives the verified inputs in its private staging checkout.
if [ "${BOOTSTRAP_YARDSTICK_RELEASE:-0}" = "1" ]; then
    if [ ! -d "${LLAMA_FRAMEWORK}" ] || [ ! -f "${LLAMA_FRAMEWORK}.tag" ] ||
       [ "$(cat "${LLAMA_FRAMEWORK}.tag")" != "${LLAMA_TAG}" ] ||
       [ ! -d "${LITERTLM_DIR}/.git" ]; then
        echo "ERROR: stage the verified llama.cpp and LiteRT-LM release inputs first." >&2
        exit 1
    fi
    SKIP_ORTGENAI=1
    SKIP_ANEMLL=1
fi

mkdir -p "${VENDORED_DIR}"

# 1. llama.xcframework
if [ ! -d "${LLAMA_FRAMEWORK}" ]; then
    echo "Downloading llama.xcframework (${LLAMA_TAG}) …"
    TMP_ZIP="$(mktemp -t llama-xcf).zip"
    trap 'rm -f "${TMP_ZIP}"' EXIT
    curl -L --fail -o "${TMP_ZIP}" "${LLAMA_ZIP_URL}"
    UNPACK_DIR="$(mktemp -d -t llama-unpack)"
    unzip -q "${TMP_ZIP}" -d "${UNPACK_DIR}"
    if [ -d "${UNPACK_DIR}/llama.xcframework" ]; then
        mv "${UNPACK_DIR}/llama.xcframework" "${LLAMA_FRAMEWORK}"
    elif [ -d "${UNPACK_DIR}/build-apple/llama.xcframework" ]; then
        mv "${UNPACK_DIR}/build-apple/llama.xcframework" "${LLAMA_FRAMEWORK}"
    else
        echo "ERROR: Could not locate llama.xcframework inside the release zip." >&2
        find "${UNPACK_DIR}" -maxdepth 3 -name "llama.xcframework" -print
        exit 1
    fi
    rm -rf "${UNPACK_DIR}"
    # Sidecar tag: the xcframework carries no version marker inside, and the tag is the
    # only fact stamp_engine_pins.sh can put in a row's engineVersion without guessing.
    echo "${LLAMA_TAG}" > "${LLAMA_FRAMEWORK}.tag"
    echo "  -> ${LLAMA_FRAMEWORK}"
else
    echo "${LLAMA_FRAMEWORK} already present."
fi

# 1b. onnxruntime-genai.xcframework (ONNX Runtime GenAI release, CPU EP; the iPhone's
#     onnxruntime-genai arm): sha-pinned download, sidecar tag and module map.
#     Optional: the framework is `optional: true` in project.yml and
#     ONNXRuntimeGenAIRuntime.swift is canImport-guarded, so a skip or upstream outage
#     must not abort bootstrapping the other runtimes (Anemll, LiteRT-LM, etc.).
if [ "${SKIP_ORTGENAI:-0}" = "1" ]; then
    echo "SKIP_ORTGENAI=1: skipping onnxruntime-genai.xcframework."
elif ! ./scripts/fetch_ortgenai_xcframework.sh; then
    echo "WARNING: onnxruntime-genai.xcframework fetch failed; skipping the onnxruntime-genai arm (ONNXRuntimeGenAIRuntime stubs out)." >&2
fi

# 2. Anemll (SwiftPM Package.swift lives in a subdirectory; SPM cannot resolve from a remote URL).
if [ "${SKIP_ANEMLL:-0}" = "1" ]; then
    echo "SKIP_ANEMLL=1: skipping Anemll."
else
    if [ ! -d "${ANEMLL_DIR}" ]; then
        echo "Cloning Anemll …"
        git clone --depth 1 https://github.com/Anemll/Anemll.git "${ANEMLL_DIR}"
    else
        echo "${ANEMLL_DIR} already present."
    fi

    # Patch Anemll's swift-transformers pin from branch:main to a tagged 1.x range.
    # Upstream branch:main HEAD removed the Tokenizers product (now target-only),
    # which breaks john-rocky/CoreML-LLM. Pinning to 1.0.0..<2.0.0 keeps both happy.
    if [ -f "${ANEMLL_PKG}" ] && grep -q 'swift-transformers".*branch: "main"' "${ANEMLL_PKG}"; then
        echo "Patching Anemll Package.swift to pin swift-transformers 1.x …"
        sed -i '' 's|.package(url: "https://github.com/huggingface/swift-transformers", branch: "main").*|.package(url: "https://github.com/huggingface/swift-transformers", "1.0.0"..<"2.0.0"),|' "${ANEMLL_PKG}"
    fi
fi

# 3. LiteRT-LM (google-ai-edge). Vendored as a *local* SwiftPM package: the released
# package declares `.unsafeFlags(["-Xlinker","-all_load"])`, and SwiftPM rejects unsafe
# flags from versioned/remote products — local path packages are allowed. GIT_LFS_SKIP_SMUDGE=1
# skips a broken Android LFS object upstream; the iOS/macOS xcframework is a remote
# binaryTarget (release URL), so it's fetched by SwiftPM, not git-LFS.
if [ ! -d "${LITERTLM_DIR}" ]; then
    echo "Cloning LiteRT-LM (${LITERTLM_TAG}) …"
    GIT_LFS_SKIP_SMUDGE=1 git clone --depth 1 --branch "${LITERTLM_TAG}" \
        https://github.com/google-ai-edge/LiteRT-LM.git "${LITERTLM_DIR}"
else
    echo "${LITERTLM_DIR} already present."
fi
# Local API patch (committed: patches/litert-lm-swift-benchmark-maxnumtokens.patch):
# upstream benchmark() computes maxNumTokens internally (prefill+decode+32 = ctx
# 1056 at the defaults) and cannot express e.g. ctx 2048; the harness passes it
# explicitly (MediaPipeRuntime native-benchmark cells). This used to live ONLY
# inside a working Vendored/ dir — a clean clone could not compile the yardstick
# (found 2026-08-26, fresh-clone rehearsal stumble #9). Guarded = idempotent; if
# a future tag ships the parameter upstream, the grep sees it and skips.
if ! grep -q "maxNumTokens: Int? = nil" "${LITERTLM_DIR}/swift/Benchmark.swift"; then
    echo "Applying litert-lm-swift-benchmark-maxnumtokens.patch …"
    git -C "${LITERTLM_DIR}" apply "$(pwd)/patches/litert-lm-swift-benchmark-maxnumtokens.patch"
fi
# Release-zip patch (committed: patches/litert-lm-<tag>-package-release-zips.patch): the v0.19.0
# tag's Package.swift still names the v0.18.1 CLiteRTLM zips (url + checksum of both binaryTargets),
# so a clean v0.19.0 clone links the v0.18.1 engine (found 2026-10-31). The patch points both at the
# tag's own release assets (checksum = the release's sha256). A Package.swift that names another
# release's zips with no patch for this tag stops here.
if ! grep -q "releases/download/${LITERTLM_TAG}/CLiteRTLM.xcframework.zip" "${LITERTLM_DIR}/Package.swift"; then
    PKG_PATCH="$(pwd)/patches/litert-lm-${LITERTLM_TAG}-package-release-zips.patch"
    if [ ! -f "${PKG_PATCH}" ]; then
        echo "ERROR: ${LITERTLM_DIR}/Package.swift does not name the ${LITERTLM_TAG} release zips, and there is no ${PKG_PATCH}." >&2
        exit 1
    fi
    echo "Applying $(basename "${PKG_PATCH}") …"
    git -C "${LITERTLM_DIR}" apply "${PKG_PATCH}"
fi
# Local API patch (committed: patches/litert-lm-swift-benchmarkinfo-turns.patch): from v0.19.0 one
# message can run more than one prefill turn, and BenchmarkInfo's last* fields read the last one,
# not the prompt's (the Mac's 1K task read 392 of its 1,355 tokens, 2026-10-31). The patch adds every
# turn's counts and speeds; MediaPipeRuntime reads the turn the prompt ran in. Written against
# v0.19.0's swift/ sources. Guarded = idempotent.
if ! grep -q "prefillTokenCounts" "${LITERTLM_DIR}/swift/Benchmark.swift"; then
    echo "Applying litert-lm-swift-benchmarkinfo-turns.patch …"
    git -C "${LITERTLM_DIR}" apply "$(pwd)/patches/litert-lm-swift-benchmarkinfo-turns.patch"
fi

if [ "${BOOTSTRAP_YARDSTICK_RELEASE:-0}" = "1" ]; then
    exit 0
fi

# 4. CoreML-LLM (john-rocky). Local SwiftPM package (CoreMLLLM product) for the CoreML/ANE
#    runtime. Tracks the latest default branch; pin a commit if you need exact reproduction.
COREMLLLM_DIR="${VENDORED_DIR}/CoreML-LLM"
if [ "${SKIP_COREML:-0}" = "1" ]; then
    echo "SKIP_COREML=1: skipping CoreML-LLM."
elif [ ! -d "${COREMLLLM_DIR}" ]; then
    echo "Cloning CoreML-LLM …"
    git clone --depth 1 https://github.com/john-rocky/CoreML-LLM.git "${COREMLLLM_DIR}"
else
    echo "${COREMLLLM_DIR} already present."
fi

# 5. coreai-models (Apple Core AI, CoreAILM product). Ships CXGrammar.xcframework in-repo.
#    Required for the project to *compile* (project.yml links it) even though Core AI *runs*
#    additionally need a side-loaded .aimodel in Documents/CoreAIModels/<id>/.
COREAI_DIR="${VENDORED_DIR}/coreai-models"
COREAI_TAG="${COREAI_TAG:-0.2.0}"
# The Core AI arm needs StaticInputBuffer (EngineOptions.staticInputBuffers) to feed Gemma-4's
# per-layer-embedding table to the `_tbl` decode graph. That API does NOT exist in Apple's public
# coreai-models (checked: absent from both 0.1.0 and 0.2.0) — it comes from our engine patch,
# coreai-models-community/apps/coreai-pipelined-static-inputs.patch. So a plain clone of the
# public repo compiles everything EXCEPT CoreAIRuntime.swift, with a bare
# "cannot find type 'StaticInputBuffer' in scope".
# Prefer a local patched checkout (what project.yml's comment assumes); fall back to the public
# tag so the other arms still build, and say so loudly rather than failing 200 lines later.
# Default = the dedicated 0.2.0+patch checkout, NOT ~/code/coreai/coreai-models — that one is a
# shared working checkout other sessions move under us (observed 2026-08-05 at 0.2.1-zoo while
# the lockfile pins 0.2.0; see CLAUDE.md "Arms").
COREAI_LOCAL="${COREAI_LOCAL:-$HOME/code/coreai-models-020-bench}"
if [ "${SKIP_COREAI:-0}" = "1" ]; then
    echo "SKIP_COREAI=1: skipping coreai-models."
elif [ ! -e "${COREAI_DIR}" ]; then
    if [ -d "${COREAI_LOCAL}" ] && grep -qrs "public struct StaticInputBuffer" "${COREAI_LOCAL}/swift/Sources"; then
        echo "Linking coreai-models -> ${COREAI_LOCAL} (patched: has StaticInputBuffer)"
        ln -s "${COREAI_LOCAL}" "${COREAI_DIR}"
    else
        echo "WARNING: no patched coreai-models at ${COREAI_LOCAL}."
        echo "         Cloning public ${COREAI_TAG}; the Core AI arm will NOT compile"
        echo "         (needs coreai-pipelined-static-inputs.patch). Other arms are fine."
        git clone --depth 1 --branch "${COREAI_TAG}" https://github.com/apple/coreai-models.git "${COREAI_DIR}"
    fi
else
    echo "${COREAI_DIR} already present."
fi

# 6. Cactus engine (cactus-compute/cactus) — build cactus-ios.xcframework from source.
#    The framework bundles cactus_engine.h + a module map, so `import cactus` works
#    directly; CactusRuntime.swift is canImport-guarded and stubs out if this step
#    is skipped (e.g. no cmake). Requires cmake >= 3.10 + Xcode iOS SDK.
CACTUS_DIR="${VENDORED_DIR}/cactus"
CACTUS_FRAMEWORK="${VENDORED_DIR}/cactus-ios.xcframework"
# Pinned: cactus main moves fast and artifacts change under it (their 07-09 CQ4 swap
# is a table-level finding in this repo). This is the commit the published cells used.
CACTUS_COMMIT="${CACTUS_COMMIT:-1ace6d78}"
if [ "${SKIP_CACTUS:-0}" = "1" ]; then
    echo "SKIP_CACTUS=1: skipping Cactus."
elif [ ! -d "${CACTUS_FRAMEWORK}" ]; then
    if command -v cmake >/dev/null 2>&1; then
        if [ ! -d "${CACTUS_DIR}" ]; then
            echo "Cloning cactus @ ${CACTUS_COMMIT} …"
            # Clone beside the target and move it in only once it is at the pinned commit:
            # a clone left on another commit would be built as the pin by the next run.
            CACTUS_CLONE="${CACTUS_DIR}.clone-$$"
            if git clone https://github.com/cactus-compute/cactus.git "${CACTUS_CLONE}" &&
                (cd "${CACTUS_CLONE}" && git checkout --quiet "${CACTUS_COMMIT}"); then
                mv "${CACTUS_CLONE}" "${CACTUS_DIR}"
            else
                rm -rf "${CACTUS_CLONE}"
            fi
        fi
        CACTUS_AT_PIN=0
        if [ -d "${CACTUS_DIR}" ]; then
            CACTUS_HEAD="$(git -C "${CACTUS_DIR}" rev-parse --verify --quiet HEAD 2>/dev/null || true)"
            CACTUS_PIN="$(git -C "${CACTUS_DIR}" rev-parse --verify --quiet "${CACTUS_COMMIT}^{commit}" 2>/dev/null || true)"
            if [ -n "${CACTUS_PIN}" ] && [ "${CACTUS_HEAD}" = "${CACTUS_PIN}" ]; then
                CACTUS_AT_PIN=1
            else
                CACTUS_AT="${CACTUS_HEAD:0:8}"
                echo "WARNING: ${CACTUS_DIR} is at ${CACTUS_AT:-no commit}, not ${CACTUS_COMMIT}; skipping the Cactus arm (CactusRuntime stubs out)."
            fi
        else
            # 1ace6d78 was gone from the upstream history on 2026-11-11 (GitHub: no commit for the SHA).
            echo "WARNING: cactus @ ${CACTUS_COMMIT} could not be cloned and checked out (the upstream history may no longer have it); skipping the Cactus arm (CactusRuntime stubs out)."
        fi
        if [ "${CACTUS_AT_PIN}" = "1" ]; then
            echo "Building cactus-ios.xcframework (this compiles the engine twice: device + simulator) …"
            if (cd "${CACTUS_DIR}" && bash apple/build.sh); then
                cp -R "${CACTUS_DIR}/apple/cactus-ios.xcframework" "${CACTUS_FRAMEWORK}"
                # Upstream bundles only cactus_engine.h, whose first include is the C++
                # cactus_graph.h — absent from the framework, so `import cactus` cannot
                # compile as shipped. The FFI declarations never use graph types; drop
                # the include from the bundled header (our copy only).
                for h in "${CACTUS_FRAMEWORK}"/*/cactus.framework/Headers/cactus_engine.h; do
                    sed -i '' '/#include "cactus_graph.h"/d' "$h"
                done
                echo "  -> ${CACTUS_FRAMEWORK}"
            else
                echo "WARNING: cactus apple build failed; the Cactus arm will report unavailable."
            fi
        fi
    else
        echo "WARNING: cmake not found; skipping the Cactus arm (CactusRuntime stubs out)."
    fi
else
    echo "${CACTUS_FRAMEWORK} already present."
fi

# 7. Optional: regenerate the Xcode project (only needed if you edit project.yml).
if command -v xcodegen >/dev/null 2>&1; then
    if [ "${REGEN_XCODEPROJ:-0}" = "1" ] || [ ! -d "BenchmarkApp.xcodeproj" ]; then
        echo "Generating BenchmarkApp.xcodeproj …"
        xcodegen generate
    else
        echo "BenchmarkApp.xcodeproj already present (set REGEN_XCODEPROJ=1 to force regen)."
    fi
fi

# 8. Record the observed engine pins (git state of the Vendored/ clones, the CLiteRTLM
#    binaryTarget zip, the llama sidecar tag) into Vendored/engine-pins.json. A build
#    phase re-runs this and stamps the app's Info.plist, so every result row carries
#    engineVersion/engineArtifact (schema v1; continuous-bench condition 3).
./scripts/stamp_engine_pins.sh

cat <<'EOF'

Done. Open the project:
    open BenchmarkApp.xcodeproj

In Xcode:
  1. Set your Apple Developer Team in Signing & Capabilities.
  2. Select your iPhone as the run destination.
  3. ⌘R.

LiteRT-LM (Gemma .litertlm, GPU) is vendored above (Vendored/LiteRT-LM) and wired via
project.yml — no manual Xcode step. Its decode tok/s comes from LiteRT-LM's own counters.

First Xcode build resolves SPM (mlx-swift-lm, swift-huggingface, swift-transformers,
executorch, Anemll, CoreMLLLM). Takes several minutes.
EOF
