#!/usr/bin/env bash
# Build the registered three-arm Mac yardstick in an isolated project.
# MAC_SIDE_BUILD_ROOT relocates .build (including the per-tag DerivedData).
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
tag="${1:?usage: build_yardstick_mac_side.sh qwen4-side-20261209}"
[[ $# == 1 && "$tag" == qwen4-side-20261209 ]] || { echo "Unknown side build: $tag" >&2; exit 2; }
root="${MAC_SIDE_BUILD_ROOT:-$repo/.build}"
mkdir -p "$root"
root="$(cd "$root" && pwd -P)"
dd="$root/dd-mac-$tag"
work="$root/vendor-$tag"
mkdir -p "$dd" "$work"
# Each invocation generates a fresh project; a partial download or a failed
# patch can never be mistaken for a prepared source tree on the next build.
stage="$(mktemp -d "$work/project.XXXXXXXX")"
app="$stage/ios/BenchmarkApp"
products="$dd/Build/Products/Release"
mkdir -p "$app/Vendored" "$stage/apple/YardstickCLI" "$work/cache"
cp -R "$repo/apple/YardstickCLI/Sources" "$stage/apple/YardstickCLI/"
cp -R "$repo/ios/BenchmarkApp/Sources" "$app/"
mkdir -p "$app/scripts"
cp "$repo/ios/BenchmarkApp/scripts/stamp_engine_pins.sh" "$app/scripts/"
cp "$repo/ios/BenchmarkApp/project-yardstick-release.yml" "$app/"
resolved=project.xcworkspace/xcshareddata/swiftpm/Package.resolved
python3 "$repo/scripts/prepare_mac_side.py" "$repo" "$tag" "$app" "$work/cache"
(cd "$app" && xcodegen generate --spec project-side.yml)
project="$app/YardstickRelease.xcodeproj"
mkdir -p "$(dirname "$project/$resolved")"
cp "$app/Package.resolved" "$project/$resolved"
packages="$dd/SourcePackages"
xcodebuild -project "$project" -scheme yardstick -configuration Release \
    -destination 'platform=macOS,arch=arm64' -derivedDataPath "$dd" \
    -clonedSourcePackagesDirPath "$packages" -packageCachePath "$work/cache/swiftpm" \
    -onlyUsePackageVersionsFromResolvedFile -disablePackageRepositoryCache \
    -scmProvider system -skipPackagePluginValidation -skipMacroValidation \
    ARCHS=arm64 ONLY_ACTIVE_ARCH=YES CODE_SIGNING_ALLOWED=NO build
for package in swift-jinja swift-transformers; do
    actual="$(git -C "$packages/checkouts/$package" rev-parse HEAD)"
    expected="$(python3 -c 'import json, sys; print(next(p["state"]["revision"] for p in json.load(open(sys.argv[1]))["pins"] if p["identity"] == sys.argv[2]))' "$app/Package.resolved" "$package")"
    [[ "$actual" == "$expected" ]] || { echo "Unexpected $package revision $actual" >&2; exit 1; }
    echo "$package $actual"
done
mkdir -p "$products/Frameworks"
ditto "$app/Vendored/llama.xcframework/macos-arm64_x86_64/llama.framework" "$products/Frameworks/llama.framework"
"$products/yardstick" version | grep -Fx "engine-build=$tag"
printf '%s\n' "$tag" > "$products/yardstick.engine-build"
echo "$products/yardstick"
