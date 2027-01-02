# ios/ddp — the bench app's LiteRT-LM rows on a Developer Device Platform iPhone

[Developer Device Platform](https://docs.cloud.google.com/developer-device-platform/device-run/ios) (DDP)
runs iOS tests through XCTest. The scripts here build the benchmark app for the service with an XCTest and submit one
session per benchmark configuration with `gcloud beta device-run sessions submit xctest`. They write the app's records
the way the attached-iPhone runner (`scripts/bench_matrix_iphone.sh`) does.

## The published apps, without a Mac

`published_app.py` makes one archive for Device Run from the iPhone apps of a release of this repository. It needs
`python3` and nothing else: no Mac, no Xcode, no signing key, no Apple account.

```bash
python3 ios/ddp/published_app.py v0.21.0 --out app.zip \
    --launch "litert-lm --model-id litert-community/Qwen3-1.7B --task short-chat --runs 3 --litert-backend gpu" \
    --launch "mlx-swift --model-id Qwen/Qwen3-1.7B-MLX-4bit --task short-chat --runs 3"
```

- **Which app.** The version is LiteRT-LM's. `releases/index.json` names its release; the archive is downloaded once and
  checked against the sha256 there. Without a version it is the newest one.
- **Signature.** The released apps are unsigned, and the service refuses an unsigned app (`IOS_APP_SIGNING_ERROR`, nothing
  is billed). `adhoc_sign.py` writes an ad-hoc signature: the hashes of the files, no name and no key. The service takes
  it and signs the app again.
- **Several launches on one phone.** Each `--launch` is one start of an app, in this order, also of different runtimes. The
  service installs the first app and copies the job's files into its folder. Each time the app changes, the service installs
  it over the last one. All apps have one bundle id, so the folder stays: a model file is copied once and every launch finds it.
- **The words of a launch** are in the test manifest (`YARDSTICK_DDP_ARGS`, `SourcesDDP/DDPLaunch.swift`). Consecutive launches
  of the same app share one copy. When a job returns to an app, it gets a fresh folder in the archive because the lab installs
  each folder only once per job. The lab installs only the files that do not look like those of the app before. So a
  copy of the app for each launch is not safe: the one before can stay and do its work once more. An app that takes no words
  from the manifest is refused; the release `ios-yardstick-20261219-724fee63` has such apps.
- **What comes back.** The records, the console, the exit code and the wait for a cool phone of every launch. The platform
  reports one test for the whole job, so the records say which launches ran. llama.cpp's app ends with an abort in its own
  clean-up (`ggml_metal_rsets_free`), after its last run and with all its records written.
- **Memory.** The phones' own logs give an app 3,376 MB on an iPhone 16 Pro and on an iPhone 18 Pro (2026-12-23). The
  archive of 2026-10-16, signed with the two memory entitlements, got the same.
- **The same start for all three on 1,024 / 256.** Every app loads its model once and then makes all its runs. LiteRT-LM's
  app opens a new conversation for each run, and its records say so (`+litert-one-engine`). A row's number comes from the
  runs after the first, so each of them starts after a full pass.

`./bench cloud-week` runs these archives every week: `scripts/cloud_week/iphone.py`, with the rows of
`matrices/ddp-iphone-weekly-v1.cells`. All rows with one `turns=` label are one job on one phone.

Tests, without a device: `python3 ios/ddp/test_published_app.py` (made-up apps), `python3 scripts/cloud_week/test_iphone.py`
(a stand-in phone and a fake cloud), and `bash ios/ddp/test_launch.sh` (the app's harness with stand-ins; it needs a Swift
compiler, on a Mac or on Linux).

## What is built

`ios/BenchmarkApp/project-ddp.yml` (`xcodegen generate --spec project-ddp.yml` writes
`BenchmarkApp-ddp.xcodeproj`): the app target `BenchmarkAppDDP` with the LiteRT-LM arm only and an iOS
18.0 floor (the released apps for llama.cpp and MLX Swift come from `project-ddp-llamacpp.yml` and `project-ddp-mlx.yml`), and the test target `BenchmarkAppDDPTests` hosted by it. The test
(`Tests/DDP/DDPBenchmarkTests.swift`) reads `Documents/yardstick_args.json`, a JSON array of the words
the attached-iPhone runner passes to the app after `--`, and runs the app's headless path once in the
app's process (`HeadlessAutoRun.specFromLaunchArgs` → `HeadlessRun.runAll` in
`Sources/BenchmarkApp.swift`, the code the app runs for `--yardstick-autorun`). It writes
`Documents/results/*.json` (the app's records, unchanged) and `Documents/out/`: `console.txt` (the
process's stdout and stderr during the run), `records.txt` (the records the run added) and
`yardstick.done` (the exit code). The test fails when the run ends with a code other than 0 or adds
fewer records than `--runs`. Before run 1 the test waits until the unit's thermal state is nominal
(`ProcessInfo.thermalState`, read every 30 s for at most 600 s, as `android/ddp/ddp_cell.sh` waits on
Android; a wait that runs out is logged and the run goes on), writes the wait to
`Documents/out/thermal_gate.txt`, and the driver copies it into each record's `conditions.ddp`
(`thermalGateWaitedSeconds`, `thermalGateTimedOut`, `thermalGateState`); the wait counts inside
`--xctest-timeout`.

```bash
# Vendored/LiteRT-LM: the tag's checkout + the BenchmarkInfo turns patch (ios/BenchmarkApp/scripts/bootstrap.sh step 3)
GIT_LFS_SKIP_SMUDGE=1 git clone --depth 1 --branch v0.19.0 https://github.com/google-ai-edge/LiteRT-LM.git ios/BenchmarkApp/Vendored/LiteRT-LM
git -C ios/BenchmarkApp/Vendored/LiteRT-LM apply "$PWD/ios/BenchmarkApp/patches/litert-lm-swift-benchmarkinfo-turns.patch"
git -C ios/BenchmarkApp/Vendored/LiteRT-LM apply "$PWD/ios/BenchmarkApp/patches/litert-lm-swift-engine-benchmark-public.patch"
DEVELOPMENT_TEAM=<team id> BUNDLE_ID=<app id> DEVELOPER_DIR=/Applications/Xcode.app ios/ddp/build_xctest.sh
```

`build_xctest.sh` runs `xcodebuild build-for-testing` (Release, `generic/platform=iOS`) into
`ios/ddp/out/build` and zips `Release-iphoneos/`, the `.xctestrun` manifest and `BUILD_INFO` (the
LiteRT-LM version and artifact the app carries, the Xcode, the commit and the tree of
`ios/BenchmarkApp` as built) into `ios/ddp/out/BenchmarkApp-ddp-xctest.zip`. The app needs the two
memory entitlements of `BenchmarkApp.entitlements` for the 2-2.6 GB models, so `BUNDLE_ID` must be an
App ID whose provisioning profile carries them (a wildcard profile does not). The Developer Device Platform's default Xcode version
is 26.2; build with Xcode 26 (the project resolves with it: no MLX package), which needs its iOS
platform component installed (`xcodebuild -downloadPlatform iOS`). The service re-signs the app.

## What is submitted

```bash
export BENCH_CLOUD_PROJECT=<your project> BENCH_CLOUD_BUCKET=<your bucket>      # or --project and --bucket; the project is billed
ios/ddp/run_ddp_ios_lm.py --device iphone16pro-18-3 --model-id litert-community/Qwen3-1.7B --backend gpu --dry-run
ios/ddp/run_ddp_ios_lm.py --device iphone16pro-18-3 --model-id litert-community/Qwen3-1.7B --backend gpu
```

One call is one cell and one session: one device, one job, `--runs` runs in one process (run 1 cold,
runs 2 to N warm, as one launch of the app on the attached iPhone). The model ids are `models.json`'s
(the app's catalog ids; `selftest.py` compares them with `ModelCatalog.swift`).

Another harness's models that are not compiled into `ModelCatalog.swift` (own exports, side-loaded
files) come in an extra catalog file: `--extra-catalog PATH` (default: env `BENCH_EXTRA_CATALOG`),
`{"<runtime>": [<ModelInfo fields>, ...]}` keyed by the cells runtime word (`litert-lm`, `llama.cpp`,
`executorch`, `mlx-swift`), each entry with an optional `files` list (what is pushed together; default
`[primaryFile]`). Its ids are added to `models.json` / `models_competitive.json` add-only (an id
already there exits 2), and the file is pushed to `<app>:/Documents/models/extra-catalog.json`, where
`ModelCatalog.swift` appends its entries to the compiled lists at launch (the Mac yardstick reads the
file `BENCH_EXTRA_CATALOG` names). The session dir keeps a copy; `conditions.ddp.extraCatalogSha256`
names it.

| flag | value |
|---|---|
| `--test` | the archive, uploaded once to `<bucket>/automation/inputs/edge-llm-bench/ios-xctest/<sha256>/` |
| `--other-files-to-push` | the model from `<bucket>/automation/inputs/edge-llm-bench/models/<sha256>/<file>` (uploaded from the local HF cache when missing) to `<app>:/Documents/models/litert-lm/<org>__<repo>/<file>`; the argv file to `<app>:/Documents/yardstick_args.json` |
| `--paths-to-pull` | `<app>:/Documents/results`, `<app>:/Documents/out` |
| `--xctest-timeout` | 15m for gpu, 30m for cpu (`--timeout`). The driver takes 1m to 1h for the test, excluding preparation and cleanup (the Developer Device Platform allows up to 3h since 2026-12-15). |
| `--xcode-version` | `xcode-26-2` (`gcloud beta device-run software-versions list`) |
| `--labels` | harness, campaign, runtime, model, task, backend, deviceid, engine, run (the session is found by `run`) |

A LiteRT-LM cell's task can be `native-benchmark-<prefill>x<decode>` (`--task native-benchmark-1024x256 --context-tokens 2048`): the app loads the model once and runs the `--runs` forced passes on it, as `scripts/bench_matrix_iphone.sh` does with the same `--task`. It writes one record per pass with what the pass measured (its token counts in `metrics.promptTokenCount` and `metrics.generatedTokenCount`); `run_ddp_ios_matrix.py` passes a row's `cool-wait=` as `--native-cool-wait`.

`--dry-run` prints the plan and the command and runs nothing. `--collect <session id>` waits for a
session submitted earlier and writes it; `--records-only results/raw/<campaign>/ddp/<session id>`
writes the records again from what was pulled, with no network. Exit status: 0 passed and written,
2 bad inputs, 3 gcloud missing or failed, 4 the job did not pass, 5 passed with no record, 130
interrupted.

## Where the records go

| path | content |
|---|---|
| `results/raw/<campaign>/device-jsonl/<record>.json` | the app's record, plus `device.ddp` (catalog id, name, OS) and `conditions.ddp` (session, job, execution, timeout, Xcode, result, run index, model object and sha256, the archive's sha256 and `BUILD_INFO`, the argv) |
| `results/raw/<campaign>/console_<runtime>_<model>_<task>.txt` | the run's console, one header per session (the attached-iPhone runner's file name) |
| `results/raw/<campaign>/ddp/<session>/` | `plan.json`, `ddp_session.json`, `args.json`, `console.txt`, `records.txt`, `yardstick.done` |
| `results/raw/<campaign>/ddp-raw/<session>/` | the files downloaded from the Developer Device Platform, with its `system.log` and `junit.xml` (gitignored) |

Before a commit, the home directory in `ddp/<session>/plan.json` (the argv file, the campaign directory and the argv push source are absolute host paths there) is written as `~`, and `ddp-raw/` stays out: the Developer Device Platform's `system.log` contains the device's full system log, with its UDID, MAC and IP addresses and Wi-Fi network names.

`scripts/build_summary.py` reads `device-jsonl/` and names the device `<modelIdentifier> (DDP <catalog
id>)`, so the summary keeps Developer Device Platform results separate from results for a locally attached iPhone.

The records are gated as the attached-iPhone runner gates its own (`scripts/cell_gate.py`): the four first
captures of 2026-10-16 (`results/raw/2026-10-16-ddp-iphone16pro-18-3-ios/`) are HOT, so they sit in
`device-jsonl-flagged/` with `FLAGGED.txt`, outside the summary; their retakes stand in `device-jsonl/`,
with a `FLAGGED.txt` line for each retake the gate calls HOT.

`selftest.py` runs without a device or the network: the dry runs, a stand-in gcloud for the billed
path and its failure exits, `--records-only`, and the summary's device column.
