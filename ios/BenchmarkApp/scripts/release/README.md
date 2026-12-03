# Canonical macOS yardstick bundle

Run from the edge-llm-bench checkout that contains this directory. Select Xcode 27 with the Metal toolchain and make XcodeGen 2.44.1 available on PATH. The default work directory is `.build/yardstick-release`. Set `BENCH_RELEASE_WORK_ROOT` to an absolute path to use a different directory.

```bash
release=ios/BenchmarkApp/scripts/release
export BENCH_RELEASE_COMMIT=a233edb1eab36a68d708e247dcf6727d2ce84746
bash "$release/fetch.sh"
bash "$release/build_release_mac.sh"
bash "$release/package_mac.sh"
bash "$release/verify_mac.sh"
```

The selected source commit must be an ancestor of the script checkout. Fetch requires network access and prepares the pinned SwiftPM graph and vendor inputs. The build uses that resolution for the Release arm64 executable. Packaging uses the build's recorded date in UTC and writes the archive and its SHA-256 under the work directory's `exports/`. Verification checks a fresh extraction under `cache/` and records it in `results/verified-bundle.txt`.
