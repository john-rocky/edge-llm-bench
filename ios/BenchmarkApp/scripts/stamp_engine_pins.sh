#!/usr/bin/env bash
# Record the OBSERVED engine pins — what is actually vendored, not what env vars asked
# for — so every benchmark row can carry the engine build that produced it
# (schema/result.v1.json engineVersion / engineArtifact; continuous-bench condition 3).
#
# ONE output, recomputed on every invocation: Vendored/engine-pins.json.
# The app bundles it as a resource (declared output of a pre-build phase, consumed by
# Copy Bundle Resources — see project.yml); the Mac yardstick CLI points
# BENCH_ENGINE_PINS_FILE at it. This script deliberately does NOT touch the built
# product: the first design stamped an Info.plist key post-build, and an undeclared
# in-place mutation is invisible to the build graph — on incremental builds it ran
# after ProcessInfoPlistFile (key silently dropped) or after codesign (signature
# invalidated, install rejected with 0xe8008001). Both observed 2026-08-13.
#
# Why observed state: a Vendored/ clone survives a changed LITERTLM_TAG (bootstrap skips
# existing dirs), and the binaryTarget zip inside LiteRT-LM's Package.swift can lag the
# repo tag (the v0.13.1 checkout ships v0.13.0 engine zips) — so the repo tag and the
# engine artifact are recorded separately, both read from the artifacts themselves.
# A pin that cannot be read is omitted (the row records nil), never guessed.
set -euo pipefail

cd "$(dirname "$0")/.."   # ios/BenchmarkApp
V="Vendored"
mkdir -p "${V}"

ENTRIES=""
add_pin() {  # add_pin <runtime-id (RuntimeKind rawValue)> <version> [artifact] [artifact_mac]
    local id="$1" ver="$2" art="${3:-}" art_mac="${4:-}"
    local e="\"${id}\": {\"version\": \"${ver}\""
    if [ -n "${art}" ]; then
        e="${e}, \"artifact\": \"${art}\""
    fi
    if [ -n "${art_mac}" ]; then
        e="${e}, \"artifact_mac\": \"${art_mac}\""
    fi
    e="${e}}"
    if [ -n "${ENTRIES}" ]; then
        ENTRIES="${ENTRIES}, ${e}"
    else
        ENTRIES="${e}"
    fi
}

# litert-lm — repo pin from the vendored clone's git state; the engine binaries are the
# binaryTarget zips its Package.swift resolves (version + checksum from there). The
# package declares TWO: CLiteRTLM (linked on iOS) and CLiteRTLM_mac (linked on macOS,
# platform condition on the wrapper target). Both are recorded — `artifact` for iOS,
# `artifact_mac` for the Mac yardstick — because this one file feeds both consumers.
# Before 2026-08-24 only the iOS zip was read, so mac v0.16.0 rows stamped the wrong
# artifact (disclosed in environment.lock.json).
extract_binary_target() {  # extract_binary_target <zip-name> -> "name@tag sha256:..." or ""
    local zip="$1" url sum art=""
    url="$(grep -F "${zip}" "${V}/LiteRT-LM/Package.swift" 2>/dev/null | grep -o 'https[^"]*' | head -1 || true)"
    sum="$(grep -F -A1 "${zip}" "${V}/LiteRT-LM/Package.swift" 2>/dev/null | sed -n 's/.*checksum: *"\([0-9a-f]*\)".*/\1/p' | head -1 || true)"
    if [ -n "${url}" ]; then
        art="${zip}@$(printf '%s' "${url}" | sed -n 's#.*/download/\([^/]*\)/.*#\1#p')"
        if [ -n "${sum}" ]; then
            art="${art} sha256:${sum}"
        fi
    fi
    printf '%s' "${art}"
}
if [ -f "${V}/LiteRT-LM.source" ]; then
    # A source build of the engine (e.g. a CLiteRTLM.xcframework built from source elsewhere and
    # assembled into a local package with no .git): its builder writes the sidecar, line 1 the version,
    # line 2 the artifact.
    LITERT_VER="$(sed -n 1p "${V}/LiteRT-LM.source")"
    LITERT_ART="$(sed -n 2p "${V}/LiteRT-LM.source")"
    if [ -n "${LITERT_VER}" ]; then
        add_pin "litert-lm" "${LITERT_VER}" "${LITERT_ART}"
    fi
