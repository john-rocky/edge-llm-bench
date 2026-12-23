# Canonical macOS yardstick bundle

The macOS 27 bundle includes LiteRT-LM, llama.cpp, MLX Swift and Core AI. To add missing SwiftPM pins, `fetch.sh --extend-lock` writes a candidate to `results/fetch.Package.resolved` and rejects changes to existing pins. Core AI requires a local export. Place `metadata.json`, the referenced `.aimodel` and `tokenizer/` in `~/Documents/CoreAIModels/stock_qwen3_0_6b_ctx2048/` and run `./yardstick run --runtime core-ai --model core-ai/qwen3-0.6b-stock-ctx2048`. Set `BENCH_COREAI_MODELS_DIR` to use another parent directory.

The arm64 executable needs macOS 27.0 or later for every engine: it links the system's Core AI framework, which macOS 26 does not have.

Core AI keeps its Neural Engine files under the executable's name. After `yardstick` is replaced by another build, the first Core AI run can fail with `[warmup] nilError`: copy `yardstick` to a new name in the same folder and run that copy. Its first run of each model compiles it again, which took 343 s for Qwen3 0.6B on an M4 Max.

Run from the edge-llm-bench checkout that contains this directory. Select Xcode 27 with the Metal toolchain and make XcodeGen 2.44.1 available on PATH. The default work directory is `.build/yardstick-release`. Set `BENCH_RELEASE_WORK_ROOT` to an absolute path to use a different directory.

```bash
release=ios/BenchmarkApp/scripts/release
export BENCH_RELEASE_COMMIT="$(git rev-parse HEAD)"
export BENCH_RELEASE_LICENSES=later  # a bundle for yourself, without the third-party notices
bash "$release/fetch.sh"
bash "$release/build_release_mac.sh"
bash "$release/package_mac.sh"
bash "$release/verify_mac.sh"
```

The selected source commit must be an ancestor of the script checkout. Fetch requires network access and prepares the pinned SwiftPM graph and vendor inputs. The build uses that resolution for the Release arm64 executable. Packaging uses the build's recorded date in UTC and writes the archive and its SHA-256 under the work directory's `exports/`. Verification checks a fresh extraction under `cache/` and records it in `results/verified-bundle.txt`.

Both package steps pack the third-party notice file of the release into the bundle as `LICENSES.txt`: the file `BENCH_RELEASE_LICENSES` names, else `release/LICENSES-<first 8 of the commit>.txt` (iOS: `release/LICENSES-ios-...`) beside the work folder. Without a file packaging stops. The notice file is made from the finished binaries, so the first packaging of a build runs with `BENCH_RELEASE_LICENSES=later`; that bundle holds no notices and is not for publishing. Each entry is a name line, `Version or revision:`, `License:` and the licence texts, each under a `--- file name ---` line. Packaging also stops when an entry has no text, or when the file lists LiteRT-LM, llama.cpp, MLX Swift, mlx-swift-lm or (macOS) coreai-models at another version than the release holds.

# Canonical iOS DDP bundle

Run from the release checkout with Xcode 27, the iPhoneOS SDK, the Metal toolchain and XcodeGen 2.44.1. The default work directory is `.build/yardstick-ios-release`. Set `BENCH_RELEASE_WORK_ROOT` to an absolute path to use a different directory.

```bash
release=ios/BenchmarkApp/scripts/release
export BENCH_RELEASE_COMMIT="$(git rev-parse HEAD)"
export BENCH_RELEASE_LICENSES=later  # a bundle for yourself, without the third-party notices
bash "$release/fetch_ios.sh"
bash "$release/build_release_ios.sh"
bash "$release/package_ios.sh"
bash "$release/verify_ios.sh"
```

Fetch stages three projects and resolves each SwiftPM graph. The Release arm64 build produces an unsigned iOS 18.0 host app and a hosted XCTest signed with a dedicated placeholder keychain. Packaging writes a UTC-dated archive and its SHA-256 under `exports/`. Each engine has an IPA, a test ZIP and a JSON `BUILD_INFO`. Verification uses a fresh extraction under `cache/`, the pinned vendor ZIPs from fetch, and the selected Xcode toolchain to check any embedded Swift runtime libraries. It records the extracted bundle path in `results/ios/verified-bundle.txt` after all checks pass.