elif [ -d "${V}/LiteRT-LM/.git" ]; then
    LITERT_VER="$(git -C "${V}/LiteRT-LM" describe --tags --always 2>/dev/null || true)"
    # grep -F 'CLiteRTLM.xcframework.zip' cannot match the _mac lines: "_mac" sits
    # between the two fixed strings, so the two extractions stay disjoint.
    LITERT_ART="$(extract_binary_target 'CLiteRTLM.xcframework.zip')"
    LITERT_ART_MAC="$(extract_binary_target 'CLiteRTLM_mac.xcframework.zip')"
    if [ -n "${LITERT_VER}" ]; then
        add_pin "litert-lm" "${LITERT_VER}" "${LITERT_ART}" "${LITERT_ART_MAC}"
    fi
fi

# llama.cpp — a release xcframework carries no version marker inside; bootstrap writes a
# sidecar tag file at download time. No sidecar -> "unrecorded", never the env default.
if [ -d "${V}/llama.xcframework" ]; then
    if [ -f "${V}/llama.xcframework.tag" ]; then
        LLAMA_VER="$(tr -d '[:space:]' < "${V}/llama.xcframework.tag")"
        if [ -f "${V}/llama.xcframework.source" ]; then
            # A source build (its builder writes the sidecar), not the release zip of that tag.
            add_pin "llama.cpp" "${LLAMA_VER}" "$(tr -d '\n' < "${V}/llama.xcframework.source")"
        else
            add_pin "llama.cpp" "${LLAMA_VER}" "llama-${LLAMA_VER}-xcframework.zip"
        fi
    else
        add_pin "llama.cpp" "unrecorded (framework predates the tag sidecar)"
    fi
fi

# mlx-swift — the SwiftPM resolution of the project being built. Xcode runs this phase with
# PROJECT_FILE_PATH set to that .xcodeproj and resolves its packages before the build phases,
# so its Package.resolved names the mlx-swift-lm the app links. Each app spec pins its own
# (project-ddp-mlx.yml builds BenchmarkApp-ddp-mlx.xcodeproj); reading BenchmarkApp.xcodeproj's
# for every spec stamped an app built on another pin with the main app's revision. Outside an
# Xcode build (bootstrap step 8), or for a project that resolves no mlx-swift-lm:
# BenchmarkApp.xcodeproj's resolution, then the project.yml pin (clean clone, pre-build).
mlx_rev() {  # mlx_rev <Package.resolved> -> the mlx-swift-lm revision it pins, or ""
    /usr/bin/python3 - "$1" <<'PY' 2>/dev/null || true
import json, sys
d = json.load(open(sys.argv[1]))
pins = d.get("pins") or d.get("object", {}).get("pins", [])
for p in pins:
    if str(p.get("identity") or p.get("package", "")).lower() == "mlx-swift-lm":
        print(p.get("state", {}).get("revision", ""))
        break
PY
}
MLX_REV=""
MLX_FROM=""
for RESOLVED in "${PROJECT_FILE_PATH:+${PROJECT_FILE_PATH}/project.xcworkspace/xcshareddata/swiftpm/Package.resolved}" \
        "BenchmarkApp.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"; do
    if [ -n "${RESOLVED}" ] && [ -f "${RESOLVED}" ]; then
        MLX_REV="$(mlx_rev "${RESOLVED}")"
        if [ -n "${MLX_REV}" ]; then
            MLX_FROM="${RESOLVED}"
            break
        fi
    fi
done
if [ -z "${MLX_REV}" ]; then
    MLX_REV="$(awk '/mlx-swift-lm:/{f=1} f && /revision:/{print $2; exit}' project.yml 2>/dev/null || true)"
    MLX_FROM="project.yml"
fi
if [ -n "${MLX_REV}" ]; then
    add_pin "mlx-swift" "${MLX_REV}"
    echo "engine pins: mlx-swift ${MLX_REV} from ${MLX_FROM}"
fi

# core-ai — git state of the (possibly symlinked) checkout, plus whether it carries the
# unpublished StaticInputBuffer engine patch (the PLE-model arm is meaningless without
# knowing which of the two engines ran). --dirty: a checkout with uncommitted edits to
# tracked files is not the commit it names, so the pin says so (`-dirty` suffix).
if [ -e "${V}/coreai-models" ]; then
    if [ "${PROJECT_NAME:-}" = "YardstickRelease" ]; then
        # The release fetches a single commit without tags. Keep its full identity.
        COREAI_VER="$(git -C "${V}/coreai-models" describe --always --abbrev=40 --dirty)"
    else
        COREAI_VER="$(git -C "${V}/coreai-models" describe --tags --always --dirty 2>/dev/null || true)"
    fi
    if [ -n "${COREAI_VER}" ]; then
        if grep -qrs "public struct StaticInputBuffer" "${V}/coreai-models/swift/Sources" 2>/dev/null; then
            COREAI_VER="${COREAI_VER}+static-inputs-patch"
        fi
        add_pin "core-ai" "${COREAI_VER}"
    fi
fi

# cactus — built from a pinned source clone; the clone's HEAD is the version.
if [ -d "${V}/cactus/.git" ]; then
    add_pin "cactus" "$(git -C "${V}/cactus" rev-parse --short=8 HEAD)" "cactus-ios.xcframework (built from source)"
elif [ -d "${V}/cactus-ios.xcframework" ]; then
    add_pin "cactus" "unrecorded (framework present without its source clone)"
fi

# onnxruntime-genai — the release XCFramework (CPU EP). scripts/fetch_ortgenai_xcframework.sh
# writes the sidecar "<version> <zip sha256>" only after the zip matched its pin; the
# artifact also names the ios-arm64 binary's own sha256, read here from the vendored file.
ORT_FW="${V}/onnxruntime-genai.xcframework"
if [ -d "${ORT_FW}" ]; then
    ORT_VER=""
    ORT_ZIP_SHA=""
    if [ -f "${ORT_FW}.tag" ]; then
        read -r ORT_VER ORT_ZIP_SHA < "${ORT_FW}.tag" || true
    fi
    if [ -n "${ORT_VER}" ] && [ -n "${ORT_ZIP_SHA}" ]; then
        ORT_BIN_SHA="$(shasum -a 256 "${ORT_FW}/ios-arm64/onnxruntime-genai.framework/onnxruntime-genai" 2>/dev/null | awk '{print $1}' || true)"
        add_pin "onnxruntime-genai" "onnxruntime-genai ${ORT_VER} (release ios xcframework)" \
            "onnxruntime-genai-ios-${ORT_VER}.zip sha256:${ORT_ZIP_SHA}, ios-arm64 binary sha256:${ORT_BIN_SHA:-unread}"
    else
        add_pin "onnxruntime-genai" "unrecorded (framework present without its sidecar tag)"
    fi
fi

# executorch — a local checkout whose frameworks were built from source (project-ddp-executorch.yml:
# Vendored/executorch). Its git state names the source; a .patches sidecar written by the builder
# names any patch applied on top (e.g. the MLXBackend.cpp mutable-buffer eval), so a patched
# runtime is never stamped as the plain commit. The SwiftPM-release arm (project-executorch.yml)
# stamps its own pin in its pre-build phase instead.
if [ -d "${V}/executorch" ] && [ -f "${V}/executorch/Package.swift" ]; then
    ET_VER=""
    ET_REV=""
    if [ -e "${V}/executorch/.git" ]; then
        ET_VER="$(git -C "${V}/executorch" describe --tags --always --dirty 2>/dev/null || true)"
        ET_REV="$(git -C "${V}/executorch" rev-parse HEAD 2>/dev/null || true)"
    elif [ -f "${V}/executorch.rev" ]; then
        # A generated wrapper package (ios/ddp/make_executorch_package.sh) has no .git of its own
        # (git would answer for the enclosing repo): the builder records the checkout's commit.
        ET_REV="$(tr -d '[:space:]' < "${V}/executorch.rev")"
    fi
    if [ -f "${V}/executorch.tag" ]; then
        ET_VER="$(tr -d '\n' < "${V}/executorch.tag")"
    fi
    ET_PATCHES=""
    if [ -f "${V}/executorch.patches" ]; then
        ET_PATCHES="; patches: $(tr '\n' ' ' < "${V}/executorch.patches" | sed 's/ *$//')"
    fi
    add_pin "executorch" "${ET_VER:-unrecorded}" "built from source${ET_REV:+ @${ET_REV:0:12}}${ET_PATCHES}"
fi

PINS_JSON="{${ENTRIES}}"

# json.tool both pretty-prints and validates; a malformed pin string fails the build here
# rather than producing rows with silently broken provenance.
printf '%s\n' "${PINS_JSON}" | /usr/bin/python3 -m json.tool > "${V}/engine-pins.json"
echo "engine pins -> ${V}/engine-pins.json"
